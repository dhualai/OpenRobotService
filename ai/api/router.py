"""
统一 API 路由
  /api/ai/qa/*    诊断 Agent
  /api/ai/chat/*  纯 LLM 对话
  /api/ai/memory/* 会话记忆
  /api/ai/task/*  任务 Agent
"""
import json
import re
import time
import os
import uuid
import asyncio
import collections
from datetime import datetime
from pathlib import Path
from typing import Annotated, Dict, List, Optional
from fastapi import APIRouter, Depends, UploadFile, File, Form, Query, Request, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ai.core.logging import get_logger

# name 固定 "AI"（直挂 file handler，propagate=False）：__name__（ai.api.router）
# 走 root propagate 链路，在 uvicorn reload spawn 的 worker 里实测丢日志
# （[sse] 行全部不进 ai.log），换 "AI" 后与 pipeline 同链路，已被生产日志验证。
logger = get_logger()

from ai.core import get_llm_client, get_memory_manager
# 正式对话上传看图 prompt（Vision 2.0）统一在 ai.core.vision_prompts 维护
from ai.core.vision_prompts import (
    CHAT_UPLOAD_VISION_SYSTEM,
    build_chat_upload_vision_user_prompt,
)
# 看图前小图放大（VLM 对输入分辨率敏感；实测小图放大后路网细节可读性明显提升）
from ai.core.vision_image import upscale_data_uris
# VLM 结构化字段解析（【字段】→ 检索词，供诊断侧检索消费）
from ai.core.vision_facts import parse_vision_output, build_image_search_query, extract_image_error_codes
from ai.config import get_ai_config
from ai.agents.AiDiagnosisPlatform.pipeline import (
    get_diagnosis_platform, AiDiagnosisPlatform, DiagnosisRequest,
)

# 注：app.core.* 的导入（decode_token / get_user_with_roles / SessionLocal / Ticket）
# 均为惰性（函数内），避免在 AI 进程启动时触发 backend app/__init__.py 全量装配。

# ============================================================
# SSE 心跳保活
# ============================================================
# 主 LLM thinking 阶段 10s+ 无任何 token 下发（reasoning_content 不对外输出），
# 长静默易被网关/微信 webview 按空闲连接杀掉 → 前端偶发「网络错误」「图片上传失败」。
# 心跳以 SSE 注释行 ": ping" 下发——对前端解析透明（只认 event:/data: 行），
# 却能让中间链路感知连接存活。每 _HEARTBEAT_SEC 秒一次。
_HEARTBEAT_SEC = 10.0
_HEARTBEAT_SSE = ": ping\n\n"


async def _heartbeat_agen(agen, interval: float = _HEARTBEAT_SEC):
    """包装异步生成器：interval 内无产出时插入 None 心跳标记。

    注意不能直接 asyncio.wait_for(anext())——超时会向生成器内部注入取消，
    把正在 await LLM HTTP 流的生产协程杀掉。这里用「anext 任务 vs sleep 任务」
    竞速，心跳触发时 anext 任务继续跑，绝不取消。
    """
    _DONE = object()

    async def _next():
        try:
            return await agen.__anext__()
        except StopAsyncIteration:
            return _DONE

    task = asyncio.create_task(_next())
    try:
        while True:
            hb = asyncio.create_task(asyncio.sleep(interval))
            done, _ = await asyncio.wait({task, hb}, return_when=asyncio.FIRST_COMPLETED)
            if hb in done:
                yield None
                continue
            hb.cancel()
            item = task.result()
            if item is _DONE:
                return
            yield item
            task = asyncio.create_task(_next())
    finally:
        # 外层 async-for 提前退出（客户端断连/CancelledError）时，
        # 取消仍在等 anext 的任务，恢复「断连即取消内层生成器」的原有语义。
        if not task.done():
            task.cancel()


# ============================================================
# 诊断 Agent (prefix /api/ai/qa)
# ============================================================
qa_router = APIRouter(prefix="/api/ai/qa", tags=["AI诊断"])

# 车型定制模式（扫码入口，XQE 试点）：/mode/confirm 路由挂载，逻辑全在
# ai/api/vehicle_mode.py——常规链路零改动，定制模式以 session
# metadata["vehicle_mode"] 存在为唯一开关（不调接口的会话不受任何影响）。
from ai.api.vehicle_mode import register_vehicle_mode_routes
register_vehicle_mode_routes(qa_router)


class QAAskRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128, description="会话 ID")
    query: str = Field(..., min_length=1, max_length=500, description="用户输入")
    skip_retrieval: bool = Field(default=False, description="测试用：跳过 KB 检索")
    # 增量落库（后端 SSE 侧持久化 assistant 回复）：前端把已落库的会话 id 传进来，
    # 后端在流式中把 assistant 回复节流写入同会话 messages 表，刷新/切 Tab 也能从 DB 恢复。
    conversation_id: Optional[int] = Field(default=None, description="前端 call 会话 id（传了才启用后端落库）")
    assistant_message_id: Optional[int] = Field(default=None, description="已预建的 assistant 占位消息 id；不传则由后端创建")
    # 单写入方+幂等：True 时后端在流式开头确保本轮 user 消息已落库（前端已写则按
    # client_message_id 幂等复用，未写/写失败则代建），并创建 assistant 占位指向它
    # （parent_message_id）→ sequence 严格 user < assistant，消息顺序由落库顺序决定，
    # 与前端网络时序彻底解耦（根治 0827「回答跳到问题上方」）。
    # 旧前端不传此标志 → 行为完全不变（兼容灰度期新旧版本混跑）。
    persist_user_message: bool = Field(default=False, description="True=后端确保 user 消息已落库（幂等复用优先，缺失则代建）")
    client_message_id: Optional[str] = Field(default=None, max_length=64, description="本轮消息幂等键（前端本地乐观气泡 id）")
    # 用户语言偏好（BCP-47 主码，如 en/zh，ORS-1250）：非中文时 AI 按该语言直出回答。
    # 旧前端不传 → 空 → 中文（行为不变），完全向后兼容。
    language: str = Field(default="", max_length=16, description="用户语言偏好（BCP-47 主码，如 en/zh；空=中文）")
    # 用户本轮是否打开「联网搜索」（1204）；后端还需 AI_WEB_SEARCH_ENABLED=1 才真正联网。
    web_search: bool = Field(default=False, description="联网搜索开关（用户输入框按钮）")
    # 前端 Skill 选择器显式指定的能力 ID（ORS-1323）：非空时优先于关键词匹配；
    # 旧前端不传 → 空，继续走自然语言触发，行为不变。
    skill_id: str = Field(default="", max_length=128, description="显式调用的 Skill ID")
    # 用户显式指定的源附件路径（可选）；必须能在服务端会话 attachments 中找到。
    attachment_object_path: str = Field(default="", max_length=512, description="Skill 使用的源附件 object_path")
    # 引用历史工单（工具面板）：>0 引用该工单；0 = 清除已有引用；不传 = 保持会话状态
    reference_ticket_id: Optional[int] = Field(default=None, ge=0, description="引用的历史工单号（0=清除引用，旧字段，兼容单张）")
    # 多工单引用 v1：最多 3 张；None=未携带（兼容旧字段）；[]=清除引用；[id,...]=引用这些工单
    reference_ticket_ids: Optional[List[int]] = Field(default=None, description="引用的历史工单号列表（最多 3 张；[]=清除引用）")


def _parse_reference_ticket_id(raw: str) -> Optional[int]:
    """上传表单 reference_ticket_id 解析：空/非法 → None（保持）；0=清除；>0 引用。"""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        value = int(text)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _parse_reference_ticket_ids(raw: str) -> Optional[List[int]]:
    """上传表单 reference_ticket_ids 解析（逗号分隔，最多 3 张）。

    空 → None（未携带/保持）；"0" 或 "[]" → []（清除引用）；
    "123,456" → [123, 456]；非法片段忽略，最多保留前 3 个去重正整数。
    """
    text = (raw or "").strip()
    if not text:
        return None
    if text in ("0", "[]"):
        return []
    out: list = []
    for part in text.replace("，", ",").split(","):
        token = part.strip().lstrip("#")
        if not token:
            continue
        try:
            value = int(token)
        except (TypeError, ValueError):
            continue
        if value > 0 and value not in out:
            out.append(value)
    if not out:
        return None
    return out[:3]


def _meta_client_message_id(raw_meta) -> str:
    """从 messages.metadata_ 取 client_message_id，兼容多层 JSON 编码。

    前端 appendMessage 把 metadata 作为 JSON 字符串提交，后端 MessageService
    又 safe_json_dumps 一次 → 库里是双层编码的 JSON 字符串（值里的引号带反斜杠），
    直接 SQL LIKE '%"<id>"%' 匹配不到，会重复插入 user 消息。
    """
    v = raw_meta
    for _ in range(3):
        if isinstance(v, dict):
            return str(v.get("client_message_id") or "").strip()
        if not isinstance(v, str) or not v.strip():
            return ""
        try:
            v = json.loads(v)
        except (TypeError, ValueError):
            return ""
    return ""


def _pick_existing_user_message_id(rows, client_id: str) -> Optional[int]:
    """在候选 user 消息中按 client_message_id 找到前端已落库的那行。"""
    cid = str(client_id or "").strip()
    if not cid:
        return None
    for row in rows or []:
        if _meta_client_message_id(getattr(row, "metadata_", None)) == cid:
            return getattr(row, "id", None)
    return None


class QASubmitRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128, description="会话 ID")
    username: str = Field(default="", description="前端显式传的当前登录用户（兜底：token 失效时用，token 有效则以 token sub 为准防伪造）")


class TicketAckRequest(BaseModel):
    session_id: str = Field(..., description="会话 ID")
    dispatch_id: str = Field(default="", description="派单系统内部工单 ID")
    status: str = Field(default="dispatched", description="派单状态")


class TicketConfirmRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    overrides: dict = Field(default_factory=dict, description="用户修改后的字段")
    username: str = Field(default="", description="前端显式传的当前登录用户（兜底：token 失效时用）")
    save_draft: bool = Field(False, description="True=保存草稿（DRAFT 状态），不正式提交")


class QuickTicketPrepareRequest(BaseModel):
    """快速提单（ORS-1332）：版本面板选定后生成草稿。"""
    session_id: str = Field(..., min_length=1, max_length=128)
    project: str = Field(..., min_length=1, max_length=255, description="项目名称")
    project_id: str = Field(default="", max_length=255, description="项目编码（可空，服务端复核）")
    usp_version: Optional[dict] = Field(
        default=None, description="USP 版本 {id, semver}；USP产品 必填（或 usp_version_pending=true）")
    usp_version_pending: bool = Field(
        default=False, description="USP 版本待定：提单人暂不知道版本，后续在工单里关联")
    username: str = Field(default="", description="前端显式传的当前登录用户（兜底：token 失效时用）")


async def get_pipeline() -> AiDiagnosisPlatform:
    return await get_diagnosis_platform()


archive_router = APIRouter(prefix="/api/ai/archive", tags=["archive-ai"])

kb_router = APIRouter(prefix="/api/ai/kb", tags=["kb-ai"])

_SUPPLEMENT_MERGE_PROMPT = """你是仓储物流机器人售后知识库的编辑。下面是同一知识点下多位工程师分别写的答案草稿，请汇总成一份标准答案。

知识点：{title}
知识点说明：{description}

草稿：
{drafts}

要求：
1. 合并所有有价值的信息；同一事实只保留一处；不同草稿说法冲突时用更保守/更具体的表述并注明适用条件，禁止臆造草稿之外的内容
2. 结构：先用 1~2 句给出结论或判断，再给排查/操作步骤（有序列表），最后写注意事项（如有）
3. 不要出现「有工程师认为」「根据草稿」这类元信息，直接给答案
4. 保留草稿中的具体参数、命令、界面路径、故障码、车型等关键实体
5. 输出 markdown 正文即可，不要一级标题（外层会自动加 H1）"""


class SupplementMergeReq(BaseModel):
    title: str
    description: str = ""
    drafts: List[dict] = []


async def _dense_search_best_domain(service, query: str, top_k: int, tag: str) -> list:
    """向量检索 team/company，取 top1 更高的那个域的 top_k（搜索框只给最相关的一个域）。"""
    per_domain = []
    for domain in ("team", "company"):
        try:
            part = await asyncio.wait_for(
                service.retrieve_dense_domain(query, domain, top_k=top_k),
                timeout=8,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[{tag}] {domain} 检索失败: {type(e).__name__}: {str(e)[:200]}")
            part = []
        items = []
        seen = set()
        for r in part or []:
            source_file = str(getattr(r, "source_file", "") or "")
            if source_file.startswith(".") or "/." in source_file or "_bak_" in source_file:
                continue
            title = str(getattr(r, "title", "") or "").strip()
            key = (source_file, title)
            if key in seen:
                continue
            seen.add(key)
            score = max(0.0, min(1.0, float(getattr(r, "vector_score", 0) or getattr(r, "score", 0) or 0)))
            items.append({
                "id": str(getattr(r, "id", "") or ""),
                "title": title,
                "content": str(getattr(r, "content", "") or "").strip(),
                "domain": str(getattr(r, "domain", "") or domain),
                "sub_domain": str(getattr(r, "sub_domain", "") or ""),
                "source_file": source_file,
                "score": round(score, 4),
            })
        items.sort(key=lambda item: item["score"], reverse=True)
        per_domain.append((domain, items[:top_k]))
    _, best_items = max(per_domain, key=lambda pair: pair[1][0]["score"] if pair[1] else -1)
    return best_items


@kb_router.get("/similar", summary="知识补充：相似知识检索（用户先搜后补）")
async def kb_similar(
    request: Request,
    q: str = Query(..., min_length=1, max_length=500),
    top_k: int = Query(3, ge=1, le=10),
):
    """按用户输入做纯向量检索（team/company 取匹配更好的域），返回 top3 标题/摘要/相似度。"""
    username, _ = _current_user(request)
    if not username:
        raise HTTPException(401, "未登录")
    query = (q or "").strip()
    if len(query) < 2:
        return {"items": []}
    try:
        from ai.core.retrieval import get_retrieval_service

        service = await get_retrieval_service()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-similar] 检索服务初始化失败: {type(e).__name__}: {str(e)[:200]}")
        return {"items": []}
    hits = await _dense_search_best_domain(service, query, top_k, "kb-similar")
    items = [{
        "kind": "kb",
        "id": hit["id"],
        "title": hit["title"],
        "snippet": hit["content"][:240],
        "domain": hit["domain"],
        "sub_domain": hit["sub_domain"],
        "source_file": hit["source_file"],
        "score": hit["score"],
    } for hit in hits[:top_k]]
    return {"items": items}


class KbAnswerPreviewReq(BaseModel):
    q: str = Field(..., min_length=1, max_length=500)
    top_k: int = Field(3, ge=1, le=5)


@kb_router.post("/answer-preview", summary="知识补充：检索 + 大模型预览「我要摇人」会怎么回答")
async def kb_answer_preview(request: Request, req: KbAnswerPreviewReq):
    """用现有知识库向量检索 top3 + 轻量模型，生成「我要摇人」对被搜标题的回答预览。"""
    username, _ = _current_user(request)
    if not username:
        raise HTTPException(401, "未登录")
    query = (req.q or "").strip()
    if len(query) < 2:
        return {"answer": "", "sources": [], "has_knowledge": False}
    try:
        from ai.core.retrieval import get_retrieval_service

        service = await get_retrieval_service()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-answer-preview] 检索服务初始化失败: {type(e).__name__}: {str(e)[:200]}")
        return {"answer": "", "sources": [], "has_knowledge": False, "degraded": True}

    items = await _dense_search_best_domain(service, query, req.top_k, "kb-answer-preview")
    if not items:
        return {"answer": "", "sources": [], "has_knowledge": False}
    # 召回置信度不够高时直接判定知识库没有相关内容，不浪费一次大模型调用
    min_score = float(os.getenv("KB_ANSWER_MIN_SCORE", "0.55"))
    if float(items[0].get("score") or 0) < min_score:
        return {"answer": "", "sources": [], "has_knowledge": False}

    context = "\n\n".join(
        f"【{item['title'] or '未命名'}】\n{item['content'][:1200]}" for item in items
    )
    try:
        from ai.core import get_intent_client

        llm = await get_intent_client()
        out = await asyncio.wait_for(
            llm.complete(
                prompt=(
                    "下面是知识库检索到的资料。请以「我要摇人」知识助手的口吻，仅基于这些资料"
                    f"回答用户问题：{query}\n\n资料：\n{context}\n\n"
                    "要求：直接回答问题，给出关键步骤/结论；资料不足时明确说现有知识库没有相关内容，"
                    "不要编造资料之外的信息；控制在 300 字以内。"
                ),
                system_prompt="你是仓储物流机器人售后知识助手，只基于给定资料回答。",
                max_tokens=450, temperature=0.2, thinking=False,
            ),
            timeout=25,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-answer-preview] LLM 生成失败: {type(e).__name__}: {str(e)[:200]}")
        return {"answer": "", "sources": items, "has_knowledge": True, "degraded": True}
    answer = (out or "").strip()
    return {
        "answer": answer,
        "sources": [{k: v for k, v in item.items() if k != "content"} for item in items],
        "has_knowledge": True,
        "degraded": not bool(answer),
    }


@kb_router.post("/supplement/merge", summary="知识补充：多份答案草稿 → AI 汇总标准答案")
async def kb_supplement_merge(req: SupplementMergeReq):
    """知识补充多人协作的汇总步：只做信息融合与结构化，不新增事实。"""
    drafts = [d for d in (req.drafts or []) if (d.get("content") or "").strip()]
    if not drafts:
        raise HTTPException(400, "草稿为空")
    body = "\n\n".join(
        f"【{d.get('author') or '成员'}】\n{(d.get('content') or '').strip()[:3000]}"
        for d in drafts)
    from ai.core.solution_distiller import _get_distill_llm  # 知识质量用 pro（SOLUTION_DISTILL_MODEL）
    llm = await _get_distill_llm()
    try:
        out = await asyncio.wait_for(
            llm.complete(
                prompt=_SUPPLEMENT_MERGE_PROMPT.format(
                    title=req.title[:120], description=(req.description or "")[:500], drafts=body),
                max_tokens=3000, temperature=0.2, thinking=False),
            timeout=150)
    except Exception as e:
        raise HTTPException(502, f"汇总失败: {type(e).__name__}: {e}")
    text = (out or "").strip()
    # 去掉模型可能自带的一级标题（外层按知识点标题加 H1）
    text = re.sub(r"^#\s+.+\n+", "", text, count=1)
    if not text:
        raise HTTPException(502, "汇总结果为空")
    return {"content_md": text}


class KBIngestFileReq(BaseModel):
    path: str  # 相对 kb 根，如 team/kb_supplement/xxx.md


@kb_router.post("/ingest/file", summary="增量入库单个 KB 文件（团队知识按篇更新）")
async def kb_ingest_file(req: KBIngestFileReq):
    """只把这一篇的 chunk 嵌进当前活跃 team 集合：先按 source_file 删旧块，再 upsert。

    不重建集合、不切指针，秒级完成——用于「审核通过后立刻能在我要摇人里问到」。
    全量重建只在换 embedding 模型/文档大改时做。
    """
    from ai import config as ai_config
    from ai.config import get_active_collection_for
    from ai.ingestion.parsers.kb_markdown import KBDomainIngester
    from qdrant_client import QdrantClient
    from qdrant_client import models as qm

    rel = (req.path or "").strip().lstrip("/")
    # 允许 team 域下任意 md：知识补充（kb_supplement/）与内容修订（如 USP/faq/faq.md）
    # 都能按篇增量更新；仍限制在 team 域、必须是 .md，防止越权写其它域。
    if not rel.startswith("team/") or not rel.endswith(".md"):
        raise HTTPException(400, "只允许入库 team 域下的 .md 文件")

    kb_dir = ai_config._KB_DIR  # noqa: SLF001
    abs_path = (kb_dir / rel).resolve()
    if kb_dir not in abs_path.parents or not abs_path.is_file():
        raise HTTPException(404, "文件不存在")

    col = get_active_collection_for("team")
    if not col:
        raise HTTPException(500, "team 域活跃集合为空，无法增量入库")

    wanted = rel[len("team/"):]  # payload.source_file 是相对 kb/team 的路径
    ing = KBDomainIngester("team", kb_root=kb_dir)
    # 按篇增量：KBDomainIngester 默认 rebuild=True，embed_and_upsert 会先删掉整个集合再写，
    # 只入库一篇却清空全库（曾把生产 team 集合清成 0 点）。这里必须关掉。
    ing.rebuild = False
    entries = [e for e in ing.parse() if str(e.source_file) == wanted]
    chunks = [ing.to_chunk(e) for e in entries]

    cfg = get_ai_config()
    client = QdrantClient(host=cfg.qdrant_host, port=cfg.qdrant_port,
                          timeout=cfg.qdrant_timeout)
    try:
        # 同一文件重新入库：先删旧块，避免改短后残留
        try:
            client.delete(
                collection_name=col,
                points_selector=qm.FilterSelector(filter=qm.Filter(must=[
                    qm.FieldCondition(key="source_file", match=qm.MatchValue(value=wanted)),
                ])),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-ingest] 删除旧块失败（继续 upsert）: {e}")
        if chunks:
            await ing.embed_and_upsert(chunks, col, client=client)
    finally:
        try:
            client.close()
        except Exception:
            pass

    logger.info(f"[kb-ingest] {wanted} → {col}，chunks={len(chunks)}")
    return {"code": 0, "collection": col, "chunks": len(chunks), "source_file": wanted}


@kb_router.post("/convert-document", summary="知识补充：上传文档 → Markdown（原件留底）")
async def kb_convert_document(
    http_req: Request,
    file: UploadFile = File(..., description="docx / pdf / txt / md，≤30MB"),
):
    """把接单人上传的文档转成 Markdown 插入答案编辑器。

    - docx 用 pandoc 转 GFM，内嵌图片抽出来传附件桶并改写为附件链接；
    - pdf 用 pdfplumber 抽文本（扫描版明确报错）；
    - 原件存附件桶留底，返回 object_path（审核通过时一并转存到知识库 media/）。
    仅登录用户可调用；转换是阻塞 IO，放线程池跑。
    """
    username, _ = _current_user(http_req)
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    from ai.core.doc_convert import MAX_DOC_BYTES, DocConvertError, convert_document

    data = await file.read(MAX_DOC_BYTES + 1)
    if len(data) > MAX_DOC_BYTES:
        raise HTTPException(status_code=413, detail="文件不能超过 30MB")
    try:
        out = await run_in_threadpool(convert_document, file.filename or "", data)
    except DocConvertError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-doc] 文档转换失败 {file.filename}: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail="文档转换失败，请换一个文件重试")
    return {"code": 0, "data": out}


class ArchiveGenerateRequest(BaseModel):
    task_id: int


@archive_router.post("/generate/stream", summary="归档报告 AI 初稿（SSE 流式生成）")
async def archive_generate_stream(
    req: ArchiveGenerateRequest,
    http_req: Request,
):
    """处理人点「开始归档」后由前端调用。SSE 事件：
    status{msg} / title{text} / delta{text} / done{report_id,version,chars}
    / error{msg} / skipped{msg}（处理人已手写，AI 初稿弃用）。

    生成与连接解耦：断开后台任务照常完成落库；同单进行中 409（前端走轮询兜底）。"""
    username, _ = _current_user(http_req)
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    from ai.core import archive_flow
    queue: asyncio.Queue = asyncio.Queue()
    ok = archive_flow.spawn_generation(req.task_id, queue, username)
    if not ok:
        raise HTTPException(status_code=409, detail="该工单报告正在生成中")

    async def sse():
        import asyncio as _aio
        try:
            while True:
                ev = await queue.get()
                yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if ev["type"] in ("done", "error"):
                    break
        except _aio.CancelledError:
            # 连接断开：后台任务继续完成落库，前端走轮询兜底
            return

    return StreamingResponse(sse(), media_type="text/event-stream")


def _current_user(request: Request) -> tuple[str, bool]:
    """从 Authorization 头解出 (username, is_admin)；无效/缺失返回 ('', False)。"""
    auth = request.headers.get("Authorization", "")
    return _current_user_from_header(auth)


def _current_user_from_header(authorization: str) -> tuple[str, bool]:
    """从 Authorization header 值解出 (username, is_admin)；无效/缺失返回 ('', False)。"""
    from app.core.security import decode_token  # 惰性：避免启动期触发 backend 装配
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not token:
        return "", False
    payload = decode_token(token)
    if not payload:
        return "", False
    username = (payload.get("sub") or "").strip()
    if not username:
        return "", False
    is_admin = False
    try:
        from app.core.database import get_user_with_roles
        user = get_user_with_roles(username) or {}
        perms = user.get("permissions") or []
        is_admin = "admin" in perms
    except Exception:
        pass
    return username, is_admin


@qa_router.get("/skills", summary="我要摇人可用 Skill 能力列表")
async def list_qa_skills(http_req: Request) -> dict:
    """输出前端 Skill 选择器可展示的公开能力清单。

    这里只返回展示与调用引导所需字段，不暴露 object_path、内部实现或配置。
    """
    username, _ = _current_user(http_req)
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    from ai.agents.AiDiagnosisPlatform.skills import skill_registry
    return {
        "code": 0,
        "data": {"skills": skill_registry.list_manifests(scene="call", enabled_only=True)},
    }


@qa_router.get("/reference-tickets", summary="可引用的历史工单列表")
async def list_reference_tickets(
    http_req: Request,
    keyword: str = Query("", max_length=80, description="按工单号/标题/描述搜索"),
    limit: int = Query(20, ge=1, le=50, description="返回条数"),
) -> dict:
    """工具面板「引用历史工单」选择器数据源。

    权限口径与 pipeline._ticket_visible_to 对齐：只返回当前用户创建或被指派的
    工单（username/users.id 双形态 identity_keys），不含草稿与知识补充/学习审核
    等内部工单；按创建时间倒序。支持按编号（#123/123）或标题/描述关键词搜索。
    """
    username, _ = _current_user(http_req)
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    try:
        from app.models.task import Task, TaskStatus
        from app.core.db import SessionLocal
        from app.core.user_identity import identity_keys
        from app.services.user_service import UserService
        from sqlalchemy import desc, or_

        _keys = identity_keys(username) or [username]
        user_map = UserService.get_user_map()
        db = SessionLocal()
        try:
            q = db.query(Task).filter(
                Task.source.in_(["ai", "manual"]),
                Task.status != TaskStatus.DRAFT,
                or_(Task.created_by.in_(_keys), Task.assigned_to.in_(_keys)),
            )
            kw = (keyword or "").strip()
            if kw:
                cond = Task.title.contains(kw) | Task.description.contains(kw)
                kw_id = kw.lstrip("#")
                if kw_id.isdigit():
                    cond = cond | (Task.id == int(kw_id))
                q = q.filter(cond)
            rows = q.order_by(desc(Task.created_at)).limit(limit * 3).all()

            def _enum_val(v):
                return getattr(v, "value", v) or ""

            items = []
            for r in rows:
                meta = r.metadata_info if isinstance(r.metadata_info, dict) else {}
                if meta.get("ticket_kind") == "kb_supplement":
                    continue
                if meta.get("kind") == "learning_article_review":
                    continue
                items.append({
                    "id": r.id,
                    "title": r.title or "",
                    "status": _enum_val(r.status),
                    "type": _enum_val(r.task_type),
                    "project": r.project_name or "",
                    "created_at": r.created_at.isoformat() if r.created_at else "",
                    "updated_at": r.updated_at.isoformat() if r.updated_at else "",
                    "created_by_name": user_map.get(r.created_by, r.created_by or ""),
                    "assigned_to_name": (
                        user_map.get(r.assigned_to, r.assigned_to)
                        if r.assigned_to else ""),
                })
                if len(items) >= limit:
                    break
            return {"code": 0, "data": {"items": items}}
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"[reference-tickets] 查询失败: {e}")
        return {"code": 1, "message": "获取历史工单失败", "data": {"items": []}}


@qa_router.post("/ask", summary="统一问答（含诊断追问与提单）")
async def ask_question(
    qa_req: QAAskRequest,
    http_req: Request,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    username, _ = _current_user(http_req)
    # token 失效 → 返回 401，触发前端 fetchWithAuth 刷新重试，避免自动提单 created_by=""
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    qa_request = DiagnosisRequest(session_id=qa_req.session_id, query=qa_req.query,
                           skip_retrieval=qa_req.skip_retrieval, created_by=username,
                           web_search=qa_req.web_search,
                           skill_id=(qa_req.skill_id or "").strip(),
                           attachment_object_path=(qa_req.attachment_object_path or "").strip(),
                           reference_ticket_id=qa_req.reference_ticket_id,
                           reference_ticket_ids=qa_req.reference_ticket_ids)
    try:
        result = await pipeline.run_with_timeout(qa_request, timeout=30.0)
    except Exception as e:
        return {"code": 1, "message": f"系统错误: {str(e)}"}
    if "code" not in result:
        result["code"] = 0
    return result


def _load_backend_chat_deps():
    """懒加载后端共享会话落库依赖（保持 AI 启动不装配 backend app）。

    单独成函数便于 SSE 生成器捕获导入异常：若在 async generator 内裸抛，
    Starlette 已发出 HTTP 200 响应头，前端只能收到空流并停在「思考中」。
    """
    from app.core.db import AsyncSessionLocal
    from app.modules.call.schemas.message import MessageCreate, MessageUpdate
    from app.modules.call.services.message_service import MessageService
    return AsyncSessionLocal, MessageCreate, MessageUpdate, MessageService


@qa_router.post("/ask/stream", summary="流式问答（SSE）")
async def ask_question_stream(
    qa_req: QAAskRequest,
    http_req: Request,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
):
    username, _ = _current_user(http_req)
    # token 失效 → 在 SSE 流开启前返回 401，触发前端 fetchWithAuth 刷新重试。
    # 若放进 sse() 内部抛出，HTTP 状态已是 200，前端刷新逻辑无法触发 → 自动提单 created_by=""。
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    async def sse():
        try:
            (
                AsyncSessionLocal, MessageCreate, MessageUpdate, MessageService,
            ) = _load_backend_chat_deps()
        except Exception as e:  # noqa: BLE001
            err_msg = f"AI 服务初始化失败: {type(e).__name__}: {e}"
            logger.exception(
                f"[sse] sid={qa_req.session_id[:8]} 后端依赖加载失败"
            )
            yield (
                "event: error\n"
                f"data: {json.dumps({'error': err_msg}, ensure_ascii=False)}\n\n"
            )
            return

        t0 = time.perf_counter()
        qa_request = DiagnosisRequest(session_id=qa_req.session_id, query=qa_req.query,
                           skip_retrieval=qa_req.skip_retrieval, created_by=username,
                           language=(qa_req.language or "").strip(),
                           web_search=qa_req.web_search,
                           skill_id=(qa_req.skill_id or "").strip(),
                           attachment_object_path=(qa_req.attachment_object_path or "").strip(),
                           reference_ticket_id=qa_req.reference_ticket_id,
                           reference_ticket_ids=qa_req.reference_ticket_ids)
        first = False
        _sse_trace: list[str] = []
        _stream_failed = False
        _sse_token_count = 0
        import asyncio  # producer-consumer 解耦：Queue/create_task/CancelledError

        def _flush_tokens():
            nonlocal _sse_token_count
            if _sse_token_count > 0:
                _sse_trace.append(f"token({_sse_token_count}c)")
                _sse_token_count = 0

        # ── 后端增量落库准备（仅当前端传入 conversation_id 时启用）──
        persist_msg_id = qa_req.assistant_message_id
        user_msg_id: Optional[int] = None
        db = None

        # 流式开头统一落库本轮消息（单写入方+幂等）：
        #   1) user 消息：persist_user_message=True 时确保存在——前端已写（metadata 含
        #      client_message_id）则复用该行，否则代建。响应丢失后同键重发不会产生重复行。
        #   2) assistant 占位：parent_message_id 指向 user 行；同 user 下已有占位（上次
        #      重试遗留）则复用。sequence 按创建顺序递增 → DB 顺序天然「问题在上、回答在下」，
        #      与前端写入/网络时序彻底解耦。
        # 旧前端不传 persist_user_message → 走原逻辑（只建 assistant 占位），行为不变。
        if qa_req.conversation_id:
            try:
                from sqlalchemy import select as _select, update as _update
                from app.modules.call.models.message import (
                    Message as _Message, MessageRole as _MessageRole)
                db = AsyncSessionLocal()
                _cid = int(qa_req.conversation_id)
                _client_id = (qa_req.client_message_id or "").strip()
                # 1) user 消息：persist_user_message=True 时确保存在——前端已写
                #    （metadata 含 client_message_id）则复用，否则代建。这样前端
                #    append 失败也不会出现「只有回答没有问题」，重试同键不重复。
                if qa_req.persist_user_message and _client_id:
                    # metadata_ 是双层编码 JSON 字符串，不能用 LIKE 匹配引号；
                    # 取最近 100 条 user 消息解析出 client_message_id 精确比对。
                    _user_rows = await db.execute(
                        _select(_Message)
                        .where(
                            _Message.conversation_id == _cid,
                            _Message.role == _MessageRole.USER,
                        )
                        .order_by(_Message.id.desc())
                        .limit(100))
                    user_msg_id = _pick_existing_user_message_id(
                        _user_rows.scalars().all(), _client_id)
                    if user_msg_id is None:
                        _um = await MessageService.create_message(db, MessageCreate(
                            conversation_id=_cid,
                            role="user",
                            content=qa_req.query,
                            message_type="text",
                            metadata_=json.dumps(
                                {"client_message_id": _client_id}, ensure_ascii=False),
                        ))
                        user_msg_id = _um.id
                # 2) assistant 占位：同一 user 下已有占位（上次重试遗留）则复用，
                #    避免重复请求产生多条相同回答；复用时清空旧内容重新流式写入。
                if persist_msg_id is None:
                    _reused_assistant = None
                    if user_msg_id is not None:
                        _reused_assistant = await db.scalar(
                            _select(_Message.id).where(
                                _Message.conversation_id == _cid,
                                _Message.role == _MessageRole.ASSISTANT,
                                _Message.parent_message_id == user_msg_id,
                            ).order_by(_Message.id.desc()).limit(1))
                    if _reused_assistant is not None:
                        persist_msg_id = _reused_assistant
                        await db.execute(_update(_Message).where(
                            _Message.id == persist_msg_id).values(content=""))
                    else:
                        msg = await MessageService.create_message(db, MessageCreate(
                            conversation_id=_cid,
                            role="assistant",
                            content="",
                            message_type="text",
                            parent_message_id=user_msg_id,
                        ))
                        persist_msg_id = msg.id
                    yield f"event: message_created\ndata: {json.dumps({'message_id': persist_msg_id, 'user_message_id': user_msg_id}, ensure_ascii=False)}\n\n"
            except Exception as e:
                logger.warning(f"[sse] 建 assistant 消息失败（降级为不持久化） sid={qa_req.session_id[:8]}: {e}")
                if db is not None:
                    await db.close()
                db = None
                persist_msg_id = None

        # ── producer-consumer 解耦 ──
        # pipeline 放到独立后台任务（producer），不受 SSE 客户端断连取消。
        # 客户端刷新/关页时 consumer 被取消，producer 仍在后台继续生成 + 增量落库，
        # 刷新后前端从 DB 即可读到完整回复（首 token 前断连也有占位消息兜底）。
        queue = asyncio.Queue()
        _SENTINEL = object()

        async def producer():
            acc = ""
            last_persist = 0.0
            PERSIST_MS = 0.8
            # 落库改为后台任务 + 串行锁：早期 fire-and-forget 用线程池踩坑
            # （工作线程 get_event_loop 抛异常被吞 → 落库从未执行），但用
            # asyncio.create_task 是安全的——不再 inline await 阻塞 token 转发
            # （inline await 时 DB 写稍慢会周期性卡流，前端表现为吐字卡顿）。
            _persist_tasks = set()
            _persist_lock = asyncio.Lock()

            async def _do_persist(content: str):
                nonlocal _persist_tasks
                # 重试 + 换 session：原 session 可能已失效（长流期间连接闲置被断）。
                # 最终落库失败曾被 warning 吞掉 → DB 停在节流写的部分内容
                # （0825 事故：补充轮只剩单字「请」）。
                for attempt, delay in enumerate((0.0, 0.5, 1.0)):
                    if delay:
                        await asyncio.sleep(delay)
                    session = db if attempt == 0 else AsyncSessionLocal()
                    try:
                        async with _persist_lock:
                            await MessageService.update_message(
                                session, persist_msg_id, MessageUpdate(content=content))
                        if session is not db:
                            try:
                                await session.close()
                            except Exception:
                                pass
                        return
                    except Exception as e:
                        logger.warning(f"[sse] 增量落库失败(第{attempt + 1}次) "
                                       f"sid={qa_req.session_id[:8]} msg_id={persist_msg_id}: {e}")
                        if session is not db:
                            try:
                                await session.close()
                            except Exception:
                                pass
                logger.error(f"[sse] 增量落库最终失败 sid={qa_req.session_id[:8]} "
                             f"msg_id={persist_msg_id} len={len(content)}")

            def _persist_bg(content: str, force: bool = False):
                """节流落库（后台执行，不阻塞流）。force=True 走同步等待。"""
                nonlocal last_persist
                now = time.perf_counter()
                if not force and (now - last_persist) < PERSIST_MS:
                    return
                last_persist = now
                task = asyncio.create_task(_do_persist(content))
                _persist_tasks.add(task)
                task.add_done_callback(_persist_tasks.discard)

            try:
                async for event in pipeline.run_stream(qa_request):
                    ev_type = event.get("event")
                    if ev_type == "token":
                        acc += event.get('data', '')
                        if db is not None and persist_msg_id is not None:
                            _persist_bg(acc)
                    elif ev_type == "status":
                        # 提交/补信息阶段清空 acc（系统话术会重新流式），保证 DB 与前端展示一致。
                        # 同时刷新节流计时：清空后第一个 token 距上次落库常超 0.8s，
                        # 不刷新会把「请」这类单字/超短前缀立即写进 DB，若流结束的
                        # 最终落库失败，DB 终态就停在单字（0825 生产事故）。
                        stage = event.get('data', {}).get('stage', '?')
                        if stage in ('need_info', 'need_fields', 'review', 'submit_failed'):
                            acc = ""
                            last_persist = time.perf_counter()
                    elif ev_type == "result":
                        # 选择题候选 + 相关手册持久化到消息 metadata_（前端切会话/
                        # 刷新后仍可渲染按钮；md 对话记录渲染成编号列表文字）。
                        # project_choices=项目题（0827）/ vehicle_choices=车型
                        # 追问气泡（0930）/ vehicle_sop_docs=本轮命中的操作手册
                        # （ORS-1082）。
                        # ⚠️ 三者必须**一次性合并写入**：update_message 的
                        # metadata_ 是整字段覆盖，逐 key 先后写会互相抹掉
                        # （旧代码两个 key 靠「互斥出现」侥幸没撞，ORS-1082 的
                        # 手册与车型选项同轮出现就会撞）。
                        # fire-and-forget：不阻塞 result 事件转发，失败仅告警。
                        # 必须用独立 session：与 _do_persist 并发共享 db 会撞
                        # SQLAlchemy session 并发限制（commit() can't be called
                        # here / _prepare_impl already in progress），0911 测试环境
                        # 出题轮 metadata 全部写入失败即此因。
                        _meta_payload = {}
                        for _meta_key in ("project_choices", "vehicle_choices",
                                         "vehicle_sop_docs", "artifacts"):
                            _meta_vals = (event.get('data') or {}).get(_meta_key)
                            if isinstance(_meta_vals, list) and _meta_vals:
                                _meta_payload[_meta_key] = _meta_vals
                        if persist_msg_id is not None and _meta_payload:

                            async def _persist_choices_meta(payload=_meta_payload):
                                session = AsyncSessionLocal()
                                try:
                                    await MessageService.update_message(
                                        session, persist_msg_id,
                                        MessageUpdate(metadata_=payload))
                                except Exception as e:
                                    logger.warning(
                                        f"[sse] choices/meta 落 metadata 失败 "
                                        f"sid={qa_req.session_id[:8]} msg_id={persist_msg_id}: {e}")
                                finally:
                                    try:
                                        await session.close()
                                    except Exception:
                                        pass
                            _meta_task = asyncio.create_task(_persist_choices_meta())
                            _persist_tasks.add(_meta_task)
                            _meta_task.add_done_callback(_persist_tasks.discard)
                        if _meta_payload.get("artifacts") and persist_msg_id is not None:
                            await _meta_task
                    await queue.put(event)
                # 流结束：先排空后台节流任务再写终态。
                # 0825 事故（补充轮只剩单字「已」）：pipeline 兜底路径逐字符 yield，
                # 首字符触发 _persist_bg 的 create_task，其余字符被节流挡住；
                # 流结束的最终全量落库先 await 让出事件循环，锁队列里那个单字
                # task 后拿到锁执行，把完整内容覆盖回首字快照。先 gather 排空，
                # 保证终态写入永远是最后一次。
                if _persist_tasks:
                    await asyncio.gather(*_persist_tasks, return_exceptions=True)
                if db is not None and persist_msg_id is not None:
                    try:
                        await _do_persist(acc)
                    except Exception:
                        pass
                # 标题异步生成：流结束后等它落地（上限 8s），补发 event: title。
                # 前端 ChatPanel 靠这个事件刷新会话标题;异步化后 result.title 恒空,
                # 不补发前端就永远显示「新建会话」。超时/失败静默降级。
                # 只等 2s：标题慢时不能把 done 拖住（旧值 8s，长回答尾延迟叠加
                # 更明显）；DB 侧 _title_bg 仍会写完，前端流结束后会刷新会话列表。
                try:
                    _title = await asyncio.wait_for(
                        pipeline.collect_title(qa_req.session_id), timeout=2.0)
                except Exception:
                    _title = ""
                if _title:
                    await queue.put({"event": "title", "data": {"title": _title}})
                await queue.put(_SENTINEL)
            except Exception as e:
                # 异常：保留已接收内容（同样先排空后台任务，防止单字快照后写覆盖）
                if _persist_tasks:
                    await asyncio.gather(*_persist_tasks, return_exceptions=True)
                if db is not None and persist_msg_id is not None and acc:
                    try:
                        await _do_persist(acc)
                    except Exception:
                        pass
                await queue.put(("__error__", str(e)))
            finally:
                # 等后台落库任务收尾后再关 DB，避免连接在写入中途被关闭
                if _persist_tasks:
                    await asyncio.gather(*_persist_tasks, return_exceptions=True)
                if db is not None:
                    await db.close()

        producer_task = asyncio.create_task(producer())

        # ── 打字机平滑：上游（中转站 claude/gpt）token 常以中块突发到达
        # （~40字/块、间隔 700-1000ms），直接转发会「卡一下出一坨」。
        # 这里把 token 入队，按固定节奏小块重放（40ms/12字上限，300字/秒），
        # 突发被摊平；小模型/真流式场景下块都低于阈值，基本直通。
        _tok_buf = collections.deque()
        _last_emit = 0.0
        _PACER_INTERVAL = 0.04
        _PACER_CHARS = 12

        try:
            # consumer 心跳保活：producer（LLM thinking）长时间无产出时插入 ": ping"
            async def _drain():
                while True:
                    event = await queue.get()
                    yield event
                    if event is _SENTINEL or (isinstance(event, tuple) and len(event) == 2 and event[0] == "__error__"):
                        return

            async def _drain_paced():
                """按节奏小块重放缓冲中的 token（每次最多 _PACER_CHARS 字）。

                只有真实积压（缓冲 ≥ _PACER_CHARS 字）才限速。旧实现每收到一个
                token 事件就 sleep 40ms，而真流式每个事件通常只有 1–4 个字，
                输出被压到 25–50 字/秒（1211 生产实测 47.6 字/秒）——1500 字
                回答生成完还要再等 30–40 秒才显示完，用户感知为「一直思考中」。
                缓冲不足一档时直接放行，前端自身有打字机负责平滑。
                """
                nonlocal _last_emit
                while _tok_buf:
                    if len(_tok_buf) >= _PACER_CHARS:
                        now = time.perf_counter()
                        wait = _PACER_INTERVAL - (now - _last_emit)
                        if wait > 0:
                            await asyncio.sleep(wait)
                    out, chars = [], 0
                    while _tok_buf and chars < _PACER_CHARS:
                        item = _tok_buf.popleft()
                        out.append(item)
                        chars += len(item)
                    _last_emit = time.perf_counter()
                    yield f"data: {json.dumps({'token': ''.join(out)}, ensure_ascii=False)}\n\n"

            async for event in _heartbeat_agen(_drain()):
                if event is None:
                    yield _HEARTBEAT_SSE
                    continue
                if event is _SENTINEL:
                    if _tok_buf:
                        _rest = ''.join(_tok_buf)
                        _tok_buf.clear()
                        yield f"data: {json.dumps({'token': _rest}, ensure_ascii=False)}\n\n"
                    break
                if isinstance(event, tuple) and len(event) == 2 and event[0] == "__error__":
                    if _tok_buf:
                        _rest = ''.join(_tok_buf)
                        _tok_buf.clear()
                        yield f"data: {json.dumps({'token': _rest}, ensure_ascii=False)}\n\n"
                    err_msg = event[1]
                    yield f"data: {json.dumps({'token': f'[AI 服务异常: {err_msg[:80]}]'}, ensure_ascii=False)}\n\n"
                    _flush_tokens()
                    logger.error(f"[sse] sid={qa_req.session_id[:8]} q={qa_req.query[:80]} "
                                 f"→ {' | '.join(_sse_trace)} | ERROR: {err_msg}")
                    yield f"event: error\ndata: {json.dumps({'error': err_msg})}\n\n"
                    _stream_failed = True
                    break
                ev_type = event.get("event")
                if ev_type == "token":
                    if not first:
                        first = True
                        yield f"event: first_token\ndata: {json.dumps({'ms': round((time.perf_counter() - t0) * 1000)}, ensure_ascii=False)}\n\n"
                    _sse_token_count += len(event.get('data', ''))
                    _tok_buf.extend(event.get('data', ''))
                    async for _sse in _drain_paced():
                        yield _sse
                elif ev_type == "result":
                    # 流收尾前把剩余缓冲一次性放出（不拖尾）
                    if _tok_buf:
                        _rest = ''.join(_tok_buf)
                        _tok_buf.clear()
                        yield f"data: {json.dumps({'token': _rest}, ensure_ascii=False)}\n\n"
                    _flush_tokens()
                    _sse_trace.append(f"result")
                    yield f"event: result\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                elif ev_type == "title":
                    yield f"event: title\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
                else:
                    _flush_tokens()
                    _sdata = event.get('data', {}) or {}
                    stage = _sdata.get('stage', '?')
                    _stool = _sdata.get('tool') or ''
                    _sphase = _sdata.get('phase') or ''
                    _sdetail = ""
                    if _stool:
                        _sdetail = f":{_stool}" + (f"/{_sphase}" if _sphase else "")
                    _sse_trace.append(f"status{{{stage}{_sdetail}}}")
                    yield f"event: status\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"
            _flush_tokens()
            # 出错后不再补发 done：error/done 双终态会让客户端把截断流当成功。
            if not _stream_failed:
                total_ms = round((time.perf_counter() - t0) * 1000)
                logger.info(f"[sse] sid={qa_req.session_id[:8]} q={qa_req.query[:80]} "
                            f"→ {' | '.join(_sse_trace)} | done({total_ms}ms)")
                yield f"event: done\ndata: {json.dumps({'total_ms': total_ms})}\n\n"
        except asyncio.CancelledError:
            # 客户端断连（刷新/关页）：consumer 取消，但 producer 后台继续生成 + 落库。
            # 不 await producer_task（会被取消），让它独立完成；刷新后前端从 DB 读到完整回复。
            logger.info(f"[sse] 客户端断连，producer 后台继续 sid={qa_req.session_id[:8]}")
            raise

    return StreamingResponse(sse(), media_type="text/event-stream")


@qa_router.post("/submit", summary="生成工单并存库")
async def submit_ticket(
    request: Request,
    body: QASubmitRequest,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    username, _ = _current_user(request)  # token 解析（有效时权威，防伪造）
    if not username:
        username = (getattr(body, "username", "") or "").strip()  # token 失效 → 用前端显式传的兜底
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    try:
        result = await pipeline.submit(session_id=body.session_id, created_by=username)
        if "code" not in result:
            result["code"] = 0
        return result
    except Exception as e:
        logger.error(f"转工单接口异常: session_id={body.session_id}, user={username}, error={e}", exc_info=True)
        return {"code": 1, "message": f"工单生成失败: {str(e)}"}


@qa_router.get("/ticket", summary="获取工单数据")
async def get_ticket(session_id: str = Query(..., description="会话 ID")):
    try:
        mgr = await get_memory_manager()
        memory = await mgr.get_memory(session_id)
        agent_state = memory.metadata.get("agent_state", {})
        # 主路径：已提交工单(phase=escalated/resolved)——历史工单详情全部命中此分支。
        # DB(tasks 表)在 submit 时已通过 upsert_task 持久化完整工单快照(含 diagnosis/
        # 类型专属字段/special_notes/attachments/发起人/处理人等)，task_to_dict 一次查库
        # 即可还原全部字段，ticket_id 即数字 Task.id(前端催办/上报/评论/撤回依赖)。
        # 不再调 pipeline.get_ticket→_build_ticket：后者每次都用 LLM 重新生成工单(单次
        # 推理 2-3s，占 TTFB 98%)，且 submit 后 _reset_state_after_submit 已清空诊断状态，
        # 重跑出的 diagnosis 反而为空；其生成结果几乎全被 DB 字段覆盖，纯冗余。
        if agent_state.get("phase") in ("escalated", "resolved"):
            from ai.core.task_adapter import task_to_dict
            task = _resolve_ai_task(session_id)
            if task is not None:
                logger.info(f"工单详情命中 DB 快照(跳过 LLM 生成): session_id={session_id[:20]}, task_id={task.id}")
                return {"code": 0, "data": task_to_dict(task)}
            # phase 标记已提交但 DB 行缺失：数据异常(submit 必然写过 DB)。
            # 不再用 LLM 兜底——submit 后诊断状态已清空、Redis 会话可能已过期，
            # LLM 现编出的工单既残缺又与真实数据不一致，反而误导。直接报错。
            logger.warning(f"工单详情异常: phase 标记已提交但 DB 无行, session_id={session_id[:20]}")
            return {"code": 1, "message": "工单数据异常（未在系统中找到对应记录），请联系管理员核查"}

        # 降级：MySQL tasks 表中已有记录但 Redis 内存丢失（Redis 重启/过期等场景）
        from ai.core.task_adapter import task_to_dict
        from app.models.task import Task
        from app.core.db import SessionLocal
        db = SessionLocal()
        try:
            task = db.query(Task).filter(
                Task.source == "ai",
                Task.external_id.like(f"{session_id}%"),
            ).order_by(Task.id.desc()).first()
            if task:
                logger.info(f"MySQL 降级命中工单: session_id={session_id[:20]}, task_id={task.id}")
                return {"code": 0, "data": task_to_dict(task)}
        finally:
            db.close()

        return {"code": 1, "message": "该会话尚未生成工单"}
    except Exception as e:
        return {"code": 1, "message": str(e)}


def _resolve_ai_task(session_id: str):
    """按 session_id 查 ai 来源 Task，返回 Task 对象（供取数字 id + 发起人/处理人）。

    优先按 (source, external_id) 精确匹配；external_id 可能因 ticket_seq 带了
    '#N' 后缀或超长走 sha1，故同时按 LIKE 兜底。
    """
    try:
        from ai.core.task_adapter import _external_id_for
        from app.models.task import Task
        from app.core.db import SessionLocal
        db = SessionLocal()
        try:
            exact = db.query(Task).filter(
                Task.source == "ai",
                Task.external_id == _external_id_for(session_id),
            ).order_by(Task.id.desc()).first()
            if exact:
                return exact
            return db.query(Task).filter(
                Task.source == "ai",
                Task.external_id.like(f"{session_id[:64]}%"),
            ).order_by(Task.id.desc()).first()
        finally:
            db.close()
    except Exception:
        return None



@qa_router.post("/ticket/ack", summary="派单确认回执")
async def ack_ticket(request: TicketAckRequest):
    try:
        mgr = await get_memory_manager()
        await mgr.remove_pending_ticket(request.session_id)
        memory = await mgr.get_memory(request.session_id)
        state = memory.metadata.get("agent_state", {})
        state["dispatch"] = {"dispatch_id": request.dispatch_id, "status": request.status}
        memory.metadata["agent_state"] = state
        await mgr.save_memory(memory)
        return {"code": 0, "data": {"session_id": request.session_id, "message": "已确认"}}
    except Exception as e:
        return {"code": 1, "message": str(e)}


@qa_router.post("/ticket/prepare", summary="生成工单草稿（路径1：按钮转工单）")
async def prepare_ticket(
    request: Request,
    body: QASubmitRequest,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    # 0903 路径统一：prepare 无项目来源时按名下项目出选择题，需要用户身份。
    # token 解析权威防伪造，失效时用前端显式传的兜底（与 confirm 同一模式）。
    username, _ = _current_user(request)
    if not username:
        username = (getattr(body, "username", "") or "").strip()
    try:
        result = await pipeline.prepare_ticket(
            session_id=body.session_id, created_by=username)
        return {"code": 0, "data": result}
    except Exception as e:
        logger.error(f"prepare_ticket 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


@qa_router.post("/ticket/quick", summary="快速提单：版本面板选定后生成草稿（ORS-1332）")
async def prepare_quick_ticket(
    request: Request,
    body: QuickTicketPrepareRequest,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    """USP产品 快速提单：前端版本面板选定版本后调用，服务端复核项目/版本并
    生成草稿（stage=draft_ready），前端复用现有确认弹窗提交。"""
    username, _ = _current_user(request)
    authenticated = bool(username)
    if not authenticated:
        username = (getattr(body, "username", "") or "").strip()
    try:
        result = await pipeline.prepare_quick_ticket(
            session_id=body.session_id,
            project_name=body.project,
            project_id=body.project_id,
            usp_version=body.usp_version,
            usp_version_pending=body.usp_version_pending,
            created_by=username,
            authenticated=authenticated,
        )
        # 业务错误（无快速单状态/项目不在名下/缺版本）直接返回 code=1，
        # 前端按 message 提示；成功才包 data（与 /ticket/prepare 同形）。
        if isinstance(result, dict) and result.get("code") == 1:
            return result
        return {"code": 0, "data": result}
    except Exception as e:
        logger.error(f"prepare_quick_ticket 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


@qa_router.post("/ticket/confirm", summary="确认提交工单（路径1：弹窗确认后）")
async def confirm_ticket(
    request: Request,
    body: TicketConfirmRequest,
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    username, _ = _current_user(request)  # token 解析（有效时权威，防伪造）
    authenticated = bool(username)
    if not authenticated:
        username = (getattr(body, "username", "") or "").strip()  # token 失效 → 用前端显式传的兜底
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    try:
        return await pipeline.confirm_submit(
            session_id=body.session_id, overrides=body.overrides,
            created_by=username, save_draft=body.save_draft,
            authenticated=authenticated,
        )
    except Exception as e:
        logger.error(f"confirm_ticket 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


def _ticket_step_items(rows) -> list[dict]:
    """task_steps 行 → 弹窗下拉选项：同名阶段合并（保留先出现的一条，按 name 去重）。

    历史/测试库可能残留同类型同名重复行（如「等待外部条件」「等待前置工单」各两条，
    工单 #1627），返回前按名称去重，避免下拉出现无法区分的同名项。
    """
    steps = []
    seen = set()
    for row in rows or []:
        name = str(getattr(row, "step_name", "") or "").strip()
        key = name.casefold()
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        steps.append({
            "id": row.id,
            "step_name": row.step_name,
            "sequence": row.sequence,
        })
    return steps


@qa_router.get("/ticket/steps", summary="按工单类型查协商阶段列表（提单弹窗下拉）")
async def get_ticket_steps(
    type: str = Query(..., description="工单类型：problem|bug|feature|support|other"),
) -> dict:
    """按工单类型返回 task_steps 模板步骤列表（按 sequence 升序、同名去重）。

    独立接口（不塞进 /ticket/prepare）：task_steps 后续会改成可配置，
    前端弹窗打开时按类型实时拉取，天然支持配置变更。
    """
    try:
        from app.models.task import TaskStep, TaskType
        from app.core.db import SessionLocal
        # 类型校验：非法值直接返回空（前端按空列表处理），避免异常透出
        try:
            _type = TaskType(type.strip())
        except ValueError:
            return {"code": 0, "data": {"steps": []}}
        db = SessionLocal()
        try:
            rows = (
                db.query(TaskStep)
                .filter(TaskStep.task_type == _type)
                .order_by(TaskStep.sequence.asc(), TaskStep.id.asc())
                .all()
            )
            return {"code": 0, "data": {"steps": _ticket_step_items(rows)}}
        finally:
            db.close()
    except Exception as e:
        logger.error(f"get_ticket_steps 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


@qa_router.get("/project-match", summary="会话→推荐项目列表（ORS-713 弹窗/选题环智能排序）")
async def project_match(
    session_id: str = Query(..., description="会话 ID"),
) -> dict:
    """按会话上下文（扫码录入行/车型模式/对话内容）返回最相关的项目列表。

    只做推荐排序：失败一律返回空列表（code 0），前端退化现状排序，不报错
    不阻塞选项目。
    """
    try:
        mgr = await get_memory_manager()
        memory = await mgr.get_memory(session_id)
        from ai.core.project_rank import rank_for_session
        matched = await rank_for_session(memory, memory.turns)
        return {"code": 0, "data": {"matched": matched}}
    except Exception as e:
        logger.warning(f"project_match 异常(退化现状排序): session_id={session_id[:24]}, error={e}")
        return {"code": 0, "data": {"matched": []}}


@qa_router.get("/ticket/draft", summary="获取待确认草稿（前端轮询兜底）")
async def get_draft(
    session_id: str = Query(..., description="会话 ID"),
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    try:
        return await pipeline.get_draft(session_id)
    except Exception as e:
        logger.error(f"get_draft 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


@qa_router.delete("/ticket/draft", summary="取消确认：清除待确认草稿（用户关闭/放弃提单时调用）")
async def clear_draft(
    session_id: str = Query(..., description="会话 ID"),
    pipeline: AiDiagnosisPlatform = Depends(get_pipeline),
) -> dict:
    try:
        return await pipeline.clear_draft(session_id)
    except Exception as e:
        logger.error(f"clear_draft 异常: {e}", exc_info=True)
        return {"code": 1, "message": str(e)}


def _build_image_only_query(image_desc: str, vision_facts: dict) -> str:
    """用户只发图片、没配文字时，组装送入主诊断链路的查询。

    VLM 只负责把画面转述成结构化文本（【画面类型】【字段】等），真正的分析交给
    主诊断模型；这里把画面字段拼成检索关键词，并明确提示主模型「根据图片内容分析」。
    VLM 未产出有效画面描述时返回空串（保持原来的纯回执降级行为）。
    """
    desc = (image_desc or "").strip()
    if not desc:
        return ""
    facts = vision_facts if isinstance(vision_facts, dict) else {}
    try:
        key_points = build_image_search_query(facts)
    except Exception:
        key_points = ""
    if not key_points:
        key_points = " ".join(desc.split())[:200]
    base = "我刚上传了图片，没有配文字，请根据图片内容帮我分析可能的问题并给出下一步建议"
    return f"{base}。图片要点：{key_points}" if key_points else base


def _merge_vision_facts(facts_list: List[dict]) -> dict:
    """多张图片分别分析后的结构化字段合并（画面类型去重、同名字段值合并）。"""
    screen_types: List[str] = []
    fields: Dict[str, str] = {}
    raw_fields: Dict[str, str] = {}
    for facts in facts_list or ():
        if not isinstance(facts, dict):
            continue
        st = str(facts.get("screen_type") or "").strip()
        if st and st not in screen_types:
            screen_types.append(st)
        for key, value in (facts.get("fields") or {}).items():
            val = str(value or "").strip()
            if not val:
                continue
            if key in fields:
                if val not in fields[key]:
                    fields[key] = f"{fields[key]}、{val}"[:80]
            else:
                fields[key] = val
        for key, value in (facts.get("raw_fields") or {}).items():
            raw_fields.setdefault(key, value)
    return {
        "screen_type": "、".join(screen_types),
        "fields": fields,
        "raw_fields": raw_fields,
    }


async def _upload_events(
    session_id: str,
    files: List[UploadFile],
    message: str,
    authorization: str,
    web_search: bool = False,
    skill_id: str = "",
    attachment_object_path: str = "",
):
    """上传核心流水线，逐步产出内部事件（供 SSE / JSON 两种传输复用）。

    事件流：file_saved → vision_token* → vision_done → memory_written
    附带文字时的流式诊断（event: token/status/result）由调用方在
    memory_written 之后自行驱动（SSE 逐条转发，JSON 收集）。
    """
    from ai.core.minio_client import minio_client
    from ai.agents.AiTaskPlatform.attachments.parser import _is_image_file
    from ai.core import get_llm_client
    import base64

    upload_username, _ = _current_user_from_header(authorization)
    _bucket = get_ai_config().minio_bucket
    t_upload_start = time.perf_counter()
    logger.info(
        f"[upload] 收到上传请求: session={session_id[:12]}, "
        f"file_count={len(files)}, "
        f"filenames={'、'.join(f.filename for f in files)}"
    )

    # ── 0. 确保目标 bucket 存在 ──
    try:
        minio_client.create_bucket(_bucket)
    except Exception as e:
        logger.warning(f"确保 bucket {_bucket} 存在失败: {e}（若桶实际存在可忽略）")

    # ── 1. 上传到 MinIO（异步并发，逐文件回执） ──
    # minio_client.upload_bytes / get_presigned_url 是同步阻塞调用，裸调会卡住整个事件循环，
    # 导致上传期间该进程上其它 SSE/问答请求全部阻塞（TTFB 被拉到 20s+）。
    # 用 asyncio.to_thread 把每个文件的上传+签名挪到线程池，并用 gather 并发；逐文件 yield
    # file_saved，让前端几乎立刻看到第一个文件回执（TTFB ≈ 单文件上传耗时，而非 Σ）。
    import asyncio as _asyncio
    saved: list[dict] = []
    raw_bytes: list[tuple] = []  # (filename, bytes) 暂存供 VLM

    def _upload_one(f_content: bytes, f_ct: str, fname: str) -> dict:
        # 对象名加唯一后缀：截图工具等场景同名文件（如 image.png）跨多次发送时，
        # 若直接用原文件名，同一 session 目录下 object_path 相同 → MinIO 覆盖写 →
        # 历史消息回显串成同一张图。filename 保留原始可读名供前端匹配/展示，
        # object_path 用唯一名保证每次上传落独立对象（跨发送也不冲突）。
        stem, ext = os.path.splitext(fname)
        uniq = uuid.uuid4().hex[:8]
        object_name = f"{stem}_{uniq}{ext}" if stem else f"{uniq}{ext}"
        object_path = f"{_bucket}/{session_id}/{object_name}"
        minio_client.upload_bytes(f_content, object_path, content_type=f_ct, raise_on_error=True)
        url = minio_client.get_presigned_url(object_path, expires_minutes=1440)
        return {"filename": fname, "size": len(f_content), "path": url, "object_path": object_path}

    async def _upload_one_async(f: UploadFile) -> dict:
        content = await f.read()
        raw_bytes.append((f.filename, content))
        try:
            return await _asyncio.to_thread(_upload_one, content, f.content_type, f.filename)
        except Exception as e:
            logger.error(f"附件上传到 MinIO 失败: {f.filename} -> {e}", exc_info=True)
            raise HTTPException(
                status_code=500,
                detail=(
                    f"文件「{f.filename}」上传失败：{e}。"
                    f"请检查 MinIO 是否可达、桶 {_bucket} 是否存在、凭据是否正确。"
                ),
            )

    # 并发上传；逐个完成后立即 yield file_saved（单文件回执，前端可即时展示）
    upload_tasks = [_upload_one_async(f) for f in files]
    for coro in _asyncio.as_completed(upload_tasks):
        item = await coro
        saved.append(item)
        # 单文件 file_saved：saved 字段为当前已完成的那一个，filenames 为该文件名
        # （前端 onFileSaved 按累计已保存项渲染；保留与原批量事件兼容的字段名）
        yield {"event": "file_saved", "saved": [item], "filenames": item["filename"]}
    # 兜底：若无文件（理论不会），补一个空 file_saved 保持事件序列完整
    if not saved:
        yield {"event": "file_saved", "saved": [], "filenames": ""}
    filenames = "、".join(s["filename"] for s in saved)
    logger.info(f"[upload] 文件已保存: session={session_id[:12]}, saved={len(saved)}")

    # ── 2. 图片描述：VLM 流式看图 ──
    image_desc = ""
    _vlm_full = ""   # 要点+回应（用户可见的完整回执）
    _vlm_reply = ""  # 【回应】段单独留存，供 ack 拼接
    vision_facts: dict = {}  # VLM 输出解析出的画面类型/字段（参与后续检索）
    _MIME_MAP = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".png": "image/png", ".bmp": "image/bmp",
                 ".gif": "image/gif", ".webp": "image/webp"}
    data_uris = []
    for fname, raw in raw_bytes:
        if _is_image_file(fname, fname):
            try:
                ext = Path(fname).suffix.lower()
                mime = _MIME_MAP.get(ext, "image/png")
                b64 = base64.b64encode(raw).decode()
                data_uris.append((fname, f"data:{mime};base64,{b64}"))
                logger.info(f"[upload] 图片编码: name={fname}, ext={ext}, raw_bytes={len(raw)}, b64_len={len(b64)}")
            except Exception as e:
                logger.warning(f"[upload] 图片编码失败: name={fname}, error={e}")
    logger.info(
        f"[upload] 图片检测: session={session_id[:12]}, "
        f"total_files={len(files)}, image_files={len(data_uris)}, "
        f"non_image_files={len(files) - len(data_uris)}"
    )
    if data_uris:
        # 降级兜底：视觉模型未配置（本地/开发环境常见）时，跳过 VLM 图片分析，
        # 直接按「无图片分析」走后续回执逻辑，避免 stream_vision 打到空 base_url
        # 卡在连接超时（connect=45s × 3 次重试）导致前端一直「正在分析图片」。
        # 生产环境配置了 VISION_BASE_URL / VISION_API_KEY 后，此分支不生效，照常看图。
        _vision_cfg = get_ai_config()
        _vision_ready = bool(_vision_cfg.vision_base_url and _vision_cfg.vision_api_key)
        if not _vision_ready:
            logger.warning(
                f"[upload] 视觉模型未配置（VISION_BASE_URL/VISION_API_KEY 缺失），"
                f"跳过图片分析走降级回执: session={session_id[:12]}, "
                f"image_count={len(data_uris)}"
            )
            _names = ", ".join(n for n, _ in data_uris)
            # 降级回执：图片已正常保存，仅跳过「看内容」这一步；文案区别于非图片文件
            # 的「暂不支持解析」提示，避免误导用户以为是图片格式问题。
            _vlm_full = (
                f"已收到 {len(saved)} 个文件（{filenames}）。"
                f"图片已保存，当前环境未启用图片内容分析，"
                f"后续提单时这些图片会作为接单人处理工单的参考附件。"
            )
            yield {"event": "vision_start", "names": _names}
            yield {"event": "vision_done", "desc": ""}
        else:
            t_vlm = time.perf_counter()
            llm = await get_llm_client()
            names = ", ".join(n for n, _ in data_uris)
            uris = [u for _, u in data_uris]
            # 小图放大后再送 VLM：实测 242×527 的调度地图截图，原图只能读出「蓝线/绿线/红点」；
            # 放大到约 2K 长边后能读出路径走向、禁用节点与直连通路判断。落库/展示仍用原图。
            vision_uris = await run_in_threadpool(upscale_data_uris, uris)
            if any(v != u for v, u in zip(vision_uris, uris)):
                logger.info(f"[upload] 小图已放大后送 VLM: images={len(uris)}")
            logger.info(
                f"[upload] 开始VLM调用: session={session_id[:12]}, "
                f"image_count={len(data_uris)}, names={names}"
            )
            # 拉取最近对话上下文，让 VLM 知道图片是在什么排查场景下截的。
            # 提示词本身在 ai/core/vision_prompts.py（Vision 2.0：允许受约束判读 +
            # 按画面类型抽字段 + 图-only 给方向），开发模式对照页共用同一份。
            vlm_context = ""
            try:
                mgr = await get_memory_manager()
                mem = await mgr.get_memory(session_id)
                recent = [t for t in mem.turns[-6:] if t.get("role") in ("user", "assistant")]
                if recent:
                    lines = []
                    for t in recent:
                        role = "用户" if t["role"] == "user" else "AI"
                        c = t.get("content", "")[:200]
                        lines.append(f"{role}：{c}")
                    vlm_context = "\n".join(lines)
            except Exception:
                pass
            yield {"event": "vision_start", "names": names}

            async def _describe_one(image_name: str, image_uri: str) -> str:
                prompt = build_chat_upload_vision_user_prompt(
                    image_name=image_name, dialog_context=vlm_context)
                return await llm.complete_vision(
                    prompt=prompt,
                    images=[image_uri],
                    system_prompt=CHAT_UPLOAD_VISION_SYSTEM,
                    max_tokens=1024,
                    temperature=0.3,
                )

            try:
                # 多图逐张独立调用 VLM（并发）：每张图都要真正被分析，不把两张图塞进
                # 一次请求只得到一份合并结果（实测第二张容易被忽略/描述不全）。
                results = await asyncio.gather(
                    *[_describe_one(fname, uri) for (fname, _), uri in zip(data_uris, vision_uris)],
                    return_exceptions=True,
                )
                parsed: list = []
                errors: list = []
                for (fname, _), res in zip(data_uris, results):
                    if isinstance(res, Exception):
                        errors.append((fname, res))
                        logger.warning(f"[upload] 图片分析失败: name={fname}, error={res}")
                        continue
                    raw_text = str(res or "").strip()
                    if not raw_text:
                        continue
                    body, reply = raw_text, ""
                    if "【回应】" in raw_text:
                        body, _, reply = raw_text.partition("【回应】")
                        body = body.strip()
                        reply = reply.strip()
                    if body or reply:
                        parsed.append((fname, body, reply))

                if not parsed:
                    err = errors[0][1] if errors else RuntimeError("VLM 未返回有效内容")
                    raise err

                if len(parsed) == 1:
                    _fname, body, reply = parsed[0]
                    image_desc = body
                    _vlm_reply = reply
                    _vlm_full = body + (f"\n\n{reply}" if reply else "")
                    vision_facts = parse_vision_output(body)
                else:
                    image_desc = "\n\n".join(
                        f"【图片 {idx}：{fname}】\n{body}"
                        for idx, (fname, body, _reply) in enumerate(parsed, 1)
                    )
                    _vlm_reply = "\n".join(reply for _f, _b, reply in parsed if reply)
                    _vlm_full = "\n\n".join(
                        f"【图片 {idx}：{fname}】\n{body}" + (f"\n\n{reply}" if reply else "")
                        for idx, (fname, body, reply) in enumerate(parsed, 1)
                    )
                    vision_facts = _merge_vision_facts(
                        [parse_vision_output(body) for _f, body, _r in parsed]
                    )
                _img_q = build_image_search_query(vision_facts)
                vlm_ms = round((time.perf_counter() - t_vlm) * 1000)
                logger.info(
                    f"[upload] VLM调用完成: session={session_id[:12]}, "
                    f"elapsed={vlm_ms}ms, analyzed={len(parsed)}/{len(data_uris)}, "
                    f"failed={len(errors)}, desc_len={len(image_desc)}, "
                    f"reply_len={len(_vlm_reply)}, "
                    f"desc_empty={not image_desc}, desc前80字={image_desc[:80]}, "
                    f"screen_type={vision_facts.get('screen_type', '')!r}, "
                    f"fields={list((vision_facts.get('fields') or {}).keys())}, "
                    f"image_query={_img_q[:80]!r}"
                )
            except Exception as e:
                logger.error(f"[upload] VLM失败: {e}", exc_info=True)
                image_desc = ""
                _vlm_full = ""
                _vlm_reply = ""
                vision_facts = {}
                yield {"event": "vision_error", "error": str(e)}
            yield {"event": "vision_done", "desc": _vlm_full}
    else:
        logger.info(f"[upload] 无图片文件，跳过VLM: session={session_id[:12]}")
        yield {"event": "vision_done", "desc": ""}

    # ── 3. 写入会话记忆 + agent_state（失败不阻塞上传响应） ──
    ack_message = ""
    try:
        mgr = await get_memory_manager()
        t_mem = time.perf_counter()
        memory_before = await mgr.get_memory(session_id)
        turn_count_before = len(memory_before.turns)
        logger.info(
            f"[upload] 注入记忆前: session={session_id[:12]}, "
            f"turns={turn_count_before}, has_desc={bool(image_desc)}, "
            f"desc_len={len(image_desc)}"
        )
        # 上传轮的完整原文随附件条目持久化（metadata 不受 10 轮滑动窗口截断）：
        # memory 里的上传轮被滑出窗口后，_attach_chat_snapshot 用它重建合成轮
        # 插回 db 历史——否则附件 md 里丢失「我上传了…」轮，图片内联无锚点
        # （0825 事故：图全落末尾节）。created_at 口径对齐 MySQL（naive UTC）。
        _uploaded_at = datetime.utcnow().isoformat(timespec="seconds")
        if image_desc:
            upload_message = f"我上传了 {len(saved)} 个文件：{filenames}。图片主要内容为：{image_desc}"
        else:
            upload_message = f"[上传了附件] {filenames}"
        await mgr.add_turn(session_id, "user", upload_message)
        # 确认回执（assistant turn）：要点+【回应】完整版给用户（图片分析后自然
        # 反问意图）；upload_message 里仍只存纯要点——主模型消费的对话保持纯转述
        if _vlm_full:
            ack_message = _vlm_full
        else:
            exts = {Path(f["filename"]).suffix.lower() for f in saved}
            ext_str = "、".join(exts)
            ack_message = (
                f"已收到 {len(saved)} 个文件（{filenames}），"
                f"文件格式 {ext_str}。\n"
                f"我们暂不支持解析除图片以外的文件类型，"
                f"但如果您后续提单，这些文件将作为接单人处理工单的参考依据。"
            )
        await mgr.add_turn(session_id, "assistant", ack_message)
        # agent_state.attachments + collected_info.image_description（对齐旧 /upload 的完整落库）
        memory = await mgr.get_memory(session_id)
        state = memory.metadata.get("agent_state", {}) or {}
        existing = state.get("attachments", [])
        # 去重：按 object_path + filename 去重，避免同一文件重复上传/多次提单累积冗余
        _seen = {(a.get("object_path"), a.get("filename")) for a in existing if isinstance(a, dict)}
        _new = [s for s in saved if (s.get("object_path"), s.get("filename")) not in _seen]
        # VLM 摘要随附件条目落库（截 160 字）：_build_ticket 做附件取舍时，
        # 对话记录里的图片内容已被 sanitize_images 屏蔽，摘要是 LLM 判断
        # 「附件与本单问题是否相关」的唯一内容信号。多图批次共享同一段摘要。
        if image_desc:
            _new = [{**s, "desc": image_desc[:160]} for s in _new]
        _new = [{**s, "uploaded_by": upload_username, "uploaded_at": _uploaded_at,
                 "upload_message": upload_message}
                for s in _new]
        state["attachments"] = existing + _new
        if image_desc:
            ci = state.get("collected_info", {}) or {}
            prev = ci.get("image_description", "")
            ci["image_description"] = (prev + "\n" + image_desc).strip() if prev else image_desc
            state["collected_info"] = ci
        memory.metadata["agent_state"] = state
        # VLM 抽取的字段随记忆落 metadata（独立于 10 轮滑动窗口）：诊断侧检索时
        # 用【字段】里的错误码/区域名/车型等直接多查一路，参与知识库召回。
        _img_facts_q = build_image_search_query(vision_facts) if image_desc else ""
        if _img_facts_q:
            _vf_list = list(memory.metadata.get("vision_facts") or [])
            _vf_list.append({
                "screen_type": vision_facts.get("screen_type", ""),
                "fields": vision_facts.get("fields") or {},
                "error_codes": extract_image_error_codes(vision_facts),
                "search_query": _img_facts_q,
                "uploaded_at": time.time(),
                "upload_message": upload_message,
            })
            memory.metadata["vision_facts"] = _vf_list[-5:]
        await mgr.save_memory(memory)
        memory_after = await mgr.get_memory(session_id)
        logger.info(
            f"[upload] 注入记忆后: session={session_id[:12]}, "
            f"turns_before={turn_count_before}, turns_after={len(memory_after.turns)}, "
            f"attachments_after={len(state['attachments'])}, "
            f"mem_elapsed={(time.perf_counter() - t_mem) * 1000:.0f}ms"
        )
    except Exception as e:
        logger.error(f"[upload] 写记忆/agent_state 失败（不阻塞上传响应）: {e}", exc_info=True)
        ack_message = image_desc if image_desc else f"已收到 {len(saved)} 个文件（{filenames}）。"

    _diagnosis_query = _build_image_only_query(image_desc, vision_facts)
    yield {
        "event": "memory_written",
        "ack_message": ack_message,
        "diagnosis_query": _diagnosis_query,
    }

    total_ms = round((time.perf_counter() - t_upload_start) * 1000)
    logger.info(
        f"[upload] 上传完成: session={session_id[:12]}, "
        f"total_files={len(saved)}, filenames={filenames}, "
        f"has_image_desc={bool(image_desc)}, total_ms={total_ms}"
    )


@qa_router.post("/forward_image", summary="保存聊天记录转发图（返回同域 URL）")
async def save_forward_image(
    file: UploadFile = File(..., description="PNG 图片"),
    authorization: str = Header(default="", alias="Authorization"),
):
    """转发图存本地 + 返回可直链的同域 URL。

    微信对 data:/blob: URL 的图片无法长按保存/转发（只能查看），必须真实
    http URL——前端生成转发图后先上传到这里换 URL 再展示。静态服务挂载见
    run.py 的 {media_url_prefix}/forward。
    """
    username, _ = _current_user_from_header(authorization)
    if not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")

    cfg = get_ai_config()
    fwd_dir = Path(cfg.upload_dir) / "forward"
    fwd_dir.mkdir(parents=True, exist_ok=True)
    # 不信任客户端文件名（路径穿越/特殊字符），固定命名；扩展名按上传名兜底取 png
    ext = ".png"
    if file.filename and "." in file.filename:
        tail = file.filename.rsplit(".", 1)[-1].lower()
        if tail.isalnum() and len(tail) <= 5:
            ext = f".{tail}"
    name = f"forward_{int(time.time() * 1000)}{ext}"
    (fwd_dir / name).write_bytes(await file.read())
    url = f"{cfg.media_url_prefix}/forward/{name}"
    logger.info(f"[forward-image] 已保存: user={username}, file={name}, bytes={(fwd_dir / name).stat().st_size}")
    return {"url": url, "filename": name}


@qa_router.post("/upload", summary="上传附件")
async def upload_files(
    session_id: str = Form(..., description="会话 ID"),
    files: List[UploadFile] = File(..., description="附件文件"),
    message: str = Form("", description="附带文字（可选，有则直接走诊断）"),
    language: str = Form("", max_length=16, description="用户语言偏好（BCP-47 主码，如 en/zh；空=中文，ORS-1250）"),
    web_search: str = Form("0", description="联网搜索开关：1/true=开（1204）"),
    skill_id: str = Form("", max_length=128, description="前端 Skill 选择器显式指定的能力 ID（ORS-1323）"),
    attachment_object_path: str = Form("", max_length=512, description="Skill 使用的源附件 object_path"),
    reference_ticket_id: Annotated[str, Form(max_length=16, description="引用的历史工单号（0=清除引用）")] = "",
    reference_ticket_ids: Annotated[str, Form(max_length=64, description="引用的历史工单号列表（逗号分隔，0=清除引用）")] = "",
    authorization: str = Header(default="", alias="Authorization"),
    accept: str = Header(default="", alias="Accept"),
):
    """上传附件：带 Accept: text/event-stream 时走 SSE 流式（逐 token 推送
    VLM 描述 + 诊断），否则回退一次性 JSON（对齐旧 /upload 响应结构）。
    合并自原 /upload 与 /upload/stream。
    """
    wants_stream = "text/event-stream" in accept
    web_search_on = (web_search or "").strip().lower() in ("1", "true", "yes", "on")

    # ── 鉴权前置：在开启 SSE 流之前先校验 token ──
    # 若在此处校验失败，可直接返回真正的 401；若放到流开始之后再抛 HTTPException，
    # 会触发 "Caught handled exception, but response already started"（200 头已发出，
    # 无法再改成 401）。故此处提前校验。
    stream_username, _ = _current_user_from_header(authorization)
    if not stream_username:
        if wants_stream:
            raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
        # 非流式路径：非流式分支后面还有一次 401 校验，这里不处理以免改变行为
        pass

    # 附带文字时诊断用流式推理（与 /ask/stream 一致）；SSE 逐条转发、JSON 收集。
    # 注意：必须定义为 async generator（内部 await + yield 转发 run_stream 事件），
    # 调用方 async for 直接消费；若定义为 async def 返回 run_stream 生成器，
    # async for 拿到的会是 coroutine（报 _aiter_ 错误）；定义为同步 def 则 await 不合法。
    async def _run_diagnosis(query: str):
        # 鉴权已在进入 SSE 流之前（upload_files 开头）校验过；此处为兜底。
        # 注意：流开始后不能再抛 HTTPException（会触发 "response already started"），
        # 故此处改为抛普通异常，由 sse() 的 except Exception 转为 SSE error 事件。
        username, _ = _current_user_from_header(authorization)
        if not username:
            raise PermissionError("登录已过期，请重新登录")
        pipeline = await get_pipeline()
        request = DiagnosisRequest(
            session_id=session_id,
            query=query.strip(),
            created_by=username,
            language=(language or "").strip(),
            web_search=web_search,
            skill_id=(skill_id or "").strip(),
            attachment_object_path=(attachment_object_path or "").strip(),
            reference_ticket_id=_parse_reference_ticket_id(reference_ticket_id),
            reference_ticket_ids=_parse_reference_ticket_ids(reference_ticket_ids),
        )
        async for event in pipeline.run_stream(request):
            yield event

    async def sse():
        try:
            ack = None
            diagnosis_query = ""
            async for ev in _heartbeat_agen(_upload_events(
                session_id, files, message, authorization,
                web_search=web_search_on,
                skill_id=skill_id,
                attachment_object_path=attachment_object_path,
            )):
                if ev is None:
                    yield _HEARTBEAT_SSE
                    continue
                if ev["event"] == "file_saved":
                    yield f"event: file_saved\ndata: {json.dumps({'saved': ev['saved'], 'filenames': ev['filenames']}, ensure_ascii=False)}\n\n"
                elif ev["event"] == "vision_start":
                    yield f"event: vision_start\ndata: {json.dumps({'names': ev['names']}, ensure_ascii=False)}\n\n"
                elif ev["event"] == "vision_token":
                    yield f"data: {json.dumps({'token': ev['token']}, ensure_ascii=False)}\n\n"
                elif ev["event"] == "vision_error":
                    yield f"event: vision_error\ndata: {json.dumps({'error': ev['error']}, ensure_ascii=False)}\n\n"
                elif ev["event"] == "vision_done":
                    yield f"event: vision_done\ndata: {json.dumps({'desc': ev['desc']}, ensure_ascii=False)}\n\n"
                elif ev["event"] == "memory_written":
                    ack = ev["ack_message"]
                    diagnosis_query = ev.get("diagnosis_query") or ""
            # ── 有附带文字 → 流式诊断；纯图片（VLM 识别成功）→ 用画面要点驱动主诊断；
            #    既无文字也无有效画面内容 → 沿用回执 ──
            final_query = message.strip() or diagnosis_query
            if final_query:
                # 先推一个 status 保活，避免 _run_diagnosis 启动前的间隙（get_memory+检索）
                # 导致 SSE 长时间无数据 → nginx proxy_read_timeout 断连 → 前端 NetworkError
                yield f"event: status\ndata: {json.dumps({'stage': 'diagnosing', 'round': 1}, ensure_ascii=False)}\n\n"
                result_payload = None
                try:
                    async for event in _heartbeat_agen(_run_diagnosis(final_query)):
                        if event is None:
                            yield _HEARTBEAT_SSE
                            continue
                        ev_type = event.get("event")
                        if ev_type == "token":
                            yield f"data: {json.dumps({'token': event.get('data', '')}, ensure_ascii=False)}\n\n"
                        elif ev_type == "result":
                            result_payload = event.get("data", {})
                        elif ev_type == "status":
                            yield f"event: status\ndata: {json.dumps(event.get('data', {}), ensure_ascii=False)}\n\n"
                    if result_payload is None:
                        result_payload = {}
                    if result_payload.get("ticket"):
                        logger.info(f"[upload-stream] 触发提单: session={session_id[:12]}")
                    yield f"event: result\ndata: {json.dumps(result_payload, ensure_ascii=False)}\n\n"
                except HTTPException:
                    raise
                except Exception as e:
                    logger.error(f"[upload-stream] 诊断失败: {e}", exc_info=True)
                    yield f"event: error\ndata: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"
            else:
                # memory_written 已把 ack_message 写成 assistant turn；SSE 回执透传给前端
                if ack:
                    yield f"event: result\ndata: {json.dumps({'message': ack}, ensure_ascii=False)}\n\n"
            yield f"event: done\ndata: {json.dumps({'total_ms': 0}, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            logger.info(f"[upload-stream] 客户端断连: session={session_id[:12]}")
            raise
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"[upload-stream] 未知异常: {e}", exc_info=True)
            yield f"event: error\ndata: {json.dumps({'error': str(e)}, ensure_ascii=False)}\n\n"

    if wants_stream:
        return StreamingResponse(sse(), media_type="text/event-stream")

    # ── 非流式回退：跑完同一生成器，收集成旧 JSON 响应 ──
    saved: list = []
    ack_message = ""
    diagnosis_query = ""
    ai_response = None
    try:
        async for ev in _upload_events(
            session_id, files, message, authorization,
            web_search=web_search_on,
            skill_id=skill_id,
            attachment_object_path=attachment_object_path,
        ):
            if ev["event"] == "file_saved":
                saved.extend(ev["saved"])  # 逐文件回执，需累积（不能覆盖）
            elif ev["event"] == "memory_written":
                ack_message = ev["ack_message"]
                diagnosis_query = ev.get("diagnosis_query") or ""
    except HTTPException as e:
        raise
    except Exception as e:
        logger.error(f"[upload] 非流式上传异常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"上传失败：{e}")

    final_query = message.strip() or diagnosis_query
    if final_query:
        username, _ = _current_user_from_header(authorization)
        if not username:
            raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
        try:
            result_payload = {}
            async for event in _run_diagnosis(final_query):
                if event.get("event") == "result":
                    result_payload = event.get("data", {})
            ai_response = {
                "message": result_payload.get("message", ""),
                "action": result_payload.get("action", ""),
                "thinking": result_payload.get("thinking", ""),
                "ticket": result_payload.get("ticket"),
                "artifacts": result_payload.get("artifacts") or [],
            }
        except Exception as e:
            logger.error(f"上传附带文字诊断失败: {e}", exc_info=True)
            ai_response = {"error": str(e)}

    return {
        "code": 0,
        "data": {
            "saved": len(saved), "files": saved,
            "ack_message": ack_message,
            "ai_response": ai_response,
        },
    }


class MediaDescribeRequest(BaseModel):
    """图片描述请求（ORS-1035：评论区图片打标，后端上传链路调用）"""
    images: List[str] = Field(..., description="图片 data URI（data:image/png;base64,...），≤3 张")
    context: str = Field("", description="补充上下文（如评论文字），可选")


@qa_router.post("/media/describe", summary="图片 VLM 描述（评论打标）")
async def media_describe(body: MediaDescribeRequest) -> dict:
    """对图片输出客观描述（报错文本/界面状态/现场要点），供讨论摘要、归档
    初稿等文本消费方使用。图片本体不落库，只回文字。

    与 chat 上传链路的区别：那边带对话上下文+【回应】段（用户可见回执），
    这里纯客观描述（内部打标），无对话背景。失败返回 code=1，调用方静默。
    """
    uris = [u for u in (body.images or []) if isinstance(u, str) and u.strip()][:3]
    if not uris:
        return {"code": 1, "message": "images 不能为空"}
    # 小图放大再送 VLM（与聊天上传链路同一预处理）
    uris = await run_in_threadpool(upscale_data_uris, uris)
    prompt = (
        "客观描述这张（组）客服工单评论里的图片：截图类原样摘录其中的报错"
        "文本、弹窗、界面状态；现场照片类描述设备/环境/可见现象。不要猜测"
        "原因、不要给建议、不要寒暄，120 字以内。"
    )
    if body.context.strip():
        prompt += f"\n评论者附带的文字（供理解，不要复述）：{body.context.strip()[:200]}"
    try:
        llm = await get_llm_client()
        desc = await llm.complete_vision(
            prompt=prompt, images=uris, max_tokens=400, temperature=0.2)
        desc = (desc or "").strip()
        if not desc:
            return {"code": 1, "message": "VLM 返回为空"}
        return {"code": 0, "data": {"desc": desc[:400]}}
    except Exception as e:
        logger.warning(f"[media.describe] 图片描述失败: {e}")
        return {"code": 1, "message": str(e)[:120]}




@qa_router.get("/health", summary="健康检查")
async def qa_health() -> dict:
    from ai.config import validate_ai_config
    try:
        results = await validate_ai_config()
        all_ok = all(r["status"] == "ok" for r in results.values())
        return {"code": 0 if all_ok else 1, "data": {"status": "healthy" if all_ok else "degraded", "services": results}}
    except Exception as e:
        return {"code": 1, "data": {"status": "unhealthy", "error": str(e)}}


# ============================================================
# 纯 LLM 对话 (prefix /api/ai/chat)
# ============================================================
chat_router = APIRouter(prefix="/api/ai/chat", tags=["AI对话"])


class ChatRequest(BaseModel):
    session_id: str = Field(default="default")
    query: str = Field(..., min_length=1, max_length=200000)
    max_tokens: int = Field(default=2000)
    temperature: float = Field(default=0.7, ge=0, le=2)
    system_prompt: str = Field(default="", max_length=20000, description="可选系统提示词")
    thinking: bool | None = Field(
        default=None,
        description="是否开启思考模式；None 用默认（reasoning_effort 配置决定），False 显式关闭",
    )
    tools: list | None = Field(
        default=None, description="OpenAI tools 协议工具定义；非空时走工具调用模式"
    )
    messages: list | None = Field(
        default=None,
        description="完整消息列表（agentic 多轮工具循环）；非空时优先于 query/system_prompt，"
                    "历史由调用方自行管理",
    )
    save_memory: bool = Field(
        default=True, description="是否保存本轮问答到会话记忆；agentic 工具中间轮传 False"
    )


async def _save_memory(session_id: str, query: str, answer: str):
    try:
        mgr = await get_memory_manager()
        await mgr.add_turn(session_id, "user", query)
        await mgr.add_turn(session_id, "assistant", answer)
    except Exception:
        pass


async def _build_prompt(session_id: str, query: str) -> str:
    try:
        mgr = await get_memory_manager()
        history = await mgr.get_context(session_id)
        if not history:
            return query
        lines = ["以下是历史对话："]
        for h in history:
            role = "用户" if h["role"] == "user" else "助手"
            lines.append(f"{role}：{h['content']}")
        lines.append(f"用户：{query}")
        return "\n".join(lines)
    except Exception:
        return query


@chat_router.post("", summary="LLM 对话（非流式）")
async def chat(request: ChatRequest) -> dict:
    llm = await get_llm_client()
    try:
        t0 = time.perf_counter()
        tool_calls: list = []
        reasoning = ""
        if request.messages:
            # agentic 多轮工具循环：完整消息列表直连，调用方自管历史注入
            resp = await llm.complete_with_tools(
                tools=request.tools or [],
                messages=[dict(m) for m in request.messages],
                max_tokens=request.max_tokens,
                temperature=request.temperature,
            )
            answer = resp.get("content") or ""
            tool_calls = resp.get("tool_calls") or []
            reasoning = resp.get("reasoning") or ""
        elif request.tools:
            # 单轮工具调用：历史按文本拼入 prompt
            prompt = await _build_prompt(request.session_id, request.query)
            resp = await llm.complete_with_tools(
                tools=request.tools,
                prompt=prompt,
                system_prompt=request.system_prompt or None,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
            )
            answer = resp.get("content") or ""
            tool_calls = resp.get("tool_calls") or []
            reasoning = resp.get("reasoning") or ""
        else:
            prompt = await _build_prompt(request.session_id, request.query)
            answer = await llm.complete(
                prompt=prompt,
                system_prompt=request.system_prompt or None,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                thinking=request.thinking,
            )
        total_ms = round((time.perf_counter() - t0) * 1000)
        # 空回答不落库（agentic 中间轮只调工具无正文时避免历史污染）
        if request.save_memory and answer.strip():
            await _save_memory(request.session_id, request.query, answer)
        return {"code": 0, "data": {"answer": answer, "tool_calls": tool_calls,
                                "reasoning": reasoning, "total_ms": total_ms}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


@chat_router.post("/stream", summary="LLM 对话（流式 SSE）")
async def chat_stream(request: ChatRequest):
    async def sse():
        llm = await get_llm_client()
        t0 = time.perf_counter()
        first = False
        chunks: list[str] = []
        try:
            prompt = await _build_prompt(request.session_id, request.query)
            logger.debug(f"[chat-stream] prompt={len(prompt)}chars  overhead={(time.perf_counter()-t0)*1000:.0f}ms")
            t_llm = time.perf_counter()
            async for token in _heartbeat_agen(llm.stream(
                prompt=prompt,
                system_prompt=request.system_prompt or None,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
                thinking=request.thinking,
            )):
                if token is None:
                    yield _HEARTBEAT_SSE
                    continue
                if not first:
                    first = True
                    logger.debug(f"[chat-stream] llm_first_token={(time.perf_counter()-t_llm)*1000:.0f}ms")
                    yield f"event: first_token\ndata: {json.dumps({'ms': round((time.perf_counter() - t0) * 1000)})}\n\n"
                chunks.append(token)
                yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
            answer = "".join(chunks)
            await _save_memory(request.session_id, request.query, answer)
            total_ms = round((time.perf_counter() - t0) * 1000)
            yield f"event: done\ndata: {json.dumps({'total_ms': total_ms})}\n\n"
        except Exception as e:
            # 先 yield 缺省 token（前端可见），方便定位是后端异常（而非前端空白）
            yield f"data: {json.dumps({'token': f'[AI 服务异常: {str(e)[:80]}]'}, ensure_ascii=False)}\n\n"
            yield f"event: error\ndata: {json.dumps({'error': str(e)})}\n\n"
    return StreamingResponse(sse(), media_type="text/event-stream")


# ============================================================
# 会话记忆 (prefix /api/ai/memory)
# ============================================================
memory_router = APIRouter(prefix="/api/ai/memory", tags=["会话记忆"])


class MemoryTurnRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128, description="会话 ID")
    role: str = Field(..., description="角色：user / assistant")
    content: str = Field(..., max_length=200000, description="消息内容")


@memory_router.post("/turn", summary="追加一条会话记忆")
async def add_memory_turn(request: MemoryTurnRequest) -> dict:
    """供 agentic 等自管记忆的调用方显式追加轮次。"""
    try:
        if request.role not in ("user", "assistant"):
            return {"code": 1, "data": {"error": "role 必须为 user 或 assistant"}}
        mgr = await get_memory_manager()
        await mgr.add_turn(request.session_id, request.role, request.content)
        return {"code": 0, "data": {"status": "ok"}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


@memory_router.get("/history", summary="查看对话历史")
async def get_history(session_id: str = Query(..., description="会话 ID")) -> dict:
    try:
        mgr = await get_memory_manager()
        memory = await mgr.get_memory(session_id)
        return {"code": 0, "data": {"session_id": session_id, "turns": memory.turns, "count": len(memory.turns)}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


@memory_router.get("/tickets", summary="待派单列表")
async def list_pending() -> dict:
    try:
        mgr = await get_memory_manager()
        sessions = await mgr.list_pending_tickets()
        return {"code": 0, "data": {"pending": sessions, "count": len(sessions)}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


async def _redispatch_tip_for_log(log, user_map) -> Optional[str]:
    """按需求方案 §3.6 四分支规则生成派单结果提醒的一句话摘要（无提醒返回 None）。

    ⚠️ 内部辅助函数，非路由（路由装饰器在 list_all_tickets 上）。
    数据源：task_dispatch_log 最新一条（与 backend TicketService._redispatch_tip 口径一致）。

    【日志标签】[redispatch_tip] 每次调用记入口/出口 + 命中分支，便于在 ai.log 定位派单结果提醒链路。
    """
    _ltag = "[redispatch_tip]"
    if log is None:
        logger.debug(f"{_ltag} log=None，返回 None")
        return None
    task_id = getattr(log, "task_id", None)
    assigned_name = user_map.get(log.assigned_id, log.assigned_id)
    preferred_id = log.preferred_id
    preferred_name = user_map.get(preferred_id, preferred_id) if preferred_id else None
    logger.info(
        f"{_ltag} task={task_id} 入口: preferred={preferred_name or preferred_id} "
        f"assigned={assigned_name} pinyin={log.pinyin_match} collision={log.name_collision}"
    )
    from app.services.redispatch_tip_service import build_redispatch_tip
    tip = build_redispatch_tip(log, user_map)
    logger.info(f"{_ltag} task={task_id} 出口 tip={'有' if tip else 'None'}")
    return tip


@memory_router.get("/tickets/all", summary="历史工单列表")
async def list_all_tickets(
    skip: int = Query(0, ge=0, description="跳过条数"),
    limit: int = Query(20, ge=1, le=200, description="返回条数"),
    status: str = Query("", description="按状态筛选: pending / in_progress / resolved / closed"),
    type_: str = Query("", alias="type", description="按类型筛选"),
    keyword: str = Query("", description="模糊搜索标题/描述"),
    username: str = Query("", description="按创建者用户名过滤"),
    exclude_status: str = Query("", description="排除的状态，逗号分隔（如 closed）"),
    viewer: str = Query("", description="当前登录用户 username（关注态回填 +「我关注的」筛选）"),
    followed: bool = Query(False, description="只看 viewer 关注的工单（当前登录用户的收藏）"),
) -> dict:
    """查询 tasks 表，分页返回所有历史工单（含 AI 生成与系统手动创建）
    
    当 username 参数不为空时，只返回该用户创建的工单（created_by 字段匹配）。
    支持 source='ai'（AI 生成）和 source='manual'（系统任务手动创建）两类工单。
    viewer 为当前登录用户，与 username（看谁的工单）语义解耦：关注是「谁的收藏夹」，
    只由 viewer 决定，用于 followed 过滤与每条工单的 is_followed 回填。
    """
    try:
        from ai.core.task_adapter import task_to_dict
        from app.models.task import Task, TaskFollower, TaskStatus, TaskType
        from app.models.task_proxy_relation import TaskProxyRelation
        from app.core.db import SessionLocal
        from app.core.user_identity import identity_keys
        from app.services.user_service import UserService
        from sqlalchemy import desc, func, or_

        # username → 展示名（与任务服务 /api/tasks 一致的解析口径）
        user_map = UserService.get_user_map()

        # 当前用户可比身份键（username / users.id 双认）：归属过滤 + 代提视角判定共用
        _me_keys = identity_keys(username) if username else []

        db = SessionLocal()
        try:
            # 归属过滤（非 admin 只看与自己相关的）：我创建的 OR 我是被代理人的。
            # 后者由代他人提单的关系表派生（口径同 tasks 服务列表的 principalBy），
            # 否则被代理人看不到「他人代我提」的单、无法进入待确认流程。
            _principal_task_ids: List[int] = []
            if username and _me_keys:
                _principal_task_ids = [
                    row[0] for row in db.query(TaskProxyRelation.task_id).filter(
                        TaskProxyRelation.principal_id.in_(_me_keys)
                    ).all() if row[0]
                ]

            def _apply_owner_filter(query):
                if not username:
                    return query
                own = Task.created_by.in_(_me_keys) if _me_keys else Task.created_by == username
                if not _principal_task_ids:
                    return query.filter(own)
                return query.filter(or_(own, Task.id.in_(_principal_task_ids)))

            # 「我关注的」：只看 viewer 在 task_followers 中登记的工单。
            # viewer（谁的收藏夹）与 username（看谁的工单）解耦；与归属过滤 AND 叠加，
            # 不因关注而突破「非 admin 只看与自己相关工单」的隔离口径。
            def _apply_followed_filter(query):
                if not followed:
                    return query
                if not viewer:
                    # 无用户上下文（未登录/未传 viewer）不命中任何工单，避免退化成全量下发
                    return query.filter(Task.id.is_(None))
                return query.filter(Task.id.in_(
                    db.query(TaskFollower.task_id).filter(TaskFollower.username == viewer)
                ))

            q = _apply_followed_filter(
                _apply_owner_filter(db.query(Task).filter(Task.source.in_(["ai", "manual"])))
            )
            # status/type 字符串 → 枚举；非法值（如旧值 dispatched）降级为不过滤
            if status:
                try:
                    q = q.filter(Task.status == TaskStatus(status))
                except ValueError:
                    pass
            if type_:
                try:
                    q = q.filter(Task.task_type == TaskType(type_))
                except ValueError:
                    pass
            if keyword:
                # 工单编号搜索：支持「#123」或「123」形式命中 Task.id
                kw_id = keyword.lstrip('#')
                title_desc = Task.title.contains(keyword) | Task.description.contains(keyword)
                try:
                    kw_int = int(kw_id)
                    q = q.filter(title_desc | (Task.id == kw_int))
                except ValueError:
                    q = q.filter(title_desc)
            # 排除指定状态（如「除已关闭外全部」）；非法值忽略
            if exclude_status:
                for s in [x.strip() for x in exclude_status.split(",") if x.strip()]:
                    try:
                        q = q.filter(Task.status != TaskStatus(s))
                    except ValueError:
                        pass
            # 各状态数量分布（口径：source + username + followed，不含 status/type/keyword/exclude 等筛选），
            # 复用本接口一并返回，供前端各状态 Tab 计数与 badge 使用，无需额外统计接口。
            # 含 followed：勾选「我关注的」后 Tab 角标与列表同步收敛，避免「角标 42 / 列表 3 条」。
            stat_q = _apply_followed_filter(_apply_owner_filter(
                db.query(Task.status, func.count(Task.id)).filter(Task.source.in_(["ai", "manual"]))
            ))
            by_status = {s.value: 0 for s in TaskStatus}
            for st, cnt in stat_q.group_by(Task.status).all():
                key = st.value if isinstance(st, TaskStatus) else st
                if key in by_status:
                    by_status[key] = cnt
            active_total = sum(by_status.values()) - by_status.get("closed", 0)

            total = q.count()
            rows = q.order_by(desc(Task.created_at)).offset(skip).limit(limit).all()

            # 二次派单感知增强（M3）：批量取各工单最新一条派单日志 → redispatch_tip（避免 N+1）
            from app.models.task_dispatch_log import TaskDispatchLog
            _ids = [r.id for r in rows]

            # 关注态回填（卡片星标）：一次 IN 查询，避免 N+1。
            # 仅 viewer 非空时回填——未传 viewer 的调用方（如 admin 代理）保持原响应形态。
            followed_ids: set = set()
            if viewer and _ids:
                followed_ids = {
                    row[0] for row in db.query(TaskFollower.task_id).filter(
                        TaskFollower.username == viewer,
                        TaskFollower.task_id.in_(_ids),
                    ).all()
                }

            # 代他人提单（代理关系）：批量回填，单次 IN 查询避免 N+1。
            # 视角标记按当前登录用户判定；姓名仅对参与人下发（脱敏口径与
            # tasks 服务 TicketService._attach_proxy_relations 一致）。
            rel_map: Dict[int, TaskProxyRelation] = {}
            if _ids:
                for _rel in db.query(TaskProxyRelation).filter(
                    TaskProxyRelation.task_id.in_(_ids)
                ).all():
                    rel_map.setdefault(_rel.task_id, _rel)

            tip_map: Dict[int, Optional[str]] = {}
            if _ids:
                _log_rows = db.query(TaskDispatchLog).filter(
                    TaskDispatchLog.task_id.in_(_ids)
                ).order_by(TaskDispatchLog.task_id.asc(), TaskDispatchLog.dispatch_round.desc()).all()
                _seen: set = set()
                for _lr in _log_rows:
                    if _lr.task_id in _seen:
                        continue
                    _seen.add(_lr.task_id)
                    tip_map[_lr.task_id] = await _redispatch_tip_for_log(_lr, user_map)

            # 评论区参与人堆叠：批量聚合（评论数排序 + 未读红点），一次 IN 查询无 N+1。
            # 复用 backend 的 participant_service，口径与系统任务列表完全一致。
            participants_map: Dict[int, list] = {}
            if _ids:
                from app.modules.tasks.participant_service import build_participants_map
                participants_map = await run_in_threadpool(
                    build_participants_map, db, _ids, username or None
                )

            items = []
            for r in rows:
                d = task_to_dict(r)
                created_by = r.created_by or ""
                assigned_to = r.assigned_to or ""
                # 代他人提单：本单关系 + 当前用户视角标记（前端据此渲染「代 XX」胶囊 /
                # 「待你跟进」角标，不再自行拼身份判定——重名/id 混用易判错）
                _rel = rel_map.get(r.id)
                _is_agent = bool(_rel and _me_keys and _rel.agent_id in _me_keys)
                _is_principal = bool(_rel and _me_keys and _rel.principal_id in _me_keys)
                # 接单人视角：我是本单处理人 → 允许看到「谁代谁提单」（姓名本就对其下发）
                _is_proxy_assignee = bool(
                    _rel and _me_keys and assigned_to and assigned_to in _me_keys
                )
                _is_participant = bool(
                    _rel and _me_keys and (
                        _is_agent or _is_principal or _is_proxy_assignee
                        or created_by in _me_keys
                    )
                )
                items.append({
                    "id": d["id"], "session_id": d["session_id"], "ticket_ai_id": d["ticket_ai_id"],
                    "title": d["title"], "description": d["description"], "type": d["type"],
                    "priority": d["priority"], "status": d["status"], "contact": d["contact"],
                    "project": d["project"], "source": d["source"],
                    "location": d["location"], "robot_type": d["robot_type"],
                    "fault_code": d["fault_code"], "severity": d["severity"],
                    "attachments": d["attachments"], "diagnosis": d["diagnosis"],
                    # task_to_dict 已把 created_at/updated_at 显式 isoformat 为字符串（与 deadline_at 同口径），
                    # 这里直接透传，不再二次 .isoformat()（字符串无此方法，会抛 AttributeError）
                    "created_at": d["created_at"] or None,
                    "updated_at": d["updated_at"] or None,
                    # 提单人 / 接单人（username + 展示名），供前端「提单人 → 接单人」指向性 UI 渲染
                    "created_by": created_by,
                    "created_by_name": user_map.get(created_by, created_by) if created_by else "",
                    "assigned_to": assigned_to,
                    "assigned_to_name": user_map.get(assigned_to, assigned_to) if assigned_to else "",
                    # 二次派单感知增强（M3）：派单结果提醒一句话摘要（无提醒为 null）
                    "redispatch_tip": tip_map.get(r.id) or None,
                    # 关注态（卡片星标）：viewer 是否已关注本工单；未传 viewer 时恒为 False
                    "is_followed": r.id in followed_ids,
                    # 评论区参与人头像堆叠（发起人 | 堆叠 | 处理人），
                    # 复用后端同一聚合服务，保证两个列表口径一致（含红点 has_unread）。
                    "participants": participants_map.get(r.id, []),
                    # 代他人提单（代理提单）：关系状态 + 视角标记 + 参与人姓名。
                    # 姓名对非参与人下发 None（避免通过列表探测他人代理关系）；
                    # is_proxy_assignee = 我是本单接单人，供接单人视角展示「谁代谁提单」。
                    "proxy_relation_status": _rel.relation_status if _rel else None,
                    "is_proxy_agent": _is_agent,
                    "is_principal": _is_principal,
                    "is_proxy_assignee": _is_proxy_assignee,
                    "proxy_agent_name": (
                        user_map.get(_rel.agent_id) or _rel.agent_username or _rel.agent_id
                    ) if _is_participant else None,
                    "proxy_principal_name": (
                        user_map.get(_rel.principal_id) or _rel.principal_username or _rel.principal_id
                    ) if _is_participant else None,
                })
            return {"code": 0, "data": {"total": total, "skip": skip, "limit": limit, "items": items,
                                        "by_status": by_status, "active_total": active_total}}
        finally:
            db.close()
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


@memory_router.delete("/clear-all", summary="清除所有会话")
async def clear_all() -> dict:
    try:
        mgr = await get_memory_manager()
        count = await mgr.clear_all()
        return {"code": 0, "data": {"cleared": count, "message": f"已清除 {count} 个会话"}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


@memory_router.delete("/clear", summary="清除对话历史")
async def clear_history(session_id: str = Query(..., description="会话 ID")) -> dict:
    try:
        mgr = await get_memory_manager()
        await mgr.clear(session_id)
        return {"code": 0, "data": {"session_id": session_id, "message": "已清除"}}
    except Exception as e:
        return {"code": 1, "data": {"error": str(e)}}


# ============================================================
# 任务 Agent (prefix /api/ai/task)
# ============================================================
task_agent_router = APIRouter(prefix="/api/ai/task", tags=["U老师"])

class SummarizeRequest(BaseModel):
    """后端触发摘要扫描（无参数 — U老师 自动扫描所有活跃工单）"""

class TaskDiagnoseRequest(BaseModel):
    task_id: str = Field(..., description="工单 ID")
    username: str = Field(default="", description="当前用户（后端从 token 解析，前端可不传）")

class TaskDiscussRequest(BaseModel):
    task_id: str = Field(..., description="工单 ID")
    query: str = Field(..., description="用户问题（如 @U老师 帮我分析这个日志）")
    context: dict = Field(default_factory=dict, description="讨论上下文 {recent_comments, quoted_comment, reply_to}")
    username: str = Field(default="", description="当前用户（后端从 token 解析，前端可不传）")


class TaskDiscussInjectRequest(BaseModel):
    task_id: str = Field(..., description="工单 ID")
    text: str = Field(default="", description="插入当前排查轮次的补充文字")
    lane: str = Field(default="steer", description="steer=插入本轮；followup=结束后跟进，不进入当前排查")


class TaskCancelRequest(BaseModel):
    task_id: str = Field(..., description="工单 ID")
    run_id: str = Field(default="", description="只取消指定运行；为空取消该工单所有在跑运行")
    username: str = Field(default="", description="当前用户（后端从 token 解析，前端可不传）")

@task_agent_router.post("/diagnose", summary="诊断报告（[帮我分析] 按钮）")
async def task_diagnose(body: TaskDiagnoseRequest, request: Request) -> dict:
    """全能力诊断 → 即时返回报告（不存库）"""
    import logging, time
    logger = logging.getLogger("TASK_AGENT")
    t_start = time.perf_counter()
    # 从 token 解析当前用户，注入用户画像让 AI 按身份调整回答深浅
    username, _ = _current_user(request)
    if not username:
        username = (body.username or "").strip()
    logger.info(f"[diagnose] 入口: task_id={body.task_id}, user={username}")
    try:
        from ai.agents.AiTaskPlatform import get_task_agent
        agent = await get_task_agent()
        result = await agent.diagnose(task_id=body.task_id, username=username)
        elapsed = (time.perf_counter() - t_start) * 1000
        report_len = len(result.get("report_md", ""))
        logger.info(f"[diagnose] 完成: task_id={body.task_id}, elapsed={elapsed:.0f}ms, "
                    f"report_len={report_len}, confidence={result.get('confidence', 0):.0%}")
        return {"code": 0, "data": result}
    except Exception as e:
        elapsed = (time.perf_counter() - t_start) * 1000
        # logger.exception 自动打印完整 traceback（含异常类型与堆栈），便于定位根因
        logger.exception(f"[diagnose] 失败: task_id={body.task_id}, elapsed={elapsed:.0f}ms")
        return {"code": 1, "message": str(e)}


@task_agent_router.post("/discuss", summary="@U老师 讨论")
async def task_discuss(body: TaskDiscussRequest, request: Request) -> dict:
    """@U老师 讨论回复（带讨论上下文，按需调日志子Agent）→ 写 task_comments"""
    import logging, time
    logger = logging.getLogger("TASK_AGENT")
    t_start = time.perf_counter()
    query_preview = (body.query or "")[:60]
    # 从 token 解析当前用户，注入用户画像让 AI 按身份调整回答深浅
    username, _ = _current_user(request)
    # 工单角色仅信任认证身份，不允许请求体指定他人身份。
    logger.info(f"[discuss] 入口: task_id={body.task_id}, query={query_preview}, user={username}")
    try:
        from ai.agents.AiTaskPlatform import get_task_agent
        agent = await get_task_agent()
        result = await agent.discuss(
            task_id=body.task_id,
            query=body.query,
            context=body.context,
            username=username,
            is_cancelled=request.is_disconnected,
        )
        elapsed = (time.perf_counter() - t_start) * 1000
        reply_len = len(result.get("reply", ""))
        logger.info(f"[discuss] 完成: task_id={body.task_id}, elapsed={elapsed:.0f}ms, "
                    f"reply_len={reply_len}")
        return {"code": 0, "data": result}
    except Exception as e:
        elapsed = (time.perf_counter() - t_start) * 1000
        # logger.exception 自动打印完整 traceback（含异常类型与堆栈），便于定位根因
        logger.exception(f"[discuss] 失败: task_id={body.task_id}, elapsed={elapsed:.0f}ms, "
                         f"query={query_preview}")
        return {"code": 1, "message": str(e)}


@task_agent_router.post("/discuss/stream", summary="@U老师 讨论（流式）")
async def task_discuss_stream(body: TaskDiscussRequest, request: Request):
    """@U老师 讨论 SSE：先排查（过程区仍走 WS），再流式吐最终答复正文。

    事件：
      event: token   data: {"token": "..."}
      event: rewrite data: {"reply": "完整改写正文"}
      event: result  data: {"task_id","reply",...}  （评论已落库）
      event: error   data: {"message": "..."}
      event: done    data: {"total_ms": N}
    """
    import asyncio
    import json
    import logging
    import time
    from fastapi.responses import StreamingResponse

    logger = logging.getLogger("TASK_AGENT")
    t_start = time.perf_counter()
    query_preview = (body.query or "")[:60]
    username, _ = _current_user(request)
    logger.info(
        f"[discuss.stream] 入口: task_id={body.task_id}, query={query_preview}, user={username}"
    )

    queue: asyncio.Queue = asyncio.Queue()

    async def on_token(tok: str) -> None:
        await queue.put(("token", tok))

    async def on_rewrite(full: str) -> None:
        await queue.put(("rewrite", full))

    async def _run() -> None:
        try:
            from ai.agents.AiTaskPlatform import get_task_agent
            agent = await get_task_agent()
            result = await agent.discuss(
                task_id=body.task_id,
                query=body.query,
                context=body.context,
                username=username,
                is_cancelled=request.is_disconnected,
                on_token=on_token,
                on_rewrite=on_rewrite,
            )
            await queue.put(("result", result if isinstance(result, dict) else {"reply": str(result)}))
        except asyncio.CancelledError:
            # /task/cancel 或进程收尾：让前端区分「取消」与「失败」，不弹失败提示
            await queue.put(("cancelled", "本轮排查已取消。"))
            raise
        except Exception as e:
            logger.exception(
                f"[discuss.stream] 失败: task_id={body.task_id}, query={query_preview}"
            )
            await queue.put(("error", str(e)))
        finally:
            await queue.put(("done", None))

    async def sse():
        task = asyncio.create_task(_run())
        try:
            while True:
                kind, payload = await queue.get()
                if kind == "token":
                    yield f"event: token\ndata: {json.dumps({'token': payload}, ensure_ascii=False)}\n\n"
                elif kind == "rewrite":
                    yield f"event: rewrite\ndata: {json.dumps({'reply': payload}, ensure_ascii=False)}\n\n"
                elif kind == "result":
                    data = dict(payload or {})
                    # 体量控制：reasoning_trace / _trace 不进 SSE
                    data.pop("reasoning_trace", None)
                    data.pop("_trace", None)
                    yield f"event: result\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                elif kind == "cancelled":
                    yield f"event: cancelled\ndata: {json.dumps({'message': payload}, ensure_ascii=False)}\n\n"
                    break
                elif kind == "error":
                    yield f"event: error\ndata: {json.dumps({'message': payload}, ensure_ascii=False)}\n\n"
                elif kind == "done":
                    total_ms = round((time.perf_counter() - t_start) * 1000)
                    logger.info(
                        f"[discuss.stream] 完成: task_id={body.task_id}, elapsed={total_ms}ms"
                    )
                    yield f"event: done\ndata: {json.dumps({'total_ms': total_ms})}\n\n"
                    break
        except asyncio.CancelledError:
            logger.info(f"[discuss.stream] 客户端断连 task_id={body.task_id}")
            raise
        finally:
            if not task.done():
                # 不断开后台 discuss：断连后仍写评论（与非流式一致）
                pass

    return StreamingResponse(sse(), media_type="text/event-stream")


@task_agent_router.post("/discuss/inject", summary="@U老师 插入本轮")
async def task_discuss_inject(body: TaskDiscussInjectRequest, request: Request) -> dict:
    """分析进行中把工程师补充写入当前排查邮箱，不新开一轮、不断开当前请求。"""
    import logging
    logger = logging.getLogger("TASK_AGENT")
    raw = body.text or ""
    query = raw.replace("@U老师", " ").strip()
    if not body.task_id or not query:
        return {"code": 1, "message": "task_id 与 text 不能为空"}
    try:
        from ai.agents.AiTaskPlatform.runtime.inject_mailbox import put
        lane = "followup" if (body.lane or "").strip() == "followup" else "steer"
        await put(body.task_id, query, lane=lane)
        logger.info(f"[discuss.inject] task_id={body.task_id}, text={query[:60]}")
        return {"code": 0, "data": {"ok": True}}
    except Exception as e:
        logger.exception(f"[discuss.inject] 失败: task_id={body.task_id}")
        return {"code": 1, "message": str(e)}


@task_agent_router.post("/cancel", summary="取消本工单正在进行的排查")
async def task_cancel(body: TaskCancelRequest, request: Request) -> dict:
    """取消排查 / 帮我分析。

    - 不带 run_id：取消该工单下所有在跑的运行（工单级「停止」）；
    - 带 run_id：只取消指定运行（过程区事件里带 run_id，可按需回传）。
    排队中的查询立即出队；已在执行的远端命令等它退出才释放主机名额，
    不会出现「取消后同一台机并发开两条 SSH 会话」。结果里不写 AI 评论。
    """
    import logging
    logger = logging.getLogger("TASK_AGENT")
    username, _ = _current_user(request)
    if not username:
        username = (body.username or "").strip()
    try:
        from ai.agents.AiTaskPlatform.runtime import run_registry
        runs = run_registry.cancel(ticket_id=body.task_id, run_id=body.run_id or "")
    except Exception as e:
        logger.exception(f"[cancel] 失败: task_id={body.task_id}")
        return {"code": 1, "message": str(e)}
    run_ids = [r.run_id for r in runs]
    logger.info(
        f"[cancel] task_id={body.task_id} user={username} "
        f"run_id={body.run_id or '-'} cancelled={run_ids or '无'}"
    )
    return {"code": 0, "data": {"cancelled": bool(run_ids), "run_ids": run_ids}}


@task_agent_router.get("/tickets/similar", summary="@# 相似工单（向量）")
async def task_tickets_similar(
    task_id: str,
    limit: int = 10,
) -> dict:
    """按当前工单标题/描述/故障码/车型做 Qdrant 语义检索，返回已沉淀的相似工单。

    前端仍走后端 GET /api/tasks/{id}/similar；本接口给后端代理，Qdrant 不可用时后端再 SQL 兜底。
    """
    import logging
    logger = logging.getLogger("TASK_AGENT")
    tid = str(task_id or "").strip()
    cap = max(1, min(int(limit or 10), 30))
    if not tid:
        return {"code": 1, "message": "task_id 不能为空"}
    try:
        from ai.core.task_adapter import load_task_context_dict
        from ai.core import get_retrieval_service
        cur = load_task_context_dict(tid) or {}
        query_text = " ".join(filter(None, [
            cur.get("problem_summary") or cur.get("title") or "",
            cur.get("description") or "",
            cur.get("fault_code") or "",
            cur.get("robot_type") or "",
        ])).strip()
        if not query_text:
            return {"code": 0, "data": {"task_id": tid, "similar": [], "source": "vector"}}
        retriever = await get_retrieval_service()
        similar = await retriever.search_similar_tickets(
            query_text, exclude_task_id=tid, top_k=cap,
        )
        return {"code": 0, "data": {"task_id": tid, "similar": similar, "source": "vector"}}
    except Exception:
        logger.exception(f"[tickets.similar] 失败: task_id={tid}")
        return {"code": 1, "message": "相似工单向量检索失败"}


@task_agent_router.post("/summarize", summary="讨论摘要")
async def task_summarize(body: SummarizeRequest = SummarizeRequest()) -> dict:
    """后端触发 → U老师 自动扫描所有活跃工单 → 逐条生成摘要 → 写 task_comments"""
    import logging, time as _t
    logger = logging.getLogger("TASK_AGENT")
    t_start = _t.perf_counter()
    try:
        from ai.agents.AiTaskPlatform import get_task_agent
        agent = await get_task_agent()
        result = await agent.summarize_batch()
        elapsed = (_t.perf_counter() - t_start) * 1000
        logger.info(f"[summarize] 完成: elapsed={elapsed:.0f}ms, "
                    f"total={result.get('total')}, generated={result.get('generated')}, "
                    f"skipped={result.get('skipped')}, failed={result.get('failed')}")
        return {"code": 0, "data": result}
    except Exception as e:
        elapsed = (_t.perf_counter() - t_start) * 1000
        # logger.exception 自动打印完整 traceback（含异常类型与堆栈），便于定位根因
        logger.exception(f"[summarize] 失败: elapsed={elapsed:.0f}ms")
        return {"code": 1, "message": str(e)}


class TaskMemoryUpdateRequest(BaseModel):
    content: str = Field(..., description="改写后的记忆正文")


@task_agent_router.get("/memory", summary="列出 U老师 长期记忆")
async def task_memory_list() -> dict:
    from ai.agents.AiTaskPlatform.memory.agent_memory_service import get_agent_memory_service
    svc = get_agent_memory_service()
    items = [svc.public_entry(r) for r in svc.list_entries(status="active")]
    return {"code": 0, "data": {"items": items}}


@task_agent_router.put("/memory/{mem_id}", summary="改写一条长期记忆")
async def task_memory_update(mem_id: str, body: TaskMemoryUpdateRequest) -> dict:
    from ai.agents.AiTaskPlatform.memory.agent_memory_service import get_agent_memory_service
    updated = await get_agent_memory_service().update_content(mem_id, body.content)
    if not updated:
        raise HTTPException(status_code=404, detail="没有这条记忆，或正文为空")
    return {"code": 0, "data": updated}


@task_agent_router.delete("/memory/{mem_id}", summary="删除一条长期记忆")
async def task_memory_delete(mem_id: str) -> dict:
    from ai.agents.AiTaskPlatform.memory.agent_memory_service import get_agent_memory_service
    removed = await get_agent_memory_service().delete(mem_id)
    if not removed:
        raise HTTPException(status_code=404, detail="没有这条记忆")
    return {"code": 0, "data": {"id": mem_id}}


@task_agent_router.get("/health", summary="健康检查")
async def task_agent_health() -> dict:
    return {"status": "ok", "service": "ai-task-agent"}


class LogCacheCleanupRequest(BaseModel):
    task_id: str = Field(..., description="工单 ID")  # 该工单已解决/关闭，清理其日志缓存


@task_agent_router.post("/log-cache/cleanup", summary="清理工单日志缓存（已解决/已关闭时调用）")
async def task_log_cache_cleanup(body: LogCacheCleanupRequest) -> dict:
    """工单已解决/已关闭时，删除该工单的所有日志附件缓存（磁盘目录 + 内存索引）。

    由后端在 `update_ticket_status` 状态变更为 resolved/closed 时调用。
    """
    import logging
    logger = logging.getLogger("TASK_AGENT")
    try:
        from ai.core.log_cache import cleanup_task_log_cache
        removed = cleanup_task_log_cache(body.task_id)
        logger.info(f"[log-cache/cleanup] task_id={body.task_id}, removed_dirs={removed}")
        return {"code": 0, "data": {"task_id": body.task_id, "removed_dirs": removed}}
    except Exception as e:
        logger.exception(f"[log-cache/cleanup] 失败 task_id={body.task_id}: {e}")
        return {"code": 1, "message": str(e)}


# ============================================================
# 企业微信 (prefix /api/ai/wecom)
# ============================================================
wecom_router = APIRouter(prefix="/api/ai/wecom", tags=["企业微信"])


class WecomUpdateRequest(BaseModel):
    values: dict = Field(..., description="扁平格式的字段值，如 {\"项目名称\": \"新值\"}")


@wecom_router.get("/projects", summary="拉取全部项目")
async def wecom_pull_projects() -> dict:
    """从企业微信 Smartsheet 拉取 USP 项目表全部记录（已拍扁）"""
    try:
        from ai.integrations.wecom import WecomSmartsheetClient
        client = WecomSmartsheetClient()
        records = await client.pull_all()
        return {"code": 0, "data": {"total": len(records), "records": records}}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom pull_projects 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"拉取项目失败: {str(e)}"}


@wecom_router.get("/projects/search", summary="分页查询项目")
async def wecom_search_projects(
    offset: int = Query(0, ge=0, description="偏移量"),
    limit: int = Query(100, ge=1, le=1000, description="每页条数"),
) -> dict:
    """分页查询项目表，支持排序和字段过滤"""
    try:
        from ai.integrations.wecom import WecomSmartsheetClient
        client = WecomSmartsheetClient()
        data = await client.pull(limit=limit, offset=offset)
        return {"code": 0, "data": data}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom search_projects 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"查询项目失败: {str(e)}"}


@wecom_router.post("/projects/{record_id}", summary="更新单条项目")
async def wecom_update_project(record_id: str, body: WecomUpdateRequest) -> dict:
    """更新单条项目记录，values 为扁平格式"""
    try:
        from ai.integrations.wecom import WecomSmartsheetClient
        client = WecomSmartsheetClient()
        ok = await client.push_one(record_id, body.values)
        return {"code": 0, "data": {"record_id": record_id, "updated": ok}}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom update_project 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"更新项目失败: {str(e)}"}


@wecom_router.get("/health", summary="健康检查")
async def wecom_health() -> dict:
    try:
        from ai.config import get_ai_config
        cfg = get_ai_config()
        configured = bool(cfg.wecom_corpid and cfg.wecom_corpsecret)
        return {"status": "ok", "configured": configured}
    except Exception:
        return {"status": "ok", "configured": False}


# ── 通用子表接口（后端「企业微信表格管理」用）────────────────────
# 与 /projects 那组固定表格接口的区别：docid / sheet_id 由调用方传入，
# 因此后端新增一张表无需改本文件、无需改 ai/config.py。
# 缺省（不传）时回退到 ai/config.py 的 wecom_docid / wecom_sheet_id，兼容旧调用。


@wecom_router.get("/sheets/sample", summary="试连子表并取列名样例")
async def wecom_sheet_sample(
    docid: str = Query("", description="文档 ID，留空则用配置默认"),
    sheet_id: str = Query("", description="子表 ID，留空则用配置默认"),
    limit: int = Query(3, ge=1, le=20, description="样例条数"),
) -> dict:
    """给管理页面「测试连接」用：拉少量记录，返回真实列名 + 样例行。

    列名取自实际返回值而不是表结构接口——企微没有稳定的字段元信息接口，
    且页面要的就是「用户真实会看到的列标题」。
    """
    try:
        from ai.integrations.wecom import WecomSmartsheetClient
        client = WecomSmartsheetClient(docid=docid, sheet_id=sheet_id)
        data = await client.pull(limit=limit, offset=0)
        records = data.get("records", [])
        columns: list[str] = []
        for r in records:
            for k in (r.get("values") or {}):
                if k not in columns:
                    columns.append(k)
        return {
            "code": 0,
            "data": {
                "total": data.get("total", len(records)),
                "columns": columns,
                "records": records,
            },
        }
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom sheet_sample 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"读取表格失败: {str(e)}"}


@wecom_router.get("/sheets/records", summary="拉取子表全量记录")
async def wecom_sheet_records(
    docid: str = Query("", description="文档 ID，留空则用配置默认"),
    sheet_id: str = Query("", description="子表 ID，留空则用配置默认"),
) -> dict:
    """全量拉取（内部自动翻页），返回已拍扁的记录。"""
    try:
        from ai.integrations.wecom import WecomSmartsheetClient
        client = WecomSmartsheetClient(docid=docid, sheet_id=sheet_id)
        records = await client.pull_all()
        return {"code": 0, "data": {"total": len(records), "records": records}}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom sheet_records 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"拉取表格失败: {str(e)}"}


# ── 建表：唯一能拿到 API docid 的途径 ────────────────────────
# 手工在企微里新建的智能表格，浏览器链接路径段是 s3_xxx（URL ID），不是 docid，
# 拿去调 get_records 会报 301085。因此新增一张可同步的表必须从这里开始：
# create_doc → 拿到 docid（仅此一次返回）→ 落库 wecom_sheet_source.docid。


class WecomCreateDocRequest(BaseModel):
    doc_name: str = Field(..., description="文档名，最多 255 字符")
    spaceid: str = Field("", description="空间 spaceid，留空则建到默认位置")
    fatherid: str = Field("", description="父目录 fileid；根目录时填 spaceid")
    admin_users: list[str] = Field(default_factory=list, description="文档管理员 userid")


@wecom_router.post("/docs/create", summary="新建智能表格并返回 docid")
async def wecom_create_doc(body: WecomCreateDocRequest) -> dict:
    """新建一张智能表格（doc_type=10）。

    返回 {docid, url, doc_name, sheets}。docid 只在创建时返回一次，
    调用方（backend 的 wecom_sheet_source）必须立刻落库。
    sheets 是该文档下的子表列表，拿它填 sheet_id，省去从浏览器 URL 抠 tab 参数。
    """
    try:
        from ai.integrations.wecom import WecomDocClient
        client = WecomDocClient()
        doc = await client.create_smart_sheet(
            doc_name=body.doc_name,
            spaceid=body.spaceid,
            fatherid=body.fatherid,
            admin_users=body.admin_users,
        )
        sheets = []
        try:
            sheets = await client.list_sheets(doc["docid"])
        except Exception as e:      # 子表查不到不影响建表结果，页面上可手填
            logger.warning(f"wecom create_doc 后查询子表失败: {e}")
        return {"code": 0, "data": {**doc, "sheets": sheets}}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom create_doc 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"新建智能表格失败: {str(e)}"}


@wecom_router.get("/docs/sheets", summary="查询智能表格下的子表")
async def wecom_doc_sheets(
    docid: str = Query(..., description="文档 docid"),
) -> dict:
    """返回 [{"sheet_id", "title"}]，用于页面上选择要同步哪个子表。"""
    try:
        from ai.integrations.wecom import WecomDocClient
        sheets = await WecomDocClient().list_sheets(docid)
        return {"code": 0, "data": {"docid": docid, "sheets": sheets}}
    except ValueError as e:
        return {"code": 1, "message": str(e)}
    except Exception as e:
        logger.error(f"wecom doc_sheets 失败: {e}", exc_info=True)
        return {"code": 1, "message": f"查询子表失败: {str(e)}"}

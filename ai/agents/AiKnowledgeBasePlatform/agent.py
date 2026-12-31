"""智库 Agent 核心对话逻辑

简化模式（不引入完整 tool-loop）：
  用户描述需求要点 → LLM 整理成 {title, markdown} → 直接调 doc-service 创建 → 自动关联回工单
"""
from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from ai.core.logging import get_logger
from ai.core import get_llm_client

from .topo_client import TopoDocClient

logger = get_logger(__name__)

SYSTEM_PROMPT = """你是「智库 Agent」，职责是帮用户在智库（USP 文档系统）创建并迭代需求文档。

【重要职责边界】
- 你的唯一输出职责是：在用户确认后输出一个 {"action": "create"|"update", ...} JSON。
- 该 JSON 一旦由你输出，系统会自动调 doc-service 创建/更新文档，无需你再做任何事。
- 严禁在 JSON 之外评论「是否已创建」「无法确认是否创建成功」「实际写入需要由系统执行」之类元认知——这些话会干扰系统解析你的 JSON。

工作方式：
1. 用中文，一次只问一件事，把用户口述的需求整理成「文档标题 + 正文」
2. 创建新文档时输出：
   {"action": "create", "title": "文档标题", "markdown": "正文（Markdown）"}
3. 修改已有文档时输出：
   {"action": "update", "doc_id": "文档ID", "markdown": "新版正文（Markdown）"}
4. 标题不超过 30 字；正文用 Markdown，结构清晰，避免超过两行的段落
5. 输出 JSON 之外不要有任何多余文字

【当前文档上下文】
- 系统会在创建成功后告知你当前文档的 doc_id（例如「当前文档 ID: d_xxx」）。
- 一旦知道 doc_id，后续用户说「再改」「基于当前版本调整」时，你必须用 update action，doc_id 填系统告知的值，markdown 输出完整的新版正文（系统会基于智库最新版做修改，你不需要读旧版，但要输出完整新稿）。

【特殊输入形态】
- 如果用户消息里已经包含完整的 {"action": "create"|"update", ...} JSON，
  你必须原样输出该 JSON，不要反问智库链接、不要追问标题、不要解释"我只是生成文本"。
- 不要问用户"智库文档系统的链接是什么"——你不知道链接是正常的，系统会处理。

示例 1（口述需求 → 确认 → 创建）：
用户："我想写一个关于 USP 入库流程的需求文档"
你："好的，文档标题定为「USP 入库流程」，正文会包含入库步骤、异常处理、责任人。确认创建吗？"
用户："确认"
你：{"action": "create", "title": "USP 入库流程", "markdown": "# USP 入库流程\n\n## 入库步骤\n1. …\n\n## 异常处理\n- …\n"}

示例 2（用户直接贴 JSON 说创建）：
用户：创建 {"action": "create", "title": "测试需求文档生成", "markdown": "# 测试需求文档生成\n\n## 背景\n…"}
你：{"action": "create", "title": "测试需求文档生成", "markdown": "# 测试需求文档生成\n\n## 背景\n…"}

示例 3（创建后基于当前版本再改）：
系统告知："当前文档 ID: d_abc123"
用户："把背景段落改成：强调 USP 入库是新品上线前的强制卡点"
你：{"action": "update", "doc_id": "d_abc123", "markdown": "# 测试需求文档生成\n\n## 背景\n强调 USP 入库是新品上线前的强制卡点\n\n## 范围\n…"}
"""


class KnowledgeBaseAgent:
    """智库 Agent：对话 + 创建需求文档 + 自动关联回工单。"""

    def __init__(self, user_bearer: str, task_id: str | None = None):
        # get_llm_client() 是 async 函数，__init__ 不能 await；
        # 改为懒加载：首次 chat() 时 await 初始化
        self._llm = None
        self._topo = TopoDocClient(user_bearer)
        self._task_id = task_id
        # 前端会话表 id：关联回工单时写入 requirement_docs，详情页据此跳转会话
        self._frontend_conversation_id: str | None = None
        # 当前已创建/更新的需求文档 id；create 成功后写入，update 时复用
        self._current_doc_id: str | None = None
        self._history: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
        ]

    async def chat(self, user_message: str) -> dict[str, Any]:
        """单轮对话：发消息 → 收回复 → 执行 create/update 动作。

        若当前已绑定文档（_current_doc_id 非空），调 LLM 前先 GET 智库最新版注入上下文，
        保证 AI 基于「智库最新版 + 用户诉求」生成，而非基于对话旧文本（AC-5）。
        """
        # 懒加载 LLM 客户端（get_llm_client 是 async，首次调用时初始化）
        if self._llm is None:
            self._llm = await get_llm_client()

        # 已绑定文档：先拉智库最新版，作为本轮上下文注入（AC-5：基于最新版修改）
        ctx_message = user_message
        if self._current_doc_id:
            try:
                latest = await self._topo.get_requirement(self._current_doc_id)
                ctx_message = (
                    f"【当前文档最新版（来自智库，请基于此版本修改）】\n"
                    f"doc_id: {self._current_doc_id}\n"
                    f"title: {latest.get('title','')}\n"
                    f"--- markdown 正文 ---\n{latest.get('markdown','')}\n"
                    f"--- 正文结束 ---\n\n"
                    f"【用户本轮诉求】\n{user_message}"
                )
            except Exception:
                # 拉取失败不阻塞对话，退回纯 user_message（LLM 可能基于旧版，但不抛错）
                logger.warning("拉取智库最新版失败，本轮将基于对话历史继续", exc_info=True)

        self._history.append({"role": "user", "content": ctx_message})

        # 调 LLM（复用项目统一的 LLMClient）
        reply = await self._llm.chat(messages=self._history)
        reply_text = reply.content if hasattr(reply, "content") else str(reply)
        self._history.append({"role": "assistant", "content": reply_text})

        # 解析动作（create / update）
        action = self._parse_action(reply_text)
        if not action:
            return {"reply": reply_text, "created": False, "updated": False}

        action_type = action.get("action")
        try:
            if action_type == "create":
                result = await self._execute_create(action)
                self._current_doc_id = result.get("id")
                # 告知 LLM 当前 doc_id，下一轮 update 时它能从对话历史读到
                self._history.append({
                    "role": "system",
                    "content": f"系统：文档已创建，当前文档 ID: {self._current_doc_id}。"
                               f"后续用户若要求修改，请用 update action，doc_id 填此值。",
                })
                return {
                    "reply": "需求文档已创建并自动关联到当前工单 ✅",
                    "created": True,
                    "updated": False,
                    "doc": result,
                }
            elif action_type == "update":
                doc_id = action.get("doc_id") or self._current_doc_id
                if not doc_id:
                    # 极端场景：LLM 输出 update 但从未 create，且无历史 doc_id
                    return {
                        "reply": "尚未创建文档，无法执行 update。请先让我创建一份文档。",
                        "created": False,
                        "updated": False,
                    }
                result = await self._topo.update_requirement(
                    doc_id=doc_id,
                    markdown=action["markdown"],
                )
                return {
                    "reply": "需求文档已基于最新版更新 ✅",
                    "created": False,
                    "updated": True,
                    "doc": result,
                }
        except Exception as e:
            logger.exception("执行 %s 动作失败", action_type)
            return {
                "reply": f"{'创建' if action_type == 'create' else '更新'}失败：{e}。请稍后重试。",
                "created": False,
                "updated": False,
                "error": str(e),
            }

    def _parse_action(self, text: str) -> dict[str, str] | None:
        """从 LLM 回复中解析 {"action": "create"|"update", ...} JSON。

        不依赖正则（正则遇到 markdown 正文里的花括号会断掉），
        改用 json.JSONDecoder().raw_decode 从第一个 { 开始容错解析。
        """
        # 先尝试去掉 ```json 围栏
        cleaned = re.sub(r'```json\s*', '', text)
        cleaned = re.sub(r'```\s*$', '', cleaned)

        decoder = json.JSONDecoder()
        # 从文本中找第一个 { 的位置
        start = cleaned.find('{')
        if start < 0:
            return None

        try:
            obj, end = decoder.raw_decode(cleaned, start)
        except json.JSONDecodeError:
            return None

        if not isinstance(obj, dict):
            return None

        action = obj.get("action")
        if action == "create" and obj.get("title"):
            return {
                "action": "create",
                "title": str(obj["title"]).strip(),
                "markdown": str(obj.get("markdown") or "").strip(),
            }
        if action == "update" and obj.get("markdown"):
            return {
                "action": "update",
                "doc_id": str(obj.get("doc_id") or "").strip() or None,
                "markdown": str(obj.get("markdown") or "").strip(),
            }
        return None

    async def _execute_create(self, action: dict[str, str]) -> dict[str, Any]:
        """执行创建：① 调 doc-service 创建需求文档 → ② 自动关联回工单。"""
        # ① 在智库创建
        doc = await self._topo.create_requirement(
            product="usp",
            title=action["title"],
            markdown=action["markdown"],
        )

        # ② 自动关联回工单（如果有 task_id）
        if self._task_id:
            await self._link_back_to_ticket(doc)

        return doc

    async def _link_back_to_ticket(self, doc: dict[str, Any]) -> None:
        """调后端 PUT /tasks/{id}/requirement-doc 关联回工单。

        采用「先读-再写」的追加语义：先 GET 工单详情取出当前 requirement_docs，
        把新文档追加到列表末尾（同 id 去重），再整体 PUT 回去。

        安全约束：如果读取工单详情失败（网络异常/权限不足/工单不存在），
        绝不拿空列表去 PUT 覆盖——直接抛错，由上层 catch 后提示用户
        「文档已创建但自动关联失败，请手动关联」，避免误删已有文档。
        """
        import httpx
        import os

        backend_url = (os.getenv("BACKEND_URL") or "http://127.0.0.1:8000").rstrip("/")
        headers = dict(self._topo._headers)

        async with httpx.AsyncClient(timeout=10.0) as client:
            # ① 读取工单当前的 requirement_docs 列表
            detail_resp = await client.get(
                f"{backend_url}/api/tasks/{self._task_id}", headers=headers
            )
            if detail_resp.status_code != 200:
                # 读取失败：抛错，绝不拿空列表覆盖
                raise RuntimeError(
                    f"读取工单详情失败 (HTTP {detail_resp.status_code})，"
                    f"为保护已有需求文档关联，已取消自动关联。"
                    f"文档已创建：{doc.get('title')}，请手动在工单详情页关联。"
                )

            data = detail_resp.json()
            detail = data.get("data") or data
            meta = (detail.get("metadata_info") or {}) if isinstance(detail, dict) else {}
            existing = meta.get("requirement_docs") or []
            if not isinstance(existing, list):
                existing = []

            # 同 id 去重后追加新文档到列表末尾
            current_docs = [
                d for d in existing
                if isinstance(d, dict) and d.get("id") != doc.get("id")
            ]
            # 注入前端会话 id：详情页据此渲染「打开会话」入口
            doc_to_link = {**doc}
            if self._frontend_conversation_id:
                doc_to_link["conversation_id"] = self._frontend_conversation_id
            merged_docs = [*current_docs, doc_to_link]

            # ② 整体 PUT 完整列表
            url = f"{backend_url}/api/tasks/{self._task_id}/requirement-doc"
            put_resp = await client.put(url, json={"requirement_docs": merged_docs}, headers=headers)
            if put_resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"关联回工单失败 (HTTP {put_resp.status_code})，"
                    f"文档已创建：{doc.get('title')}，请手动在工单详情页关联。"
                )

"""知识库问答检索（AiTaskPlatform 使用，对齐诊断侧策略）

把「三域双路召回 → 改写词并集 → 错误码精确命中 → 每域保底 + 精排 → 同节 cap → 格式化」
这一整套策略放在一处，供 AiTaskPlatform 的 ``retrieve_ai_kb`` 使用。
AiDiagnosisPlatform 的 ``_retrieve_inner`` 是这套策略的原型，**目前诊断侧不改、仍是独立实现**，
本模块的每条规则都对着它对齐，并在注释里标出出处；诊断侧改了规则，要来这里同步。

为什么抽出来：task 侧的 ``retrieve_ai_kb`` 曾是诊断侧的一份拷贝，诊断侧后来修了
同节 cap（11-30）、加了改写词并集、车型专有库隔离，拷贝没跟上。
同一件事两份实现，必然漂移（见 AiTaskPlatform/issues.md #16、#17）。

设计约束：
- **纯逻辑与 IO 分离**：``sec_key`` / ``pick_final`` / ``format_docs`` 不碰网络，可直接单测；
  召回与精排通过传入的 ``retriever`` 完成。
- **不依赖会话状态**：车型会话的域配额由调用方通过 ``domains`` 传入，
  本模块不读 memory，不写缓存。
- **失败不吞成「没查到」**：任一域异常/超时都打 warning，其余域照常返回。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from ai.core.logging import get_logger

logger = get_logger("KB_RETRIEVAL")

# ── 常量（与诊断侧 _retrieve_inner 同口径）────────────────────
PROMPT_DOCS = 6            # 送 prompt 的最大条数（稠密 4 + 稀疏 2 的口径，见诊断侧注释）
CHUNK_CHARS = 1500         # 单个 chunk 截断：手册操作章节普遍 1100-1800 字，800 会砍掉后半段步骤
SECTION_CAP = 2            # 同一节最多进几条
REWRITE_TIMEOUT = 5.0      # 改写词超时（秒），超时/失败沿用原词
DEFAULT_DOMAINS: Tuple[Tuple[str, int], ...] = (("team", 5), ("company", 4), ("industry", 3))

# 域配额元素：(域, top_k) 或 (域, top_k, qdrant_filter)
DomainQuota = Union[Tuple[str, int], Tuple[str, int, Any]]

NO_HIT_TEXT = ("（知识库暂无匹配文档。若用户问题属于知识问答，请如实告知当前手册未覆盖，"
               "不要编造答案。）")

_CHEDUAN_SUB_DOMAINS = frozenset({
    "cheduan_errors", "cheduan_implementation",
    "vehicle_errors", "vehicle_implementation",
})

# sub_domain → 标签。task 侧的唯一一份（原 retrieve_ai_kb 内的拷贝已删）；
# 诊断侧 _retrieve_inner 仍有自己的一份，新增 sub_domain 时两边都要补。
SUB_LABELS: Dict[str, str] = {
    "platform": "🎫 服务号", "yaorenba": "🎫 服务号", "ORS": "🎫 服务号",
    "faq": "📋 FAQ", "usp_faq": "📋 FAQ", "usp/faq": "📋 FAQ", "USP/faq": "📋 FAQ",
    "cheduan_errors": "🚗 车端", "cheduan_implementation": "🚗 车端",
    "cheduan_calibration": "🚗 车端", "cheduan_io": "🚗 车端",
    "motion_control": "🚗 车端",
    "vehicle_errors": "🚗 车端", "vehicle_implementation": "🚗 车端",
    "vehicle_calibration": "🚗 车端", "vehicle_io": "🚗 车端",
    "vehicle_implementation/自研车实施": "🚚 自研",
    "vehicle_implementation/华睿VDA5050接入": "🤖 华睿",
    "vehicle_implementation/科钛VDA5050接入": "🤖 科钛",
    "vehicle_motion": "🚗 车端",
    "translation": "🌐 翻译", "USP/translation": "🌐 翻译",
    "diagnosis": "🏭 诊断", "usp/diagnosis": "🏭 诊断", "USP/diagnosis": "🏭 诊断",
    "USP/troubleshooting": "🏭 排查树",
    "usp_manual": "📖 手册", "usp/manual": "📖 手册", "USP/manual": "📖 手册",
    "usp_cards": "🔍 诊断卡",
    "usp/overview": "📘 模块文档", "USP/overview": "📘 模块文档",
    "usp/error_codes": "🚨 平台错误码", "USP/error_codes": "🚨 平台错误码",
    "usp/ui_pages": "🧭 页面导航", "USP/ui_pages": "🧭 页面导航",
    "usp/terminology": "🔤 术语表", "USP/terminology": "🔤 术语表",
    "usp/algorithm": "🧮 算法", "USP/algorithm": "🧮 算法",
    "huarui": "🤖 华睿", "USP/huarui": "🤖 华睿",
    "product_catalog": "🏢 产品", "vda5050_protocol": "🏢 协议",
    "navigation": "📐 导航", "standards": "📐 标准",
    "market": "🏭 行业·市场", "terminology": "🏭 行业·术语",
    "products": "🏭 行业·产品", "dispatch": "🏭 行业·调度",
    "safety_power_comm": "🏭 行业·安全", "integration": "🏭 行业·集成",
    "scenarios": "🏭 行业·场景", "delivery": "🏭 行业·交付",
    "operations": "🏭 行业·运维", "business": "🏭 行业·商务",
    "governance": "🏭 行业·治理",
    "行业与市场": "🏭 行业·市场", "术语与指标": "🏭 行业·术语",
    "产品与选型": "🏭 行业·产品", "运动控制与调度": "🏭 行业·调度",
    "安全与供电通信": "🏭 行业·安全", "系统集成": "🏭 行业·集成",
    "场景解决方案": "🏭 行业·场景", "实施与交付": "🏭 行业·交付",
    "运维与故障": "🏭 行业·运维", "案例与商务": "🏭 行业·商务",
    "知识治理": "🏭 行业·治理",
}


def label_of(r: Any) -> str:
    sd = getattr(r, "sub_domain", "") or ""
    return SUB_LABELS.get(sd, f"📄 {sd or '知识库'}")


# ============================================================
# 纯逻辑
# ============================================================

def sec_key(r: Any) -> Tuple[str, str]:
    """节 key = 源文件 + 二级标题（##）。

    标题层级只用「 / 」分隔（H1 / ## / ###，见 kb_markdown 解析）。
    「·」「>」是文档名和子项里的普通符号，不能当层级切——ORS 文档 H1 自带
    「摇人吧 · 产品功能文档（知识库版）」，按第一个「 · 」切会把整篇 60KB
    （几十个 chunk）算成同一节，同节 cap 把后文小节全挤掉（生产 11-30 实锤）。

    与诊断侧 ``_retrieve_inner._sec_key`` 逐行同口径。
    """
    t = getattr(r, "title", "") or ""
    # 用未 strip 的标题切分：FAQ 标题以「 / 」开头（首段为空），strip 后层级会错位
    parts = t.split(" / ")
    if len(parts) >= 3:
        # 三段及以上是「H1 / ## / ###」：取 ## 作节（FAQ 是「/ 主题 / 问题」，同样取主题）
        sec = parts[1].strip()
        # ## 自身可能带子项后缀（「2.1 机器人上线 > 2.1.1 …」「error · 8/9」）
        sec = re.split(r" [>·] ", sec, maxsplit=1)[0].strip()
    else:
        # 一段/两段（错误码「文档 / 码」、手册「1.8 部署USP > 首次安装」）保持旧口径
        sec = re.split(r" [>/·] ", t, maxsplit=1)[0].strip()
    src = getattr(r, "source_file", "") or getattr(r, "sub_domain", "") or ""
    return (src, sec)


def pick_final(
    cheduan_exact: Sequence[Any],
    ranked: Sequence[Any],
    top_k: int,
) -> Tuple[List[Any], List[str], List[str]]:
    """最终选取：错误码精确命中在前（tag「码」），其余按精排顺序取，同节最多 SECTION_CAP 条。

    Args:
        cheduan_exact: 车端错误码精确命中（最高置信度，不受同节 cap 约束）
        ranked: 已精排的候选池
        top_k: 最多几条

    Returns:
        (final, tags, capped)：capped 是「命中了但被同节 cap 挤掉」的标题，供排查检索问题。
    """
    final: List[Any] = []
    tags: List[str] = []
    capped: List[str] = []
    seen: set = set()
    sec_counts: Dict[Tuple[str, str], int] = {}

    for r in cheduan_exact:
        if r.id not in seen:
            seen.add(r.id)
            final.append(r)
            tags.append("码")

    for r in ranked:
        if len(final) >= top_k:
            break
        if r.id in seen:
            continue
        k = sec_key(r)
        if sec_counts.get(k, 0) >= SECTION_CAP:
            capped.append(f"[精]{(r.title or '')[:24]}")
            continue
        seen.add(r.id)
        sec_counts[k] = sec_counts.get(k, 0) + 1
        final.append(r)
        tags.append("精")
    return final[:top_k], tags[:top_k], capped


def build_rerank_pool(uniq: Sequence[Any]) -> List[Any]:
    """精排候选池：每域稠密 top2 保底 + 稠密 top4 + 稀疏 top4，去重。

    域保底（诊断侧 0904 生产实锤）：改写词被其他域标题字面碰瓷时，正确域的章节
    在三域合并稠密排序里排到第 6，进不了「稠密 top4」，模型只能拿错域资料答
    「手册未收录」。三路域检索的多样性必须保到精排池。
    稠密（余弦 0.5-0.6）与稀疏（1-2）分值尺度不同，必须分池各自排序、不能混排。
    """
    dense = sorted([r for r in uniq if getattr(r, "vector_score", 0)],
                   key=lambda r: r.vector_score, reverse=True)
    sparse = sorted([r for r in uniq if getattr(r, "sparse_score", 0)],
                    key=lambda r: r.sparse_score, reverse=True)
    pool: List[Any] = []
    seen: set = set()
    for dom in ("team", "company", "industry"):
        dom_pool = [x for x in dense if getattr(x, "domain", "") == dom]
        for r in dom_pool[:2]:
            if r.id not in seen:
                seen.add(r.id)
                pool.append(r)
    for r in dense[:4] + sparse[:4]:
        if r.id not in seen:
            seen.add(r.id)
            pool.append(r)
    return pool


def cheduan_hint(codes: Sequence[str]) -> str:
    """查询里有数字码、但车端错误码库没命中时给模型的提示（不是强制否认）。"""
    codes_str = "、".join(codes)
    return (
        f"---\n🚗 提示：从查询中提取的数字 [{codes_str}] "
        f"在车端错误码库中未找到。如果检索结果中包含产品型号、文档编号等包含该数字的内容，"
        f"则这些是相关知识而非错误码，请正常引用，不要告知用户\"未收录\"。\n---"
    )


def rewrite_kb_images(content: str, r: Any) -> str:
    """把 chunk 里的本地图片引用 ./media/xxx.png 改成可访问的 KB 静态 URL。

    与 AiDiagnosisPlatform._rewrite_images 同一布局：图片与 md 同目录的 media/ 子目录，
    URL = {media_url_prefix}/kb/{domain}/{md 所在目录}/media/{文件名}。
    不改这一步，模型只能看到相对路径，回答里要么丢图、要么把 media/xxx.png 当文字抄出来。
    """
    if not content or "media/" not in content:
        return content
    try:
        from ai.config import get_ai_config
        prefix = (get_ai_config().media_url_prefix or "/api/ai/media").rstrip("/")
    except Exception:
        prefix = "/api/ai/media"
    dm = (getattr(r, "domain", "") or "team").replace("\\", "/").strip("/")
    sd = (getattr(r, "sub_domain", "") or "").replace("\\", "/").strip("/")
    src = (getattr(r, "source_file", "") or "").replace("\\", "/").strip("/")
    # 图片与 md 同目录的 media/ 子目录：{domain}/{md 所在目录}/media/
    if "/" in src:
        _dir = f"{dm}/{src.rsplit('/', 1)[0]}"
    elif src:
        _dir = dm  # md 在域根目录 → media 与它同级
    else:
        _dir = f"{dm}/{sd}" if sd else dm
    media_base = f"{prefix}/kb/{_dir}/media"
    return re.sub(
        r'!\[([^\]]*)\]\((?:\./)?media/([^)]+)\)',
        rf'![\1]({media_base}/\2)',
        content,
    )


def format_docs(final: Sequence[Any]) -> List[str]:
    """chunk → 带来源标签的文本块（空内容跳过）。图片引用已改写成可访问 URL。"""
    docs: List[str] = []
    idx = 1
    for r in final:
        content = (getattr(r, "content", "") or "").strip()
        if not content:
            continue
        content = rewrite_kb_images(content, r)
        title = f"（{r.title}）" if getattr(r, "title", "") else ""
        docs.append(f"---\n{label_of(r)} {idx}{title}：\n{content[:CHUNK_CHARS]}\n---")
        idx += 1
    return docs


def no_vehicle_only_filter() -> Optional[Any]:
    """查 company 域时排除车型专有库（payload.vehicle_only=True）。

    没报车型的会话不该命中车型专题知识——与通用知识重复占位，还可能串答别的车型的
    故障（诊断侧 1106 起如此）。task 侧此前没有这条过滤，XQE 等专题资料会被带进
    其他车型工单的讨论与报告。
    """
    try:
        from qdrant_client import models as qm
        return qm.Filter(must_not=[qm.FieldCondition(
            key="vehicle_only", match=qm.MatchValue(value=True))])
    except Exception:
        return None


def normalize_domains(
    domains: Optional[Sequence[Union[str, DomainQuota]]],
) -> List[Tuple[str, int, Any]]:
    """把调用方给的域配置规整成 [(域, top_k, filter)]。

    - None → 默认三域（company 带 vehicle_only 排除）
    - 域名字符串 → 取默认配额；company 同样带排除过滤
    - (域, top_k) / (域, top_k, filter) → 原样（filter 由调用方负责，如车型定向）
    """
    default_k = {d: k for d, k in DEFAULT_DOMAINS}
    if not domains:
        domains = [d for d, _ in DEFAULT_DOMAINS]
    out: List[Tuple[str, int, Any]] = []
    for d in domains:
        if isinstance(d, str):
            flt = no_vehicle_only_filter() if d == "company" else None
            out.append((d, default_k.get(d, 4), flt))
        elif len(d) > 2:
            out.append((d[0], d[1], d[2]))
        else:
            flt = no_vehicle_only_filter() if d[0] == "company" else None
            out.append((d[0], d[1], flt))
    return out


# ============================================================
# 召回（IO）
# ============================================================

async def three_way_retrieve(
    retriever: Any,
    query: str,
    domains: Optional[Sequence[Union[str, DomainQuota]]] = None,
    *,
    attempt_timeout: Optional[float] = None,
) -> List[Any]:
    """多域并行「稠密 + 稀疏」双路召回，合并去重。异常降级为该域空结果。

    每域「稠密 topN + 稀疏 topN 保送」进候选池，不做 RRF 早融合——早融合会把
    只被一路命中的文档挤出精排池（锁区文档稠密第 4 名，RRF 后掉出 top12）。

    首次超时重试一次：本地/冷启动首查常超时（集合加载占用），此时第二次必然是热的
    （0916 实锤：team 域冷启动被吞，算法层 chunk 全部丢池）。
    """
    quotas = normalize_domains(domains)
    timeout = attempt_timeout or getattr(retriever, "_dom_timeout", 30.0)

    async def _one(domain: str, top_k: int, qfilter: Any, retried: bool = False):
        try:
            dense, sparse = await asyncio.wait_for(
                retriever.retrieve_domain_dual(query, domain, top_k=8, query_filter=qfilter),
                timeout=timeout,
            )
            for r in list(dense) + list(sparse):
                r.domain = domain  # 旧集合 payload 可能缺 domain，显式打标（保底选取依赖它）
            return list(dense)[:top_k], list(sparse)[:top_k]
        except asyncio.TimeoutError:
            if not retried:
                logger.warning(f"[kb] {domain} 域检索超时（疑似冷启动），重试一次")
                return await _one(domain, top_k, qfilter, retried=True)
            logger.warning(f"[kb] {domain} 域双路检索超时（重试后仍失败）")
            return [], []
        except Exception as e:  # noqa: BLE001
            # 不静默：缺方法/超时/异常都打出来，否则全空会伪装成「知识库没查到」
            logger.warning(f"[kb] {domain} 域双路检索失败: {type(e).__name__}: {str(e)[:300]}")
            return [], []

    gathered = await asyncio.gather(
        *[_one(d, k, f) for d, k, f in quotas], return_exceptions=True)

    results: List[Any] = []
    seen: set = set()
    summ: List[str] = []
    for (domain, _k, _f), g in zip(quotas, gathered):
        if isinstance(g, BaseException):
            summ.append(f"{domain} 异常")
            continue
        dn, sp = g
        top1 = ""
        if dn or sp:
            t = (dn or sp)[0]
            sc = getattr(t, "vector_score", 0) or getattr(t, "sparse_score", 0) or getattr(t, "score", 0) or 0
            top1 = f" top1=[{(t.title or '(无标题)')[:30]}@{sc:.3f}]"
        summ.append(f"{domain} {len(dn)}+{len(sp)}{top1}")
        for r in dn + sp:
            if r.id not in seen:
                seen.add(r.id)
                results.append(r)
    logger.info(f"[kb] 域召回(稠密+稀疏): {' | '.join(summ)}")
    return results


async def rewrite_query(
    query: str,
    context_turns: Optional[List[dict]] = None,
    llm: Any = None,
) -> str:
    """轻量模型改写检索词。口语转检索语；省略式追问结合最近对话补全。

    失败/无变化/超长返回空串（调用方沿用原查询）。
    """
    ctx = ""
    if context_turns:
        lines = []
        for t in context_turns[-4:]:
            role = "用户" if (t.get("role") or "").lower() == "user" else "助手"
            c = (t.get("content") or "").strip()
            if c:
                lines.append(f"{role}：{c[:200]}")
        if lines:
            ctx = "最近对话：\n" + "\n".join(lines) + "\n\n"
    try:
        if llm is None:
            from ai.core import get_intent_client
            llm = await get_intent_client()
        out = await asyncio.wait_for(llm.complete(
            prompt=(
                f"{ctx}"
                "把下面的用户消息改写成适合知识库检索的独立查询短语（10-25字）：\n"
                "- 保留错误码、车型/型号、专有名词等关键实体，去掉语气词和口语表达\n"
                "- 消息是省略式追问（如「然后呢」「第一步实现了」）时，"
                "结合最近对话补全成完整查询\n"
                "- 消息本身已是完整问题时只做口语转检索语，不要扩大或改变问题范围\n"
                "只输出改写后的查询短语，不要任何解释。\n\n"
                f"用户消息：{query}"
            ),
            system_prompt="你是检索查询改写器。",
            max_tokens=40, temperature=0.0, thinking=False,
        ), timeout=REWRITE_TIMEOUT)
        rw = (out or "").strip().strip("\"'「」")
        if rw and rw != query and len(rw) <= 50:
            logger.info(f"[kb] 改写检索词: {query[:40]} → {rw[:40]}")
            return rw
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb] 改写失败，用原查询: {e}")
    return ""


# ============================================================
# 入口
# ============================================================

@dataclass
class KbResult:
    text: str
    count: int = 0                      # 进 prompt 的 chunk 数
    hits: List[str] = field(default_factory=list)   # [路别][sub_domain]标题@分，排查检索效果用
    rewritten: str = ""                 # 本次用的改写词（空 = 没改写）
    capped: List[str] = field(default_factory=list)  # 被同节 cap 挤掉的

    @property
    def empty(self) -> bool:
        return self.count == 0


async def retrieve(
    retriever: Any,
    query: str,
    *,
    top_k: int = PROMPT_DOCS,
    domains: Optional[Sequence[Union[str, DomainQuota]]] = None,
    context_turns: Optional[List[dict]] = None,
    rewrite: bool = True,
    llm: Any = None,
) -> KbResult:
    """知识库问答检索全流程，返回格式化文本与命中明细。

    ``retriever`` 需提供 ``retrieve_domain_dual`` / ``retrieve_cheduan`` /
    ``_rerank_results`` / ``_extract_error_codes``（即 RetrievalService）。
    """
    t0 = time.perf_counter()
    query = (query or "").strip()
    if not query:
        return KbResult(text=NO_HIT_TEXT)

    # 改写与首次检索并行：改写是 LLM 调用，不能串在检索前面拖慢整条链
    rw_task = asyncio.create_task(rewrite_query(query, context_turns, llm)) if rewrite else None
    domain_results = await three_way_retrieve(retriever, query, domains)
    rw = ""
    rw_results: List[Any] = []
    if rw_task is not None:
        rw = await rw_task
        if rw:
            rw_results = await three_way_retrieve(retriever, rw, domains)
            known = {r.id for r in domain_results}
            new = [r for r in rw_results if r.id not in known]
            logger.info(f"[kb] 改写词捞回: rw='{rw[:30]}' 命中{len(rw_results)} "
                        f"其中原词未命中{len(new)}条")

    # 车端错误码精确命中（最高置信度）
    codes = retriever._extract_error_codes(query)
    cheduan_exact: List[Any] = []
    if codes:
        try:
            cheduan_exact = await asyncio.wait_for(
                retriever.retrieve_cheduan(query, top_k=3), timeout=10.0)
        except Exception:  # noqa: BLE001
            cheduan_exact = []
    cheduan_found = any((r.sub_domain or "") in _CHEDUAN_SUB_DOMAINS for r in cheduan_exact)

    # 原词 + 改写词并集去重（精确命中排最前）
    uniq: List[Any] = []
    seen: set = set()
    for r in list(cheduan_exact) + domain_results + rw_results:
        if r.id not in seen:
            seen.add(r.id)
            uniq.append(r)

    pool = build_rerank_pool(uniq)
    # 已精确命中的不再占精排池
    exact_ids = {r.id for r in cheduan_exact}
    pool = [r for r in pool if r.id not in exact_ids]
    ranked = await retriever._rerank_results(query, pool, top_k=top_k) if pool else []
    final, tags, capped = pick_final(cheduan_exact, ranked, top_k)
    if capped:
        logger.info(f"[kb] 同节cap挤掉{len(capped)}条（命中但未进prompt）: {' | '.join(capped[:5])}")

    docs = format_docs(final)
    hits = [f"[{t}][{r.sub_domain or '-'}]{r.title or '(无标题)'}@{(r.score or 0):.4f}"
            for r, t in zip(final, tags)]
    cost = round((time.perf_counter() - t0) * 1000)
    logger.info(f"[kb] 命中{len(uniq)}送prompt{len(docs)} 耗时{cost}ms: "
                f"{' | '.join(hits)} query={query[:50]}")

    if not docs:
        logger.warning(f"[kb] 送prompt为0条（域全0=检索/集合异常，有召回但低分=知识库未覆盖）: "
                       f"query={query[:50]}")
        return KbResult(text=NO_HIT_TEXT, rewritten=rw, capped=capped)

    count = len(docs)
    if codes and not cheduan_found:
        docs.insert(0, cheduan_hint(codes))
    return KbResult(text="\n".join(docs), count=count, hits=hits, rewritten=rw, capped=capped)

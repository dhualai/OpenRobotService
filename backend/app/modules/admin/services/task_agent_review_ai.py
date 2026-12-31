"""TaskAgent 人工审核的 AI 预判。

人工审核工作台把 U 老师某条公开回复归为 7 类结论；这里让 LLM 结合工单描述、
工程师填写的解决方式、以及讨论区里的后续反馈（尤其是工程师纠正/确认），
先给出一个可一键采用的建议，减少逐单翻阅成本。
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional

from app.core.llm_client import get_llm_client
from app.modules.admin.services.learning_content import redact

OUTCOMES = (
    "resolved", "root_cause", "advanced", "no_progress",
    "misleading", "undetermined", "out_of_scope",
)
ADVANCED_OUTCOMES = ("resolved", "root_cause", "advanced")
VERDICT_BY_OUTCOME = {
    "resolved": "有效推进",
    "root_cause": "有效推进",
    "advanced": "有效推进",
    "no_progress": "无效推进",
    "misleading": "无效推进",
    "undetermined": "待判定",
    "out_of_scope": "非排查",
}

_SYSTEM_PROMPT = """你是工单排查回复的审核助手。审核对象是 U老师（AI 客服）在某张工单讨论区里的一条公开回复。
你要结合工单描述、工程师最终填写的解决方式、以及讨论区里工程师/用户的后续反馈，判断这条 U老师回复对问题排查的真实价值。

## 可选结论（必须选一个，输出英文枚举）
- resolved：直接解决。U老师给出的做法/结论被工程师采用并确认解决了问题，或与最终解决方式高度一致且被确认生效。
- root_cause：定位根因。U老师准确指出根因/问题归属，明显帮助工程师定位；即使未直接完成最终解决。
- advanced：有效推进。给出有价值的新方向、具体排查步骤或关键信息，对推进有实质帮助，但未到定位根因或解决。
- no_progress：未推进。泛泛而谈、重复已知信息、只建议补充截图/日志/时间，或给出没有信息量的通用清单。
- misleading：误导。结论/建议错误，与工程师纠正或最终解决方式相矛盾，重复已排除项，或把推测说成确定结论。
- undetermined：待判定。证据不足（工单未解决、评论未被采纳、信息太少），无法判断是否有价值。
- out_of_scope：非排查回复。不是排障回复，如闲聊、能力边界说明、拒绝执行操作、纯项目信息查询等。

## 判定规则
1. 以工程师后续回复和最终解决方式为准。工程师明确纠正 U老师、或 U老师的建议被证实无效/被绕过时，不能判有效推进，优先判 misleading 或 no_progress。
2. 若 U老师是在当时信息不足下提出合理推测，不要仅因后来结论不同就判误导；但若与当时已有证据矛盾、重复已排除项、编造不存在入口，判 misleading。
3. 只评价“被审核回复”这一条，不因同一工单其他 U老师回复的表现加分或扣分。
4. evidence_comment_id 选讨论区里最能支撑你判断的关键评论（优先工程师纠正/确认/解决评论），必须使用评论列表中真实存在的 id；无法确定填 null。
5. reason 用不超过 80 字的中文说明判断依据，不要复述整段工单。

只输出一个 JSON，不要其他文字：
{"outcome":"resolved|root_cause|advanced|no_progress|misleading|undetermined|out_of_scope","verdict":"有效推进|无效推进|待判定|非排查","reason":"...","evidence_comment_id":123,"confidence":0.85}"""


def _clean(text: Any, limit: int) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    return value[:limit]


def _format_comment(comment: dict[str, Any], limit: int = 600) -> str:
    cid = comment.get("id")
    author = comment.get("author") or comment.get("created_by") or "?"
    when = comment.get("created_at") or ""
    content = _clean(comment.get("content"), limit)
    if not content:
        content = "[有附件，未读取]" if comment.get("attachments") else ""
    return f"[评论id={cid}] {author} {when}: {content}".strip()


def build_review_ai_prompt(
    *,
    title: str,
    description: str,
    resolution_summary: str,
    comments: Iterable[dict[str, Any]],
    target_comment_id: str | int,
    target_comment: Optional[dict[str, Any]] = None,
    max_chars: int = 15000,
) -> str:
    """组装 AI 预判 prompt（纯函数，便于单测）。"""
    items = list(comments or [])
    target_id = str(target_comment_id)
    target = target_comment or next((c for c in items if str(c.get("id")) == target_id), None)
    if target is None:
        raise ValueError("找不到被审核的 U 老师回复")

    # 人工评论（工程师/用户）优先，U老师其他回复只作为背景；按时间保留最近的内容，
    # 总长度受限，避免长工单把 prompt 撑爆。
    human_lines = [
        _format_comment(c) for c in items
        if str(c.get("id")) != target_id
        and not c.get("is_teacher")
        and not c.get("created_by") == "U老师"
    ]
    teacher_bg = [
        _format_comment(c, 300) for c in items
        if str(c.get("id")) != target_id
        and (c.get("is_teacher") or c.get("created_by") == "U老师")
    ]

    target_line = _format_comment({**target, "id": target_id}, 1500)
    lines: list[str] = []
    budget = max(1500, max_chars - len(target_line) - 1200)
    used = 0
    # 人工评论按时间正序保留，超出预算时丢弃最早的评论并注明
    dropped = 0
    kept_human: list[str] = []
    for line in reversed(human_lines):
        if used + len(line) + 1 > budget:
            dropped += 1
            continue
        kept_human.append(line)
        used += len(line) + 1
    kept_human.reverse()
    if dropped:
        lines.append(f"（较早的 {dropped} 条人工评论已省略）")
    lines.extend(kept_human)

    # U老师其他回复只取最近几条作背景
    for line in teacher_bg[-5:]:
        if len("\n".join(lines)) + len(line) > max_chars:
            break
        lines.append(line)

    return (
        f"## 工单\n标题：{_clean(title, 160) or '（无）'}\n"
        f"描述：{_clean(description, 1500) or '（无）'}\n"
        f"最终解决方式（工程师填写）：{_clean(resolution_summary, 1200) or '（未填写）'}\n\n"
        f"## 被审核的 U 老师回复（评论id={target_id}）\n{target_line}\n\n"
        f"## 讨论区其他评论（按时间，含工程师/用户反馈）\n"
        + ("\n".join(lines) if lines else "（无）")
    )


def parse_ai_review_suggestion(
    raw: str, valid_comment_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """解析 LLM 输出并做字段清洗；解析失败抛 ValueError。"""
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start:end + 1]
    try:
        data = json.loads(text)
    except Exception as exc:
        raise ValueError("AI 预判返回格式无法解析") from exc
    if not isinstance(data, dict):
        raise ValueError("AI 预判返回格式无法解析")

    outcome = str(data.get("outcome") or "").strip()
    if outcome not in OUTCOMES:
        # 兼容模型把中文标签/多余前后缀带回来的情况
        alias = {
            "直接解决": "resolved", "定位根因": "root_cause", "有效推进": "advanced",
            "未推进": "no_progress", "误导": "misleading", "待判定": "undetermined",
            "非排查回复": "out_of_scope", "非排查": "out_of_scope",
        }
        outcome = alias.get(outcome, "")
    if outcome not in OUTCOMES:
        raise ValueError(f"AI 预判返回了未知结论: {data.get('outcome')!r}")

    evidence = data.get("evidence_comment_id")
    evidence_id: Optional[str] = None
    if evidence is not None and str(evidence).strip() not in ("", "null", "None"):
        try:
            evidence_id = str(int(str(evidence).strip()))
        except (TypeError, ValueError):
            evidence_id = None
    if valid_comment_ids is not None and evidence_id not in valid_comment_ids:
        evidence_id = None

    confidence = data.get("confidence")
    try:
        confidence = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        confidence = 0.0

    verdict = str(data.get("verdict") or "").strip()
    expected_verdict = VERDICT_BY_OUTCOME[outcome]
    if not verdict or verdict != expected_verdict:
        verdict = expected_verdict

    return {
        "outcome": outcome,
        "verdict": verdict,
        "reason": _clean(data.get("reason"), 160),
        "evidence_comment_id": evidence_id,
        "confidence": round(confidence, 2),
    }


async def generate_ai_review_suggestion(
    *,
    title: str,
    description: str,
    resolution_summary: str,
    comments: Iterable[dict[str, Any]],
    target_comment_id: str | int,
) -> dict[str, Any]:
    """调用 backend LLM 生成审核建议；LLM 异常向上抛 LLMError。"""
    comments = list(comments)
    names = {str(c[k]) for c in comments for k in ("author", "created_by")
             if c.get(k) and c[k] != "U老师"}
    prompt = build_review_ai_prompt(
        title=redact(title, names),
        description=redact(description, names),
        resolution_summary=redact(resolution_summary, names),
        comments=[{**c, "author": "U老师" if c.get("is_teacher") else "参与者",
                   "content": redact(c.get("content"), names)} for c in comments],
        target_comment_id=target_comment_id,
    )
    client = get_llm_client()
    raw = await client.complete(
        prompt=prompt, system_prompt=_SYSTEM_PROMPT, max_tokens=500,
        temperature=0.0, thinking=False,
    )
    valid_ids = {str(c["id"]) for c in comments if not c.get("is_teacher")
                 and c.get("created_by") != "U老师" and str(c["id"]) != str(target_comment_id)}
    result = parse_ai_review_suggestion(raw, valid_ids)
    result["model"] = getattr(client, "model", "") or ""
    return result

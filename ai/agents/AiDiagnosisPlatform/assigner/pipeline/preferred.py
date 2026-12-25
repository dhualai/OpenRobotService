"""提单人指定的识别、姓名匹配和同名仲裁，以及重派时已确认人选的直派。"""

import json
import random
import re
from typing import Dict, List, Optional, Tuple

from ai.agents.AiDiagnosisPlatform.assigner.schemas import AssignmentResult, EngineerProfile, TicketContext
from ai.core.logging import get_logger

logger = get_logger("ASSIGNER")
_COLLISION_DEFAULT = "同名评估失败，已按默认选择"

# 捕获到 ] / 空白 / 冒号 / 句末标点为止；顿号逗号留在组内再拆
_PREFERRED_STRONG_RE = re.compile(
    r"指定(?:处理人|人|人员)[:：]\s*"
    r"([^\]\s:：）)】。．.!！?？…]{2,40})"
)
# 建议由罗昊处理 / 建议让张三跟进：人名后须有动作词，避免「罗昊处理」整段当姓名
# 建议交给王五：交给/派给后可直接跟人名
_PREFERRED_SUGGEST_RE = re.compile(
    r"建议(?:由|让|请)\s*([\u4e00-\u9fff]{2,4})"
    r"(?:来)?(?:负责|处理一下|处理|跟进|接手|对接|看一下|看下)"
    r"|建议(?:交给|安排给|派给|转给)\s*([\u4e00-\u9fff]{2,4})"
)
# 罗昊才是负责这个的 / 应该是张三负责 / 是李四负责的
# 「应该由王五来负责」里人名用非贪婪，避免把「来」吞进姓名
_PREFERRED_OWNER_RE = re.compile(
    r"([\u4e00-\u9fff]{2,4})才是负责"
    r"|应该(?:是|由)\s*([\u4e00-\u9fff]{2,4}?)(?:来)?负责"
    r"|(?:其实|本来|明明)?是\s*([\u4e00-\u9fff]{2,4})负责的"
)
# 动作词 + 2~4 中文人名；或 人名 + 归属/处理词；或「建议由/让…某人」
_PREFERRED_INTENT_RE = re.compile(
    r"(?:给|让|转给|派给|找|安排给|提给|请|交由|交予)?"
    r"[\u4e00-\u9fff]{2,4}"
    r"(?:负责|比较熟|熟悉|来搞|来处理|处理|看下|看一下|有空|跟进|接手|对接|处理一下|来跟进)"
    r"|(?:给|让|转给|派给|找|安排给|提给|请|交由|交予)"
    r"[\u4e00-\u9fff]{2,4}"
    r"|建议(?:由|让|请|交给|安排给|派给|转给)\s*[\u4e00-\u9fff]{2,4}"
    r"|[\u4e00-\u9fff]{2,4}才是负责"
    r"|应该(?:是|由)\s*[\u4e00-\u9fff]{2,4}(?:来)?负责"
    r"|是\s*[\u4e00-\u9fff]{2,4}负责的"
)


def _missing_count(eng: EngineerProfile) -> int:
    return len(eng.missing_fields())


def _step0_winner_profile(
    eng: "EngineerProfile",
    collision_random: bool = False,
    specified_name: Optional[str] = None,
    specified_multi: bool = False,
) -> Dict:
    """Step0 落库画像：缺项进 missing；同名随机选中再打 collision_random，供 tip 提醒补画像。

    拼音命中时把用户原文（如「加双」）写入 specified_name，和工程师名（如「贾爽」）对照。
    强信号里写了多个人时打 specified_multi；按顺序派上第一个找得到的人。
    """
    prof = eng.dispatch_profile()
    if collision_random:
        prof["collision_random"] = True
    if specified_multi:
        prof["specified_multi"] = True
    query = (specified_name or "").strip()
    if query and query != (eng.name or "").strip():
        prof["specified_name"] = query
    return prof


def assign_confirmed(
    pref_id: str,
    ltag: str,
) -> Optional[AssignmentResult]:
    """连续两次同一倾向人 → 无条件直派（全量 users，不问画像全不全）。

    重派名单来自用户表，pref_id 产品上必然存在；返回 None 仅表示查库/组装异常。
    """
    try:
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import (
            _fetch_from_users_table,
        )
        rows = _fetch_from_users_table()
    except Exception as e:
        logger.error(f"{ltag} 倾向人连续确认查库失败: {e}")
        return None
    hit = next((r for r in (rows or []) if (r.get("id") or "") == pref_id), None)
    if not hit:
        logger.error(
            f"{ltag} 倾向人 {pref_id} 在用户表未命中（违背重派选人来自用户表的约定）"
        )
        return None
    stubs = _everyone_stubs([hit])
    if not stubs:
        logger.error(f"{ltag} 倾向人 {pref_id} 用户行无法组装 EngineerProfile")
        return None
    winner = stubs[0]
    missing = winner.missing_fields()
    selected = winner.name if winner.name != winner.id else "同一位处理人"
    logger.info(
        f"{ltag} 倾向人连续两次确认 → 无条件直派 {winner.name}({winner.id})"
        f"{'[画像不完整]' if missing else ''}"
    )
    return AssignmentResult(
        engineer_id=winner.id,
        engineer_name=winner.name,
        confidence_score=0.95,
        reasoning=f"你连续两次选择了{selected}，本次已按你的选择派单。",
        decision_type="auto",
        preferred_id=winner.id,
        matched_pref=True,
        profile=_step0_winner_profile(winner, collision_random=False),
    )


def _loads_llm_json(raw: Optional[str]) -> Optional[dict]:
    """解析 Step0 LLM 输出。中文引号、第一段扁平 JSON 都能认。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = (
        raw.replace("\u201c", '"').replace("\u201d", '"')
        .replace("\u2018", "'").replace("\u2019", "'")
    )
    m = re.search(r"\{[^{}]*\}", txt)
    if not m:
        m = re.search(r"\{.*\}", txt, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None

# 人名两侧常见句读/括号，抽取后剥掉，避免「罗昊。」走拼音兜底
_PREFERRED_NAME_EDGE_RE = re.compile(
    r"^[\s\.。．!！?？…~～、，,；;:：\-—_【\[（(「『]+"
    r"|[\s\.。．!！?？…~～、，,；;:：\-—_】\]）)」』]+$"
)


def _clean_preferred_name(name: str) -> str:
    """去掉人名首尾空白与句读标点。"""
    s = (name or "").strip()
    while s:
        n = _PREFERRED_NAME_EDGE_RE.sub("", s)
        if n == s:
            break
        s = n.strip()
    return s


def _split_preferred_names(raw: str) -> List[str]:
    """把「张三、李四」拆成多个人名；每人仍按 2～6 字。"""
    parts = [
        _clean_preferred_name(p)
        for p in re.split(r"[、，,；;]+", raw or "")
        if p.strip()
    ]
    return [p for p in parts if 2 <= len(p) <= 6]


def _parse_strong_preferred_names(text: str) -> List[str]:
    """强信号抽出全部人名，按书写顺序。无人则空列表。

    覆盖：
    - 指定处理人/人/人员：XXX（可多人顿号分隔）
    - 建议由/让/请/交给…XXX（处理）——口语指定，不调 LLM
    - XXX才是负责… / 应该是XXX负责——重新派单备注常见
    """
    if not text:
        return []
    m = _PREFERRED_STRONG_RE.search(text)
    if m:
        names = _split_preferred_names(m.group(1))
        if names:
            return names

    sm = _PREFERRED_SUGGEST_RE.search(text)
    if sm:
        name = _finalize_preferred_name(
            sm.group(1) or sm.group(2) or "",
        )
        if name:
            return [name]

    om = _PREFERRED_OWNER_RE.search(text)
    if not om:
        return []
    name = _finalize_preferred_name(
        om.group(1) or om.group(2) or om.group(3) or "",
    )
    return [name] if name else []


def _finalize_preferred_name(raw: str) -> str:
    """清洗人名；剥掉误吞的动作词尾。空或不在 2～6 字则返回空串。"""
    name = _clean_preferred_name(raw or "")
    name = re.sub(
        r"(?:来)?(?:负责|处理一下|处理|跟进|接手|对接|看一下|看下)$",
        "",
        name,
    )
    name = _clean_preferred_name(name)
    return name if 2 <= len(name) <= 6 else ""


async def detect_preferred_assignee(
    ticket: TicketContext, engineers: List[EngineerProfile], dialogue=None,
) -> Tuple[Optional[AssignmentResult], Optional[str]]:
    """先按明确指定的顺序匹配。没有明确名单时才让模型识别自由文本。"""
    text = f"标题: {ticket.title or ''}\n描述: {ticket.problem_description or ''}"
    names = _parse_strong_preferred_names(text)
    if not names:
        if not _maybe_has_preferred(text):
            return None, None
        name = await _weak_preferred_name(ticket, dialogue)
        if not name:
            return None, None
        names = [name]

    active_rows = None
    lookup_failed = False
    for name in names:
        matches = _match_engineer_names(name, engineers)
        pinyin_hit = False
        if not matches:
            if not lookup_failed and active_rows is None:
                active_rows = _load_active_rows()
                lookup_failed = active_rows is None
            if lookup_failed:
                # 无法排除池外同名人，本次只允许准入池精确命中。
                continue
            matches, pinyin_hit = _match_after_pool_miss(name, engineers, active_rows)
        if not matches:
            continue

        winner, llm_reason, random_pick = await _pick_collision(ticket, name, matches, dialogue)
        if pinyin_hit:
            reason = f"未找到姓名为“{name}”的在职人员，按读音匹配到{winner.name}，请核对人选。"
        elif len(names) > 1:
            reason = f"提单人指定了多人，{winner.name}是名单中第一位匹配的人员。"
        else:
            reason = f"提单人在工单中指定由{winner.name}处理。"
        if random_pick:
            reason += "有多位同名或同音人员，暂时无法区分，已随机选择一位，请核对。"
        elif llm_reason == _COLLISION_DEFAULT:
            reason += "暂时无法区分同名人员，已选择名单中的第一位，请核对。"
        logger.info(f"[派单:{ticket.id}] Step0 指定名单={names!r} 匹配人数={len(matches)} {reason}")
        return AssignmentResult(
            engineer_id=winner.id, engineer_name=winner.name,
            confidence_score=0.85 if pinyin_hit else 0.95,
            reasoning=reason, decision_type="auto",
            name_collision=len(matches) > 1, pinyin_match=pinyin_hit,
            preferred_id=winner.id, matched_pref=True,
            profile=_step0_winner_profile(
                winner, random_pick, specified_name=name, specified_multi=len(names) > 1,
            ),
        ), None
    return None, names[0]


async def _weak_preferred_name(ticket: TicketContext, dialogue) -> Optional[str]:
    from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_weak
    prompt = build_weak(ticket)

    try:
        from ai.core import get_llm_client
        llm = await get_llm_client()
        if dialogue is not None:
            response = await dialogue.complete(llm, prompt, max_tokens=250, temperature=0.1)
        else:
            response = await llm.complete(prompt, max_tokens=250, temperature=0.1)
    except Exception as e:
        logger.warning(f"[派单:{ticket.id}] Step0 LLM 识别失败: {e}")
        return None

    data = _loads_llm_json(response)
    if not data:
        logger.debug(f"[派单:{ticket.id}] Step0 无 JSON，raw: {(response or '')[:150]}")
        return None

    if data.get("has_preference"):
        return (data.get("preferred_name") or "").strip() or None
    return None


def _maybe_has_preferred(text: str) -> bool:
    """轻量预判：文本是否疑似包含"指定某人处理"的意图。

    命中规则才需要 LLM 进一步识别，否则直接跳过（省一次 LLM 调用）。
    只做粗粒度过滤，允许误报（多调一次 LLM），但避免漏报主要场景。
    """
    if not text:
        return False
    return bool(_PREFERRED_INTENT_RE.search(text))


def _match_engineer_names(
    name: str, engineers: List[EngineerProfile],
) -> List[EngineerProfile]:
    """只匹配完整姓名，避免张三命中张三丰。"""
    return [e for e in engineers if e.name == name] if name and engineers else []


def _to_pinyin(name: str) -> str:
    """中文姓名 → 全拼小写（多音字取常用读音，去掉声调；非中文原样保留）。

    仅供拼音兜底匹配用；pypinyin 不可用或转换失败时返回空串（上层自然降级）。
    """
    if not name:
        return ""
    # 输入本身已是拼音（如 zhangsan，不含中文字符）→ 原样小写返回，不再过 pypinyin
    if not any('\u4e00' <= ch <= '\u9fff' for ch in name):
        return name.lower()
    try:
        from pypinyin import pinyin, Style
        parts = pinyin(name, style=Style.NORMAL, errors="ignore")
        return "".join(p[0] for p in parts if p)
    except Exception:
        return ""


def _everyone_stubs(rows: list) -> List[EngineerProfile]:
    stubs: List[EngineerProfile] = []
    for r in rows or []:
        if not r or not r.get("id"):
            continue
        mods = r.get("responsibility_modules") or {}
        if not isinstance(mods, dict):
            mods = {}
        jl = r.get("job_level")
        stubs.append(EngineerProfile(
            id=r["id"],
            name=(r.get("name") or "").strip() or r["id"],
            department=(r.get("department") or "").strip() or None,
            job_level=jl if jl else 0,
            responsibility_modules=mods,
            duty_text=r.get("duty_text"),
        ))
    return stubs


def _load_active_rows() -> Optional[list]:
    try:
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import _fetch_from_users_table
        return _fetch_from_users_table() or []
    except Exception as e:
        logger.warning(f"[派单] Step0 全量兜底匹配加载用户失败: {e}")
        return None


def _match_after_pool_miss(
    name: str, engineers: List[EngineerProfile], rows: list,
) -> Tuple[List[EngineerProfile], bool]:
    """池外精确姓名优先于同音人。返回候选和是否拼音命中。"""
    exact = [r for r in rows if (r.get("name") or "").strip() == name]
    if exact:
        return _everyone_stubs(exact), False
    name_py = _to_pinyin(name)
    if not name_py:
        return [], False
    matches = [e for e in engineers if _to_pinyin(e.name) == name_py]
    if matches:
        return matches, True
    hits = [r for r in rows if _to_pinyin((r.get("name") or "").strip()) == name_py]
    return _everyone_stubs(hits), True


async def _pick_collision(
    ticket: TicketContext, pref_name: str, matches: List[EngineerProfile],
    dialogue=None,
) -> tuple:
    """二次派单感知增强（M5/D6b）：同名多人抉择。

    准入池与全员兜底都只让画像缺项最少的一档参与仲裁，同档保留原顺序。
    该档仅一人 → 直接取；多人 → 单轮 LLM；分辨不出 / id 不在档内 → 在该档随机；
    LLM 失败 → 该档第一个。异常安全：任何失败都回退到 pool[0]。
    返回 (winner, llm_reason, collision_random)。
    """
    if not matches:
        return None, "", False
    if len(matches) == 1:
        return matches[0], "", False

    ranked = [(_missing_count(e), e) for e in matches]
    best = min(count for count, _ in ranked)
    pool = [e for count, e in ranked if count == best]
    if len(pool) == 1:
        return pool[0], "", False

    try:
        from ai.core import get_llm_client
        llm = await get_llm_client()
        from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import build_collision
        prompt = build_collision(ticket, pool)
        if dialogue is not None:
            resp = await dialogue.complete(llm, prompt, max_tokens=200, temperature=0.1)
        else:
            resp = await llm.complete(prompt, max_tokens=200, temperature=0.1)
        data = _loads_llm_json(resp)
        if data:
            # prompt 约定无法区分时输出 can_determine:false
            if data.get("can_determine") is False:
                logger.info(
                    f"[派单:{ticket.id}] 同名 '{pref_name}' LLM 无法区分，随机选择一个"
                )
                return random.choice(pool), "同名无法区分，随机选择", True
            sel = data.get("selected_id") or ""
            reason = (data.get("reason") or "").strip()
            selected = next((e for e in pool if e.id == sel), None)
            if selected is not None:
                return selected, reason, False
            logger.info(
                f"[派单:{ticket.id}] 同名 '{pref_name}' LLM 返回 id 不在最完整档({sel})，随机选择"
            )
            return random.choice(pool), "同名未能区分，随机选择", True
    except Exception as e:
        logger.warning(f"[派单:{ticket.id}] 同名 '{pref_name}' 单轮 LLM 抉择失败，兜底取第一个: {e}")
    return pool[0], _COLLISION_DEFAULT, False

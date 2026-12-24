"""派单说明话术：列表 / 对话气泡 / 详情同一出口 `build_redispatch_tip`。

未派到倾向人用完整详情模板（原因 + 下一步）；Step0 短句仍走本函数其它分支。
可选 AI 润色仅 `build_redispatch_tip_detail`（默认关）。
"""
from typing import List, Optional

from app.core.config import settings

PROFILE_MISSING_LABEL = {
    "department": "部门",
    "job_level": "职级",
}


def profile_missing_fields(department, job_level) -> List[str]:
    """与双树准入一致，旧单树模块不参与完整度判断。"""
    missing = []
    if not (department or "").strip():
        missing.append("department")
    if not job_level:
        missing.append("job_level")
    return missing


def snapshot_missing_fields(snapshot: dict) -> List[str]:
    """兼容旧派单快照，不修改落库内容。"""
    fields = snapshot.get("missing") or []
    if not isinstance(fields, (list, tuple)):
        fields = []
    # 部分老快照只有 missing，没记录实际值时不推测缺项。
    dept_key = "department" if "department" in snapshot else "dept"
    if dept_key in snapshot and "job_level" in snapshot:
        return profile_missing_fields(snapshot[dept_key], snapshot["job_level"])
    return [k for k in PROFILE_MISSING_LABEL if k in fields]


YAORENBA_FIELD_ENTRY_TIP = (
    "工单目前挂在摇人吧服务号，但描述更像现场车辆、地图或任务问题。"
    "建议之后提单改选真实对应的项目——平台与 AGV 现场的负责工程师不同，否则派单容易不准；"
    "也可请当前接单人转派。"
)

# 接单人视角：说明候选池来自平台，现场问题容易派不准，建议转派
YAORENBA_FIELD_ENTRY_ASSIGNEE_TIP = (
    "本单内容更像现场车辆、地图或任务问题，并不属于摇人吧服务平台本身。"
    "当前是按服务平台候选选出的接单人，容易不准确，建议转派给对应项目同事。"
)


def yaorenba_assignee_tip(prof: Optional[dict]) -> Optional[str]:
    """接单人专用：摇人吧挂现场内容时的提醒。"""
    if not isinstance(prof, dict) or not prof.get("yaorenba_field_entry"):
        return None
    return YAORENBA_FIELD_ENTRY_ASSIGNEE_TIP


def clean_reasoning_for_display(reasoning_raw, log, user_map) -> str:
    """把派单理由里的 users.id 换成姓名，给提单人 tip / 接单人·提单人「派单原因」共用。"""
    if not isinstance(reasoning_raw, str) or not reasoning_raw.strip():
        return reasoning_raw if isinstance(reasoning_raw, str) else ""
    txt = reasoning_raw
    for _cand in (getattr(log, "candidates", None) or []):
        if isinstance(_cand, dict):
            _cid = _cand.get("engineer_id")
            _cname = _cand.get("name") or (user_map or {}).get(_cid, _cid)
            if _cid and _cname:
                txt = txt.replace(f"ID:{_cid}", _cname)
                txt = txt.replace(f"({_cid})", f"({_cname})")
                txt = txt.replace(f"（{_cid}）", f"（{_cname}）")
                txt = txt.replace(_cid, _cname)
    for _cid, _cname in (user_map or {}).items():
        if _cname and _cid and isinstance(_cid, str) and _cid in txt:
            txt = txt.replace(_cid, _cname)
    return txt


def _pref_missing_zh(log) -> List[str]:
    preferred_id = getattr(log, "preferred_id", None)
    out: List[str] = []
    for cand in (getattr(log, "candidates", None) or []):
        if not isinstance(cand, dict) or cand.get("engineer_id") != preferred_id:
            continue
        for f in snapshot_missing_fields(cand):
            zh = PROFILE_MISSING_LABEL[f]
            if zh not in out:
                out.append(zh)
        break
    return out


def format_unmatched_preferred_tip(
    pref_name: str,
    assigned_name: str,
    reasoning: str = "",
    pref_missing_zh: Optional[List[str]] = None,
) -> str:
    """重派未派到倾向人：详情模板（列表 / 气泡 / 详情同一句）。"""
    pref_missing_zh = pref_missing_zh or []
    missing_txt = "、".join(pref_missing_zh) if pref_missing_zh else ""
    if pref_missing_zh:
        guide = (
            f"您倾向的【{pref_name}】画像不完整（缺：{missing_txt}），"
            "暂不足以直接指派，可补充画像后重新派单。"
        )
    else:
        guide = f"如需【{pref_name}】接单，可 @ 接单人 转派或重新派单。"
    reason_txt = f"，原因：{reasoning.strip()}" if (reasoning or "").strip() else ""
    return (
        f"很抱歉，未派给您指定的【{pref_name}】；"
        f"已优先改派给【{assigned_name}】处理{reason_txt}。"
        f"{guide}"
    )


def step0_blocks_redispatch(first_log) -> Optional[str]:
    """首轮已由 Step0 派上指定人 → 返回 assigned_id（拦截重派）。

    看第一轮日志，不看最新一轮（重派后 preferred_id 会变成表单倾向人）。
    不看 profile.specified_name：拼音命中也会写入对照原文，人已经派上了。
    找不到指定人走了智能派单：matched_pref 不是 True → 放行。
    """
    if first_log is None:
        return None
    if not getattr(first_log, "matched_pref", False):
        return None
    pref = getattr(first_log, "preferred_id", None)
    assigned = getattr(first_log, "assigned_id", None) or None
    if not pref:
        return None
    if assigned and pref != assigned:
        return None
    return assigned or pref


def _append_yaorenba_field_tip(tip: Optional[str], prof: dict) -> Optional[str]:
    """现场内容挂在摇人吧上时，提醒跟在已有说明后面，不盖掉前面的句子。"""
    if not prof.get("yaorenba_field_entry"):
        return tip
    if not tip:
        return YAORENBA_FIELD_ENTRY_TIP
    return f"{tip}；{YAORENBA_FIELD_ENTRY_TIP}"


def build_redispatch_tip(log, user_map) -> Optional[str]:
    """派单结果提醒的唯一出口（列表 / 气泡 / 详情 tip_detail）。

    数据源：task_dispatch_log 结构化字段（preferred_id / pinyin_match /
    name_collision / profile.missing / profile.specified_name /
    profile.specified_multi / candidates / reasoning）。
    """
    if log is None:
        return None
    assigned_name = user_map.get(log.assigned_id, log.assigned_id)
    preferred_id = log.preferred_id
    preferred_name = user_map.get(preferred_id, preferred_id) if preferred_id else None
    prof = log.profile if isinstance(getattr(log, "profile", None), dict) else {}
    specified_name = (prof.get("specified_name") or "").strip()

    # Step7 无人可派：不编接单人，但要让提单人看到失败说明（优先于其它分支）
    if prof.get("unassignable"):
        return _append_yaorenba_field_tip(
            "暂时无法派单：项目未配置对接人和项目经理，工单还没有接单人。"
            "配置后系统会继续尝试。",
            prof,
        )

    # Step0 指定人找不到：没有 users.id，只记下指定名。
    # 智能派单有门槛，只有画像完整的人能进候选池，不会派到画像不全的人。
    if specified_name and not preferred_id:
        return _append_yaorenba_field_tip(
            f"没找到您指定的【{specified_name}】，已按智能派单处理",
            prof,
        )

    # 倾向人画像不完整：首次护栏不准入智能派单，提醒可再次重派同一人
    if (
        preferred_id
        and log.assigned_id
        and preferred_id != log.assigned_id
        and prof.get("pref_incomplete_first_guard")
    ):
        return _append_yaorenba_field_tip(
            f"倾向处理人【{preferred_name or preferred_id}】画像不完整，"
            "系统保护首次将不纳入智能派单；"
            f"已按智能派单改派给【{assigned_name}】。"
            "如真实需要指派请再次发起重新派单。",
            prof,
        )

    # 重派未派到倾向人：详情模板，不再用「暂未采纳」短句
    if preferred_id and log.assigned_id and preferred_id != log.assigned_id:
        return _append_yaorenba_field_tip(
            format_unmatched_preferred_tip(
                preferred_name or preferred_id,
                assigned_name,
                reasoning=clean_reasoning_for_display(
                    getattr(log, "reasoning", None) or "", log, user_map,
                ),
                pref_missing_zh=_pref_missing_zh(log),
            ),
            prof,
        )

    parts = []
    if prof.get("specified_multi"):
        parts.append("工单暂时只允许分配一个处理人")
    pinyin_hit = getattr(log, "pinyin_match", False)
    if pinyin_hit and not prof.get("specified_multi"):
        if specified_name and specified_name != assigned_name:
            parts.append(
                f"系统找到的是【{assigned_name}】没有您指定的【{specified_name}】，"
                "有可能不准确"
            )
        else:
            parts.append(f"系统找到的是【{assigned_name}】，有可能不准确")
    collision = getattr(log, "name_collision", False)
    # 多人与同名都要提醒；无多人时拼音仍优先于同名（与旧口径一致）
    if collision and (prof.get("specified_multi") or not pinyin_hit):
        if prof.get("collision_random"):
            parts.append(f"指派人存在同名，已随机选择【{assigned_name}】")
        else:
            parts.append(f"指派人存在同名，已按评估选择【{assigned_name}】")
    tip = "；".join(parts) if parts else None

    # 画像不完整（可叠加）。已有主句时不写「您指定的」，避免和拼音对照句打架
    missing = snapshot_missing_fields(prof or {})
    if missing:
        if tip:
            suffix = "接单人画像不完整。"
        elif preferred_id and preferred_id == log.assigned_id:
            suffix = "您指定的接单人画像不完整。"
        else:
            suffix = "该接单人画像不完整，待补充"
        tip = (f"{tip}；{suffix}") if tip else suffix
    if prof.get("no_dept_profile"):
        suffix = "没有部门画像，请到后台补充部门职责"
        tip = (f"{tip}；{suffix}") if tip else suffix
    return _append_yaorenba_field_tip(tip, prof)


async def build_redispatch_tip_detail(
    pref_name: str,
    assigned_name: str,
    reasoning: str = "",
    pref_missing_zh: Optional[List[str]] = None,
) -> str:
    """未派到倾向人的详情模板；仅当 REDISPATCH_TIP_AI_POLISH=True 时润色。

    主展示出口是 `build_redispatch_tip`（默认不润色，与列表一致）。
    """
    pref_missing_zh = pref_missing_zh or []
    missing_txt = "、".join(pref_missing_zh) if pref_missing_zh else ""
    template = format_unmatched_preferred_tip(
        pref_name, assigned_name, reasoning=reasoning, pref_missing_zh=pref_missing_zh,
    )
    try:
        if getattr(settings, "REDISPATCH_TIP_AI_POLISH", False):
            from app.modules.call.services.model_service import ModelService

            prompt = (
                "下面是一段给工单提单人的「派单结果说明」。请把它润色成更自然、有温度、简洁的中文话术，"
                "保留以下要点：1) 未派到提单人指定的处理人并致歉；2) 说明实际改派给了谁；"
                f"3) 若倾向人画像不完整({missing_txt or '无'})则引导先补画像，否则引导可 @ 接单人转派或重新派单。\n"
                "要求：口语化但专业、言简意赅、**尽可能简洁精炼（能一句话说清就不多写）**，"
                "不写编造的额外信息、不要用 Markdown、不要出现散列 id。\n"
                f"原始模板：\n{template}"
            )
            polished = await ModelService.generate_answer(
                prompt,
                system_prompt="你是工单系统的亲和客服助手，负责把派单结果转述给提单人，语气温和、简洁、可信。",
            )
            if isinstance(polished, str) and polished.strip():
                return polished.strip().strip('"\u201c\u201d') or template
    except Exception:
        pass
    return template

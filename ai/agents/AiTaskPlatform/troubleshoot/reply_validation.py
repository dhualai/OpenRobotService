"""讨论规划与现场引用共用的文案校验。只返回可发布文本，不决定取证资格。"""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple


class Draft(NamedTuple):
    message: str | None = None
    check: str | None = None
    insight: str | None = None
    branches: str | None = None
    comparison_only: bool = False


_QUOTES = str.maketrans("", "", "“”「」『』‘’\"'")
_READ = r"(?:核对|查看|检查|对照|比对|比较|查阅|查找|查询|追踪|对齐|查|追)"


def _content(value, limit):
    """所有字段共用的敏感信息、伪造取证、权限和命令边界。"""
    from ai.agents.AiTaskPlatform.server_pull.redact import redact_text
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > limit or not value.isprintable():
        return None
    # 只对安全检查归一化。引号不授予引用资格，证据仍须按原始字符范围复核。
    original = value
    value = unicodedata.normalize("NFKC", value).translate(_QUOTES)
    if not value.strip() or re.search(
        r"[\x60@<>\\\[\]]|://|(?:日志|截图|附件|记录|原文)(?:中|里)?(?:显示|表明|证实|可见|如下|为:)|"
        r"(?:我|我们|本轮)(?:已经|已)?(?:查到|看到|核实|检索到|读取)", value
    ):
        return None
    # 自然语言建议不能索取访问权限或整份未脱敏材料。
    if re.search(r"(?:上传|提供|发送|补充)[^。，；\n]*(?:完整|原始|原文)|开放[^。，；\n]*(?:环境|权限|访问)", value):
        return None
    if re.search(r"密码|口令|密钥|凭据|令牌|我已|已确认|根因是|确认是(?!否)|"
                 r"改为|改成|设为|设置为|调为|置空|执行命令|"
                 r"\b(?:sudo|curl|powershell|delete|drop|truncate|restart|password|token)\b", value, re.I):
        return None
    return None if any(redact_text(s)[1] for s in {value, original}) else value


_CHANGE = r"重启(?!前|后)|新建(?![^ ]{1,12}时)|删除|清空|停用|重置|重发|修改|更改|部署"


def _instruction(value, actions, *, internal=False):
    # 内部问题不会作为建议输出，允许描述事件及前后顺序。
    position = r"(?:[。,;]|先|再|后|则)" if internal else r"(?:^|[。,;]|先|再|并|后|则)"
    # 冒号后的子句重新判断操作意图，标题中的只读动词不授权其后的操作。
    request = r"(?:请(?!求)|建议|尝试)"
    if not internal:
        position += rf"|{request}[^。,;:]*:\s*(?:(?!{_READ})[^。,;:]){{0,2}}"
    return re.search(rf"(?:{position}|{request}(?:(?!{_READ})[^。,;]){{0,12}})\s*"
                 rf"(?:手动|直接|立即|重新)*(?:{actions})", value)


def _public_text(value, *, record=False, internal=False, limit=180):
    normalized = _content(value, limit)
    if not normalized:
        return None
    original, value = value.strip(), normalized
    # 记录名是独立数据，只允许在固定的对照句中引用；自由文本仍按原有操作边界检查。
    if not (record or internal) and re.search(_CHANGE, value):
        return None
    if _instruction(value, rf"关闭|切换|取消|下发|写入|执行命令|{_CHANGE}", internal=internal):
        return None
    return original


def _label(value, *, record=False):
    if isinstance(value, str) and re.fullmatch(r"[\w 、·（）().-]{2,64}", value):
        return _public_text(value, record=record)


def _question(value):
    """内部问题不要求特定句式。统一尾部标点，保持跨轮匹配稳定。"""
    if not isinstance(value, str):
        return None
    value = value.strip().rstrip("？?。").strip()
    if 2 <= len(value) <= 120:
        return _public_text(value, internal=True)


def _safe_check(value):
    if not isinstance(value, str) or not 4 <= len(value.strip()) <= 220:
        return None
    value = value.strip()
    main, *branches = re.split("[；;]", value.rstrip("。"))
    if "｜" in main:
        parts = main.split("｜")
        if len(parts) != 2 or not all(_label(p) for p in parts):
            return None
        main = f"核对{parts[0]}中的{parts[1]}"
    return _public_text("；".join([main, *branches]) + ("。" if value.endswith("。") else ""))


def _target(value):
    label = _question(value)
    return _public_text(label) if label else None


def _normalized(value):
    # 仅用于与历史问题去重，不限制公开建议的句式。
    main = re.sub(rf"^(?:请)?{_READ}", "", value)
    return re.sub(r"[\W_]+", "", main).casefold()


def _comparison(value):
    if isinstance(value, str):
        parts = [_label(s.strip(), record=True) for s in value.split("｜")]
        if len(parts) == 2 and all(parts) and parts[0] != parts[1]:
            return parts


def _reply(raw):
    """整段校验，跨行拼接也不能绕过原有安全检查。"""
    value = raw.get("reply")
    if not isinstance(value, str):
        return None
    # 仅清理协议前缀，不能改写现场标识、引文或正文中的设备编号。
    value = value.strip()
    prefix, separator, rest = value.partition(" ")
    if separator and (re.fullmatch(r"input_[1-4]", prefix)
                      or prefix == raw.get("delta") and re.fullmatch(r"M[1-4]", prefix)):
        value = rest.strip()
    if len(value) > 480:
        return None
    lines = [line.strip() for line in value.replace("\r\n", "\n").split("\n")]
    value = "\n".join(lines)
    if _public_text("".join(lines), limit=480) and all(
            _public_text(line, limit=480) for line in lines if line.strip()):
        return value


def _without_repeat(message, check):
    """只保留可独立阅读的解释，不能裁出半句操作或绕开全文校验。"""
    if not message or not check or check not in message:
        return message
    prefix = message.partition(check)[0]
    before = prefix.rstrip()
    if prefix.endswith("\n") or before.endswith(("。", "！", "？")):
        return _reply({"reply": before})
    return None


def check_request(value, *, target=None, prior=()):
    """仅恢复独立检查中的首个请求，保留新增待核项，不继承后面的推断。"""
    if not isinstance(value, str) or len(value) > 480 or not value.isprintable():
        return None
    first, end, rest = value.partition("。")
    if not end or not rest.strip() or not _reply({"reply": first + end}):
        return None
    request, separator, branches = first.partition("：")
    if not request.strip() or any(request.count(a) != request.count(b)
                                  for a, b in ("「」", "『』", "“”", "（）", "()")):
        return None
    if separator:
        # 不把普通冒号（如时间、编号）当作分支边界，也不恢复模型给出的因果定论。
        if not target or "；" not in branches or request[-1].isdigit():
            return None
        if target in prior:
            # 保留首个检查的对象清单，不继承分号后的判断或附加操作。
            main = first.partition("；")[0]
            if all(main.count(a) == main.count(b) for a, b in ("「」", "『』", "“”", "（）", "()")):
                return _reply({"reply": main + end})
            return None
        if _normalized(target) not in _normalized(request):
            request += f"。重点核实「{target}」"
    return _reply({"reply": request + end})


def supported_fields(raw, *, located=False, feedback=None):
    """工具引文只证明一处观测，不能独立证明因果或排除上游。旧计划保持原协议。"""
    if "claim" not in raw and "routes" not in raw and not raw.get("exclusions"):
        return raw
    claim = raw.get("claim")
    # exclusions 是独立的状态提议，不能授权或作废正文。
    if claim == "reported":
        # 首轮分析和咨询保留解释。跟进已有排查时，把转述和独立取证步骤分开；
        # 不能把混在转述里的新推断当作工程师的原话。
        text = raw.get("reply")
        if feedback is None or not raw.get("check") or (
                isinstance(text, str) and any(text in s for s in feedback)):
            return raw
    if located and claim == "observed":
        return raw
    # 只留下独立的核对方法，避免同一结论从检查字段或旧版回退字段再次发布。
    reply, check = raw.get("reply"), raw.get("check")
    if isinstance(reply, str) and reply.strip() and isinstance(check, str) and reply.strip() in check:
        check = None
    return {"reply": "", "check": check}


def validate_draft(raw, *, separate=False):
    """判断与检查分别按整段校验，不裁剪结论或引文。"""
    if "reply" not in raw and (not separate or "insight" in raw or "branches" in raw):
        check, branches = _legacy_proposal(raw)
        return Draft(check=check, insight=_public_text(raw.get("insight")), branches=branches)

    message = _reply(raw)
    # 新协议两段各自完整，判断不合格不影响独立的取证建议。旧协议的检查可能只是正文片段。
    check = _reply({"reply": raw.get("check")}) if separate else _public_text(raw.get("check"), limit=220)
    if message:
        if separate and check and check not in message:
            # 分段表达仍按整篇复核，禁止拼出未通过校验的跨段内容。
            joined = (message + check).replace("\n", "")
            if _public_text(joined, limit=960):
                return Draft(message + "\n" + check, check)
        return Draft(message, check if check and check in message else None)
    if (separate and check) or raw.get("reply") == "":
        return Draft(check, check)

    # 操作相关措辞可能仅描述现场事件。舍弃整段推断，独立核验只读检查。
    # 敏感、伪造、跨行拼接或格式异常的正文不走降级路径。
    content = _content(raw.get("reply"), 480)
    if not content or _instruction(content, _CHANGE):
        return Draft()
    if check:
        return Draft(check, check)
    # 操作名只能出现在经过标签校验的对照项里，不把自由文本当作指令。
    if _content(raw.get("check"), 220) and (pair := _comparison(raw.get("comparison"))):
        check = _compare_records(pair)
        return Draft(check, check, comparison_only=True)
    return Draft()


def _compare_records(parts):
    return f"请按同一对象和时间范围对照「{parts[0]}」与「{parts[1]}」，核对两侧的差异。"


def _legacy_proposal(raw):
    if "insight" in raw or "comparison" in raw:
        check = _public_text(raw.get("check"))
        if not check and (parts := _comparison(raw.get("comparison"))):
            check = _compare_records(parts)
            if raw.get("check"):
                return check, None
    else:
        check = _safe_check(raw.get("check"))
    branches = _public_text(raw.get("branches"))
    if check and branches and branches not in check:
        return check.rstrip("。；") + "；" + branches, branches
    return check, None

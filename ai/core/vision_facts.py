"""VLM 看图输出的结构化字段解析（Vision 2.0「抽取字段参与检索」）。

VLM 按【画面类型】/【字段】输出受约束判读；这里把【字段】逐行解析成
key→value，并拼成检索词，让截图里的错误码、区域名、车辆号、车型等
直接参与知识库检索（此前只靠转述文本间接带进去）。

纯函数、无 IO：上传链路写入 facts，诊断检索侧读取并拼检索词。
"""
from __future__ import annotations

import re
from typing import Dict, List

_PLACEHOLDER_EXACT = {
    "", "未显示", "未知", "无", "暂无", "没有", "模糊", "不可见",
    "n/a", "none", "null", "-", "—", "/",
}

# 整个输出里可能有多个【字段】段（多图），逐个解析后合并
_FIELD_SECTION_RE = re.compile(r"【字段】(.*?)(?=【[^】]{1,12}】|\Z)", re.S)
_SCREEN_TYPE_RE = re.compile(r"【画面类型】\s*([^\n]+)")
# - 地图/区域名：单元13  /  1. 错误码：E813  /  • 车型：XQE-169
_FIELD_LINE_RE = re.compile(
    r"^\s*(?:[-*•·]|\d+[.、)）])?\s*\**([^：:\n]{1,28}?)\**\s*[：:]\s*(.+?)\s*$"
)

# 检索词只收有区分度的值；「是/否/有/无/正常」这类布尔/泛化值对检索无帮助
_GENERIC_VALUES = {
    "是", "否", "有", "无", "正常", "异常", "未知", "未显示", "模糊",
    "可见", "不可见", "在线", "离线", "空闲", "忙碌",
}
_MAX_TERM_LEN = 40
_MAX_QUERY_LEN = 140


def _strip_md(s: str) -> str:
    # 只去强调/行内代码标记；下划线在标识符里（如 单元13_业务区域_1）必须保留
    return re.sub(r"[*`]", "", s or "").strip()


def _is_placeholder(val: str) -> bool:
    v = _strip_md(val).strip("。；;，, ")
    if not v:
        return True
    if v.lower() in _PLACEHOLDER_EXACT:
        return True
    # 「（模糊）」「(模糊)」「未显示（被弹窗遮挡）」等
    core = re.sub(r"[（(][^）)]*[）)]", "", v).strip()
    if not core or core.lower() in _PLACEHOLDER_EXACT:
        return True
    if any(p in core for p in ("未显示", "看不清", "不可辨", "无法辨认", "（模糊）", "模糊")):
        return True
    return False


def _clean_field_value(val: str) -> str:
    v = _strip_md(val).strip()
    v = v.strip("，,；;。")
    if _is_placeholder(v):
        return ""
    # 「XQE-1（可见标识）」→「XQE-1」：括号内多为 VLM 的限定/说明，不进检索词
    core = re.sub(r"[（(][^）)]*[）)]", "", v).strip("，,；;。 ")
    if core and core not in _GENERIC_VALUES:
        return core[:_MAX_TERM_LEN]
    return ""


def parse_vision_output(text: str) -> Dict[str, object]:
    """解析 VLM 输出，返回 {screen_type, fields, raw_fields}。

    - screen_type: 【画面类型】后第一个非空片段（可能带斜杠枚举，只取第一个）
    - fields: 清洗后的可检索字段（占位/模糊/泛化值已剔除），同名 key 去重合并
    - raw_fields: 未过滤值的原始解析结果（供排查/测试）
    """
    raw = text or ""
    screen_type = ""
    m = _SCREEN_TYPE_RE.search(raw)
    if m:
        st = _strip_md(m.group(1)).strip()
        # 有的模型会输出「调度界面-地图编辑（推理：…）」；只取类型本身
        st = re.sub(r"[（(].*?[）)]", "", st).strip()
        st = st.split("：")[0].split(":")[0].strip()
        screen_type = st[:40]

    fields: Dict[str, str] = {}
    raw_fields: Dict[str, str] = {}
    for sec in _FIELD_SECTION_RE.finditer(raw):
        for line in sec.group(1).splitlines():
            lm = _FIELD_LINE_RE.match(line)
            if not lm:
                continue
            key = _strip_md(lm.group(1)).strip(" -•*")
            if not key or key.startswith("字段"):
                continue
            val = _strip_md(lm.group(2)).strip()
            if not val:
                continue
            raw_fields[key] = val
            clean = _clean_field_value(val)
            if not clean:
                continue
            if key in fields:
                if clean not in fields[key]:
                    fields[key] = f"{fields[key]}、{clean}"[:_MAX_TERM_LEN * 2]
            else:
                fields[key] = clean
    return {"screen_type": screen_type, "fields": fields, "raw_fields": raw_fields}


def build_image_search_query(facts: Dict[str, object]) -> str:
    """把解析结果拼成一条可检索短语（画面类型 + 字段值，去重截断）。"""
    if not isinstance(facts, dict):
        return ""
    parts: List[str] = []
    st = str(facts.get("screen_type") or "").strip()
    if st and st not in ("其他", "无"):
        parts.append(st)
    fields = facts.get("fields") or {}
    if isinstance(fields, dict):
        for _k, v in fields.items():
            val = str(v or "").strip()
            if val and val not in parts:
                parts.append(val)
    seen = set()
    uniq: List[str] = []
    for p in parts:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return " ".join(uniq)[:_MAX_QUERY_LEN].strip()


def parse_image_search_query(text: str) -> str:
    """VLM 输出原文 → 检索词（解析失败/无有效字段返回空串）。"""
    try:
        return build_image_search_query(parse_vision_output(text))
    except Exception:
        return ""


# ── 错误码字段 → 精确检索码 ──────────────────────────────────
# 只从「错误码/故障码」类字段取值，避免把「车型 XQE-169」里的 169 误当错误码。
_ERROR_CODE_KEY_HINTS = ("错误码", "故障码", "报错码", "error code", "error_code", "errcode")


def extract_image_error_codes(facts: Dict[str, object]) -> List[str]:
    """从 VLM 字段里取错误码（仅限错误码/故障码字段；纯数字 3~5 位或带前缀如 E813）。"""
    if not isinstance(facts, dict):
        return []
    fields = facts.get("fields") or {}
    if not isinstance(fields, dict):
        return []
    codes: List[str] = []
    for k, v in fields.items():
        kl = str(k or "").lower()
        if not any(h in kl for h in _ERROR_CODE_KEY_HINTS):
            continue
        for m in re.findall(r"(?<![A-Za-z\d])(\d{3,5})(?!\d)", str(v or "")):
            if m not in codes:
                codes.append(m)
        # 型号前缀写法（E813 等）：错误码字段语境下取尾部数字
        for m in re.findall(r"[A-Za-z]\s*[-_]?\s*(\d{3,5})(?!\d)", str(v or "")):
            if m not in codes:
                codes.append(m)
    return codes

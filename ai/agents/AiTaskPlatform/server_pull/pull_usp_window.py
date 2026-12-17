"""将 USP 日志窗口和历史车态结果整理成可读摘要。"""
from __future__ import annotations

import json
from typing import Any, Dict, List


def _fmt_mb(n: int) -> str:
    return f"{n / 1048576:.1f}MB" if n >= 1048576 else f"{n / 1024:.0f}KB"


def window_notes(res: Dict[str, Any]) -> List[str]:
    """窗口结果的注意事项（截断 / 未读 / 归档 / 命中为 0 ...）。人读摘要与取证能力共用，口径只此一份。"""
    notes: List[str] = []
    if res.get("missing_sources"):
        notes.append(f"- 窗口内没有对应日志文件的来源：{', '.join(res['missing_sources'])}")
    for h in res.get("archive_hints") or []:
        lines_hint = (f"- ⚠️ 来源 `{h.get('source')}`：窗口早于在线日志保留期（或在线无文件），数据可能在归档 "
                      f"`{h.get('archive')}`（{h.get('archive_date')}，{_fmt_mb(int(h.get('size') or 0))}）。"
                      "归档是整目录 tar.gz，**本次未读取**，需另行解包检索")
        notes.append(lines_hint)
    if res.get("unsupported_files"):
        notes.append(f"- 有 {len(res['unsupported_files'])} 个压缩文件（gz/bz2/zip 等）**未解压读取**，其中的日志不在结果内")
    if res.get("time_budget_exhausted"):
        notes.append(f"- ⚠️ 扫描时间预算已用尽，**{len(res.get('unscanned_files') or [])} 个文件未读**，结果不完整；"
                     "请缩小时间窗或减少来源后重试")
    if res.get("zero_selector_hits"):
        notes.append(f"- 以下来源在选择器（车号/任务号）下**命中为 0**：{', '.join(res['zero_selector_hits'])}。"
                     "可能是该平台不记录此标识，也可能是现场格式不同，请人工确认，不要据此判定“无数据”")
    srcs = res.get("sources") or {}
    trunc = [f"{n}（省略中间 {s.get('omitted')} 条）" if s.get("omitted") else n
             for n, s in srcs.items() if s.get("truncated") and not s.get("deadline_hit")]
    if trunc:
        notes.append(f"- 以下来源命中过多，已**保留窗口开头与结尾、省略中间**：{', '.join(trunc)}。"
                     "要看中间部分请缩小时间窗，或加车号/任务号/关键词")
    dl = [n for n, s in srcs.items() if s.get("deadline_hit")]
    if dl:
        notes.append(f"- ⚠️ 以下来源因扫描时间预算用尽，**窗口后段没有读到**：{', '.join(dl)}。请缩小时间窗后重试")
    ut = res.get("untimestamped_files") or []
    if ut:
        by_src: Dict[str, int] = {}
        for u in ut:
            by_src[u["source"]] = by_src.get(u["source"], 0) + 1
        notes.append("- 以下文件没有时间戳，**无法按窗口过滤，已跳过**（不代表无内容）："
                     + "，".join(f"{k} {v} 个" for k, v in by_src.items()))
    if res.get("skipped_files"):
        notes.append(f"- 与窗口不相交而跳过的文件：{res['skipped_files']} 个")
    return notes


def render_vehicle_snapshot(res: Dict[str, Any]) -> str:
    lines = [
        "# USP 日志拉取摘要", "", "- 模式：快照（车态还原）",
        "- 时间基准：容器本地时间（CST，UTC+8）。数据库里的 UTC 时间需要先转换。",
        f"- 远端耗时：{res.get('elapsed_ms')} ms",
    ]
    lines.append(f"- 快照时刻：`{res.get('at')}`；回看区间自 `{res.get('lookback_start')}`")
    lines.append(f"- 车号：`{res.get('vehicle')}`")
    found = res.get("found") or {}
    lines.append(f"- 找到：MQTT 车态 {'是' if found.get('mqtt_state') else '否'}；"
                 f"DYNAMIC_MAP 车态 {'是' if found.get('dynamic_map') else '否'}")
    lines.append("")
    ms = res.get("mqtt_state") or {}
    parsed = ms.get("parsed") or {}
    if parsed:
        lines.append(f"## 车态（MQTT state，时间 `{ms.get('ts')}`）")
        lines.append("")
        keys = ["driving", "operatingMode", "batteryState", "agvPosition", "velocity", "errors", "paused", "loads"]
        for k in keys:
            if k in parsed:
                v = json.dumps(parsed[k], ensure_ascii=False)
                lines.append(f"- `{k}`: {v[:300]}")
        lines.append("")
    elif ms:
        lines.append("## 车态（MQTT state 解析失败，仅回原文）")
        lines.append("")
        lines.append("```")
        lines.append(str(ms.get("raw", ""))[:1500])
        lines.append("```")
        lines.append("")
    dm = res.get("dynamic_map") or {}
    if dm:
        lines.append(f"## 算法层 DYNAMIC_MAP 车态（时间 `{dm.get('ts')}`）")
        lines.append("")
        lines.append("```")
        lines.append(str(dm.get("raw", ""))[:1500])
        lines.append("```")
        lines.append("")
    return "\n".join(lines) + "\n"

"""USP 现场取证能力（SSH 只读，直接到现场服务器的容器里取证据）

三个能力，共用同一层服务（server_pull/usp_ops.py）：
  - usp_log_window    某个时间窗内、某车 / 某任务的日志（base + 算法 + 其它平台）
  - usp_vehicle_state 车态：给 at → 还原那一刻的历史车态；不给 → 现在的实时车态
  - usp_ray_status    算法层 Ray actor 存活（不依赖 Dashboard）

设计取舍（每条都对应过一次现场踩坑）：
  - 取证入参来自调度器给的 `params`；缺的字段用确定性规则兜底（工单的发生时间、问题里的车号），
    **不让模型猜**时间或环境。必须的东西拿不到就轻量失败，并告诉调度器缺什么。
  - 回灌给模型之前统一脱敏（server_pull/redact.py）。
  - 文本里**一定说清**：哪些被截断、哪些没读、哪些来源没覆盖——否则模型会把「没取到」当成「没发生」。
  - 完整命中落到临时文件，路径通过 meta.artifacts 交给调度器并入 log_paths，
    需要深挖时 log_analyze 可以接着读；文本里只放有预算的节选。
"""
from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ai.agents.AiTaskPlatform.capabilities.core.base import BaseCapability, CapabilityResult
from ai.core.logging import get_logger

logger = get_logger("TASK_AGENT")

DEFAULT_WINDOW_MIN = 15          # 与 log_analyze 一致：故障时刻之前 15 分钟
MAX_WINDOW_MIN = 180             # 单次取证窗口上限：更大的窗口既慢又会把证据冲淡
EVIDENCE_CHARS = 9000            # 文本里原文节选的总预算
ENTRY_CHARS = 400                # 单条日志在文本里最多留多少字符
MAX_SELECTORS = 5

_ID_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,40}$")
_SRC_RE = re.compile(r"^[A-Za-z0-9_.:\-]{1,60}$")
# 像车号但不是车号的前缀（工单号、服务名、日志级别 ...）
_NOT_VEHICLE_PREFIX = {
    "ORS", "TASK", "TMS", "MAP", "ID", "NO", "MQTT", "DEBUG", "INFO", "WARN", "ERROR",
    "HTTP", "UTF", "ISO", "USP", "USPA", "LOGS", "RAY", "GCS", "AI", "DB",
}


# ───────────────────────── 入参解析（确定性，不靠模型猜） ─────────────────────────

def _env_id(kwargs: Dict[str, Any]) -> Optional[int]:
    """现场环境 id。读 `usp_ssh_env_id`（入口一选环境就注入），其次 `usp_env_id`（拉包成功后才有）。

    故意不让入口直接提前注入 `usp_env_id`：log_analyze 看到它会对上传的日志包做 SSH 补拉，
    那是另一条链路的行为，不能因为接入取证能力就被改变。
    """
    for key in ("usp_ssh_env_id", "usp_env_id"):
        raw = kwargs.get(key)
        try:
            if raw is not None and str(raw).strip() != "":
                return int(raw)
        except (TypeError, ValueError):
            continue
    return None


def _params(kwargs: Dict[str, Any]) -> Dict[str, Any]:
    p = kwargs.get("params")
    return p if isinstance(p, dict) else {}


def _as_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [x for x in re.split(r"[,，;；\s]+", v) if x]
    if isinstance(v, (list, tuple, set)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [str(v)]


def _first(*vals: Any) -> Any:
    for v in vals:
        if v is not None and str(v).strip() != "":
            return v
    return None


def _int(v: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _to_dt(raw: Any) -> Optional[datetime]:
    from ai.agents.AiTaskPlatform.log_analyzer.log_window import parse_occurred_at
    return parse_occurred_at(str(raw)) if raw else None


def _has_date(raw: Any) -> bool:
    return bool(re.search(r"\d{4}-\d{1,2}-\d{1,2}", str(raw or "")))


def _ts_in_text(text: str) -> Optional[str]:
    from ai.agents.AiTaskPlatform.log_analyzer.log_window import _RE_TS
    m = _RE_TS.search(text or "")
    return m.group(1) if m else None


def _anchor_raw(kwargs: Dict[str, Any]) -> Any:
    p = _params(kwargs)
    return _first(p.get("at"), p.get("occurred_at"), kwargs.get("occurred_at"), kwargs.get("event_time"),
                  _ts_in_text(str(kwargs.get("query") or "")))


def resolve_anchor(kwargs: Dict[str, Any]) -> Optional[datetime]:
    """时间锚点（故障 / 问题发生的时刻）。模型常把时间写进 goal 而不填 params，所以问题文本里的完整时间也认。"""
    return _to_dt(_anchor_raw(kwargs))


def resolve_window(kwargs: Dict[str, Any]) -> Tuple[datetime, datetime, str, List[str]]:
    """决定取证时间窗。返回 (start, end, 锚点说明, 附注)；缺时间锚点抛 ValueError(给调度器看的原因)。

    优先级：params.start/end > params.at > 运行上下文的发生时间(occurred_at) > 问题文本里的完整时间。
    窗口：params 的 before/window 分钟 > 运行上下文的 before/window 分钟 > 15；after 默认 0。
    """
    p = _params(kwargs)
    notes: List[str] = []
    s_raw, e_raw = _first(p.get("start")), _first(p.get("end"))
    if s_raw and e_raw:
        s, e = _to_dt(s_raw), _to_dt(e_raw)
        if s is None or e is None:
            raise ValueError("params.start/end 无法解析，请用 YYYY-MM-DD HH:MM[:SS]")
        if e < s:
            s, e = e, s
        anchor = f"{_fmt(s)} ~ {_fmt(e)}"
    else:
        raw = _anchor_raw(kwargs)
        at = _to_dt(raw)
        if at is None:
            raise ValueError("缺少时间锚点：需要故障/问题发生的具体时间（完整日期时间），请先向用户确认")
        if not _has_date(raw):
            notes.append(f"给定时间 `{raw}` 不含日期，按今天处理；若不是今天，请带完整日期重查")
        before = _int(_first(p.get("before_minutes"), p.get("window_minutes"),
                             kwargs.get("before_minutes"), kwargs.get("window_minutes")), DEFAULT_WINDOW_MIN)
        after = _int(_first(p.get("after_minutes"), kwargs.get("after_minutes")), 0)
        before, after = max(0, before or 0), max(0, after or 0)
        s, e = at - timedelta(minutes=before), at + timedelta(minutes=after)
        anchor = f"锚点 {_fmt(at)}（前 {before} 分钟 / 后 {after} 分钟）"
    if e - s > timedelta(minutes=MAX_WINDOW_MIN):
        notes.append(f"窗口超过 {MAX_WINDOW_MIN} 分钟上限，已截为窗口结尾向前 {MAX_WINDOW_MIN} 分钟；更早部分请单独再查")
        s = e - timedelta(minutes=MAX_WINDOW_MIN)
    if e - s < timedelta(seconds=1):
        e = s + timedelta(minutes=1)
    return s, e, anchor, notes


def _plausible_vehicle(s: str) -> bool:
    prefix = re.split(r"[-_]", s, maxsplit=1)[0].upper()
    return prefix not in _NOT_VEHICLE_PREFIX


def resolve_vehicles(kwargs: Dict[str, Any]) -> List[str]:
    """车号：params 里给的最权威；没给才从问题 / 工单里按「字母-数字」形态提取。"""
    p = _params(kwargs)
    given = _as_list(_first(p.get("vehicles"), p.get("vehicle"), p.get("robot"), p.get("robots")))
    if not given:
        try:
            from ai.agents.AiTaskPlatform.log_analyzer.sub_agent import _extract_robot_ids
            tc = kwargs.get("task_context")
            given = [r for r in _extract_robot_ids(str(kwargs.get("query") or ""), tc if isinstance(tc, dict) else None)
                     if _plausible_vehicle(r)]
        except Exception:  # noqa: BLE001 — 提取不到就不带车号，不影响取证
            given = []
    return [v for v in given if _ID_RE.match(v)][:MAX_SELECTORS]


def resolve_tasks(kwargs: Dict[str, Any]) -> List[str]:
    p = _params(kwargs)
    given = _as_list(_first(p.get("tasks"), p.get("task"), p.get("task_ids"), p.get("task_id")))
    return [t for t in given if _ID_RE.match(t)][:MAX_SELECTORS]


def resolve_sources(kwargs: Dict[str, Any]) -> str:
    from ai.agents.AiTaskPlatform.server_pull.remote_exec import DEFAULT_SOURCES
    given = [s for s in _as_list(_params(kwargs).get("sources")) if _SRC_RE.match(s)]
    return ",".join(given) if given else DEFAULT_SOURCES


def _emit(kwargs: Dict[str, Any], pid: str, desc: str, status: str) -> None:
    emitter = kwargs.get("progress_emitter")
    if emitter is None:
        return
    try:
        emitter({"id": pid, "description": desc, "status": status})
    except Exception:  # noqa: BLE001 — 进度只是给前端看的，不能影响取证
        pass


# ───────────────────────── 文本渲染 ─────────────────────────

def _clip_entries(entries: Sequence[str], budget: int, entry_chars: int = ENTRY_CHARS) -> Tuple[List[str], int]:
    """在字符预算内保留开头 40% + 结尾 60%（越接近故障时刻的越重要），中间标省略。"""
    lines = [e if len(e) <= entry_chars else e[:entry_chars] + "…" for e in entries]
    if sum(len(x) + 1 for x in lines) <= budget:
        return lines, 0
    head: List[str] = []
    used = 0
    for x in lines:
        if used + len(x) + 1 > budget * 0.4:
            break
        head.append(x)
        used += len(x) + 1
    tail: List[str] = []
    used = 0
    for x in reversed(lines[len(head):]):
        if used + len(x) + 1 > budget * 0.6:
            break
        tail.append(x)
        used += len(x) + 1
    tail.reverse()
    omitted = len(lines) - len(head) - len(tail)
    return head + [f"…[节选：此处省略 {omitted} 条]"] + tail, max(0, omitted)


def _uncovered_line(requested: str, inv: Optional[Dict[str, Any]]) -> str:
    asked = {s for s in requested.split(",") if s}
    if inv and inv.get("ok"):
        others = [f"mod:{m['module']}" for m in inv.get("modules") or []
                  if m.get("supervised") and m.get("module") != "base" and f"mod:{m['module']}" not in asked]
        if others:
            return ("本次没有查的平台（需要时用 params.sources 指定）：" + "、".join(others[:12]))
    return (f"本次只查了 {requested}；其它平台（设备/任务流/地图/监控等）没有查，"
            "需要时用 params.sources=mod:<模块名> 指定")


def render_window_evidence(
    res: Dict[str, Any],
    *,
    env_id: int,
    anchor: str,
    vehicles: Sequence[str],
    tasks: Sequence[str],
    requested_sources: str,
    extra_notes: Sequence[str] = (),
    redacted: int = 0,
    inventory: Optional[Dict[str, Any]] = None,
    evidence_chars: int = EVIDENCE_CHARS,
) -> str:
    """窗口取证的证据块：概览 → 注意事项（含未覆盖）→ 原文节选。条目本身应已脱敏。"""
    from ai.agents.AiTaskPlatform.server_pull.pull_usp_window import window_notes
    w = res.get("window") or {}
    srcs = res.get("sources") or {}
    out = [f"【USP 现场日志取证】环境 #{env_id}｜{anchor}",
           f"时间窗 {w.get('start')} ~ {w.get('end')}（现场容器本地时间 CST）",
           f"选择器：车号 {', '.join(vehicles) or '未指定'}；任务号 {', '.join(tasks) or '未指定'}；"
           f"来源 {requested_sources}"]
    total = sum(int(s.get("count") or 0) for s in srcs.values())
    out.append("")
    out.append("## 命中概览")
    for name, s in srcs.items():
        extra = "（已截断）" if s.get("truncated") else ""
        out.append(f"- {name}：命中 {s.get('count')} 条，回传 {s.get('returned')} 条{extra}")
    if not srcs:
        out.append("- （没有任何来源有日志文件落在该窗口）")

    out.append("")
    out.append("## 注意事项（判断前必读）")
    notes = list(extra_notes) + [n.lstrip("- ").strip() for n in window_notes(res)]
    if total == 0:
        notes.append("窗口内所有已查来源命中 0 条：**不代表没发生**——先核对时间（现场为 CST，库里是 UTC）、"
                     "车号写法，以及是不是该查别的来源")
    if redacted:
        notes.append(f"已对口令 / token / 手机号等脱敏 {redacted} 处")
    notes.append(_uncovered_line(requested_sources, inventory))
    out.extend(f"- {n}" for n in notes)

    nonempty = [(n, s) for n, s in srcs.items() if s.get("entries")]
    if nonempty:
        out.append("")
        out.append("## 原文节选（每条为日志原文，来源 → 时间顺序）")
        per = max(600, evidence_chars // len(nonempty))
        for name, s in nonempty:
            clipped, omitted = _clip_entries(s["entries"], per)
            out.append(f"### {name}")
            out.extend(clipped)
    return "\n".join(out)


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "source"


TMP_PREFIX = "usp_win_"
STALE_TMP_AGE_S = 6 * 3600       # 超过这个时长的取证临时目录视为遗留，创建新目录时顺手清掉


def _sweep_stale_tmp(max_age_s: float = STALE_TMP_AGE_S) -> int:
    """清理遗留的取证临时目录。

    正常路径由入口收尾时按 `_tmp_dirs` 清理，但那段不在 finally 里：规划 / 回答中途抛异常或被取消，
    目录就留下了（里面是已脱敏的现场日志，也不该长期躺在临时目录）。这里兜一层，只动自己前缀的目录。
    """
    removed = 0
    try:
        root = tempfile.gettempdir()
        now = time.time()
        for name in os.listdir(root):
            if not name.startswith(TMP_PREFIX):
                continue
            p = os.path.join(root, name)
            try:
                if os.path.isdir(p) and now - os.path.getmtime(p) > max_age_s:
                    shutil.rmtree(p, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def _materialize(sources: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """把（已脱敏的）各来源命中写成临时文件，供 log_analyze 接着读。失败不影响主流程。"""
    paths: List[str] = []
    if not any(s.get("entries") for s in sources.values()):
        return [], []
    _sweep_stale_tmp()
    try:
        d = tempfile.mkdtemp(prefix=TMP_PREFIX)
    except Exception:  # noqa: BLE001
        return [], []
    for name, s in sources.items():
        entries = s.get("entries") or []
        if not entries:
            continue
        p = os.path.join(d, f"{_safe_name(name)}.log")
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write("\n".join(entries) + "\n")
            paths.append(p)
        except Exception:  # noqa: BLE001
            continue
    return paths, [d]


def _fail(msg: str, **meta: Any) -> CapabilityResult:
    return CapabilityResult(text="", meta=meta, ok=False, error=msg)


# ───────────────────────── 能力 ─────────────────────────

class UspLogWindowCapability(BaseCapability):
    name = "usp_log_window"
    description = (
        "USP 现场日志取证（SSH 只读，直接到现场服务器容器里按时间窗取日志）："
        "按「时间窗 × 车号/任务号 × 来源」取 base（任务/车/MQTT）、算法层及其它平台日志命中。\n"
        "适用：用户说某车/某任务在某个时间点前后出了问题，需要看现场当时发生了什么；"
        "没有日志附件、但选了现场环境时优先用它。\n"
        "不适用：已有日志附件（用 log_analyze）；问「现在」车/服务是否正常（用 usp_vehicle_state / usp_ray_status）；"
        "完全没有时间点（先问用户）。\n"
        "params（对象）：**at 请务必填写**；有车号就填 vehicles，没有车号也可以（不带车号 = 取该时间窗全部日志）；其余可选："
        "at=完整时间 YYYY-MM-DD HH:MM[:SS]（现场 CST，必须带日期）；window_minutes=取 at 之前多少分钟（默认15，上限180）；"
        "after_minutes=at 之后多少分钟；start/end=显式窗口（替代 at）；vehicles=车号数组；tasks=任务号数组；"
        "sources=来源，默认 base.task,base.robot,base.mqtt,algo，其它平台写 mod:<模块名>。\n"
        "输出：命中概览 + 注意事项（截断/未读/未覆盖来源）+ 日志原文节选。"
    )
    tags = ["log", "usp", "现场", "取证"]
    max_usage_per_session = 3

    async def run(self, **kwargs: Any) -> CapabilityResult:
        env_id = _env_id(kwargs)
        if env_id is None:
            return _fail("未选择 USP 现场环境（usp_env_id），无法现场取证；需要用户先选环境")
        try:
            start, end, anchor, wnotes = resolve_window(kwargs)
        except ValueError as e:
            return _fail(str(e), need="time")
        vehicles, tasks, sources = resolve_vehicles(kwargs), resolve_tasks(kwargs), resolve_sources(kwargs)

        from ai.agents.AiTaskPlatform.server_pull import usp_ops
        from ai.agents.AiTaskPlatform.server_pull.redact import redact_text

        pid = f"{self.name}.pull"
        _emit(kwargs, pid, f"SSH 现场取证：{_fmt(start)} ~ {_fmt(end)}"
                           + (f"（{', '.join(vehicles)}）" if vehicles else ""), "in_progress")
        res = await usp_ops.pull_window(env_id, start=_fmt(start), end=_fmt(end),
                                        vehicles=vehicles, tasks=tasks, sources=sources)
        if not res.get("ok"):
            _emit(kwargs, pid, f"现场取证失败：{str(res.get('error'))[:80]}", "completed")
            return _fail(f"现场取证失败：{res.get('error')}", env_id=env_id)

        redacted = 0
        for s in (res.get("sources") or {}).values():
            clean = []
            for line in s.get("entries") or []:
                t, n = redact_text(line)
                clean.append(t)
                redacted += n
            s["entries"] = clean
        paths, tmp_dirs = _materialize(res.get("sources") or {})
        text = render_window_evidence(
            res, env_id=env_id, anchor=anchor, vehicles=vehicles, tasks=tasks,
            requested_sources=sources, extra_notes=wnotes, redacted=redacted,
            inventory=usp_ops.peek_inventory(env_id),
        )
        hits = {n: int(s.get("count") or 0) for n, s in (res.get("sources") or {}).items()}
        _emit(kwargs, pid, f"现场取证完成：共命中 {sum(hits.values())} 条（{len(hits)} 个来源）", "completed")
        return CapabilityResult(
            text=text,
            meta={
                "env_id": env_id, "window": res.get("window"), "hits": hits,
                "truncated": any(s.get("truncated") for s in (res.get("sources") or {}).values()),
                "incomplete": bool(res.get("time_budget_exhausted")),
                "redacted": redacted,
                "artifacts": {"log_paths": paths, "tmp_dirs": tmp_dirs},
            },
        )


class UspVehicleStateCapability(BaseCapability):
    name = "usp_vehicle_state"
    description = (
        "USP 车态查询（SSH 只读）：params.at 给了时间 → 还原**那一刻**的历史车态（MQTT state + 算法层 DYNAMIC_MAP 快照，"
        "含位置/驾驶/电量/错误/当前任务与 pathId）；不给 at → 读**现在**的实时车态（Ray 快照）。\n"
        "适用：判断「当时/现在车处于什么状态」，例如卡在等规划（有任务但 pathId=None）、定位丢失、有错误码。\n"
        "不适用：要看一段时间内发生了什么（用 usp_log_window）；问服务是否存活（用 usp_ray_status）。\n"
        "params：vehicle=车号（必填，缺省取问题里的车号）；at=历史时刻 YYYY-MM-DD HH:MM[:SS]（现场 CST，必须带日期）；"
        "lookback_minutes=历史模式向前回看多少分钟（默认10）。"
    )
    tags = ["usp", "现场", "车态"]
    max_usage_per_session = 3

    async def run(self, **kwargs: Any) -> CapabilityResult:
        env_id = _env_id(kwargs)
        if env_id is None:
            return _fail("未选择 USP 现场环境（usp_env_id），无法查车态；需要用户先选环境")
        p = _params(kwargs)
        vehicles = resolve_vehicles(kwargs)
        # 只认 params.at 与问题里的显式完整时间；**不**回落到工单发生时间——
        # 否则用户问「车现在在哪」会被错当成历史查询。想看故障时刻要由调度器显式给 at。
        at_raw = _first(p.get("at"), p.get("occurred_at"), _ts_in_text(str(kwargs.get("query") or "")))

        from ai.agents.AiTaskPlatform.server_pull.redact import redact_text
        pid = f"{self.name}.pull"
        if at_raw:
            at = _to_dt(at_raw)
            if at is None:
                return _fail("params.at 无法解析，请用 YYYY-MM-DD HH:MM[:SS]")
            if not vehicles:
                return _fail("还原历史车态需要车号（params.vehicle）", need="vehicle")
            from ai.agents.AiTaskPlatform.server_pull import usp_ops
            from ai.agents.AiTaskPlatform.server_pull.pull_usp_window import render_summary
            lookback = max(1, min(60, _int(p.get("lookback_minutes"), 10) or 10))
            _emit(kwargs, pid, f"还原历史车态：{vehicles[0]} @ {_fmt(at)}", "in_progress")
            res = await usp_ops.vehicle_state_at(env_id, at=_fmt(at), vehicle=vehicles[0], lookback_min=lookback)
            if not res.get("ok"):
                _emit(kwargs, pid, f"历史车态还原失败：{str(res.get('error'))[:80]}", "completed")
                return _fail(f"历史车态还原失败：{res.get('error')}", env_id=env_id)
            found = res.get("found") or {}
            body = render_summary(res)
            if not (found.get("mqtt_state") or found.get("dynamic_map")):
                body += (f"\n> 该时刻前 {lookback} 分钟内没有找到任何车态记录。**不代表车不存在**："
                         "可能车号写法不同、时间偏差（现场 CST / 库里 UTC），或日志已轮转。\n")
            text, n = redact_text(f"【历史车态还原】环境 #{env_id}\n{body}")
            _emit(kwargs, pid, "历史车态还原完成", "completed")
            return CapabilityResult(text=text, meta={"env_id": env_id, "mode": "historical", "found": found, "redacted": n})

        from ai.agents.AiTaskPlatform.server_pull.usp_live_probe import probe_usp_robot_live
        _emit(kwargs, pid, f"读取实时车态{('：' + vehicles[0]) if vehicles else ''}", "in_progress")
        probe = await probe_usp_robot_live(env_id=env_id, robot_id=vehicles[0] if vehicles else "")
        if not probe.get("ok"):
            _emit(kwargs, pid, f"实时车态读取失败：{str(probe.get('error'))[:80]}", "completed")
            return _fail(f"实时车态读取失败：{probe.get('error')}", env_id=env_id)
        text, n = redact_text("【现场实时车态】环境 #%s（读取时刻的快照，不代表故障发生时）\n%s"
                              % (env_id, "\n".join(probe.get("notes") or [])))
        _emit(kwargs, pid, "实时车态读取完成", "completed")
        return CapabilityResult(
            text=text,
            meta={"env_id": env_id, "mode": "live", "robot_id": probe.get("robot_id"),
                  "map_id": probe.get("map_id"), "path_id_none": probe.get("path_id_none"),
                  "task_id": probe.get("task_id"), "redacted": n},
        )


class UspRayStatusCapability(BaseCapability):
    name = "usp_ray_status"
    description = (
        "USP 算法层 Ray actor 存活查询（SSH 只读，不依赖 Dashboard）：判断动态地图 / TMS / 任务管理 / AI 等"
        "命名 actor 此刻是否还活着、GCS 里有没有死掉的 actor 及死因。\n"
        "适用：怀疑算法服务挂了/卡死（规划不动、动态地图无响应）时先确认服务层是否健康。\n"
        "不适用：看某车的状态（用 usp_vehicle_state）；看历史日志（用 usp_log_window）。是**此刻**的状态，不是历史。\n"
        "params（可选）：names=要查的 actor 名子串数组（默认查关键 actor）；all=true 列全部命名 actor。"
    )
    tags = ["usp", "现场", "ray", "算法"]
    max_usage_per_session = 2

    async def run(self, **kwargs: Any) -> CapabilityResult:
        env_id = _env_id(kwargs)
        if env_id is None:
            return _fail("未选择 USP 现场环境（usp_env_id），无法查 Ray；需要用户先选环境")
        p = _params(kwargs)
        names = [n for n in _as_list(p.get("names")) if _SRC_RE.match(n)][:10]
        show_all = bool(p.get("all"))

        from ai.agents.AiTaskPlatform.server_pull import ray_actor_status as R
        from ai.agents.AiTaskPlatform.server_pull import usp_ops
        from ai.agents.AiTaskPlatform.server_pull.redact import redact_text
        pid = f"{self.name}.pull"
        _emit(kwargs, pid, "查询 Ray actor 存活", "in_progress")
        res = await usp_ops.ray_status(env_id, names=names, show_all=show_all)
        if not res.get("ok"):
            _emit(kwargs, pid, f"Ray 查询失败：{str(res.get('error'))[:80]}", "completed")
            return _fail(f"Ray 查询失败：{res.get('error')}", env_id=env_id)
        md = R.render_markdown(res, key_hints=names or R.KEY_NAME_HINTS, show_all=show_all)
        text, n = redact_text(f"【Ray actor 存活】环境 #{env_id}（此刻状态，非历史）\n{md}")
        actors = res.get("named_actors") or []
        _emit(kwargs, pid, f"Ray 查询完成：{len(actors)} 个命名 actor", "completed")
        return CapabilityResult(
            text=text,
            meta={"env_id": env_id, "actors": len(actors),
                  "dead": len(res.get("gcs_dead") or []), "redacted": n},
        )

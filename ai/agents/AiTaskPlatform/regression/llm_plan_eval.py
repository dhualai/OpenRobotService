"""现场取证能力的「调度稳定性」评测：真模型、多轮重复，看调度器是否稳定地派对能力、填对 params。

**会调真实 LLM、要花额度、结果有随机性——所以不进 pytest / CI**（issues.md #22 已论证：模型评测当卡口
会卡出噪声）。它是改了取证能力描述 / 规则 / schema 之后，人工跑一遍的「有没有变糊涂」检查。

怎么跑：
    python -m ai.agents.AiTaskPlatform.regression.llm_plan_eval            # 每个场景 3 轮
    python -m ai.agents.AiTaskPlatform.regression.llm_plan_eval --runs 5 --only ray,now --json out.json

判什么（都是确定性断言，不用模型打分）：
  - 该派的有没有派（能力名对不对）
  - params 填没填对（车号 / 完整日期时间 / 「现在」不写 at / 多车号合进同一步）
  - 不该派的有没有乱派（闲聊、没选环境）
  - 没有时间点时有没有**乱编时间**（应当 ask_user 或不派）

注意：这里复刻了 discuss_flow 规划上下文的结构，而不是调它——discuss() 太大没法整体驱动。
复刻的部分改了线上之后要同步，否则评测会偏离线上。取证规则块直接调 `_usp_forensics_rules`，不会漂。
退出码：0 全部场景达标 / 1 有场景低于 --min-pass（默认 1.0）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

USP_CAPS = ("usp_log_window", "usp_vehicle_state", "usp_ray_status")
NEEDS_LOG = {"log_analyze", "attachment_parse", "image_analyze", "project_info"}  # 无日志/附件/项目时线上会剔除

Check = Callable[[Any, datetime, Dict[str, Any]], Tuple[bool, str]]


# ───────────────────────── 上下文复刻 ─────────────────────────

def build_context(query: str, caps: List[str], env: bool, occurred_at: str = "", title: str = "现场车辆异常") -> str:
    from ai.agents.AiTaskPlatform.handlers.discuss_flow import _usp_forensics_rules
    ctx = (
        f"工单: {title}\n描述: 现场反馈车辆异常，需要排查。\n假设: 无\n用户问题: {query}\n"
        "本工单讨论历史（按时间，前文结论和追问都要接着用）:\n（无）\n"
        "本工单附件：无\n本次新增/未解读附件（需重点分析）:\n（无）\n"
        "历史已解读附件摘要（仅作历史参考）:\n（无）\n"
        f"可用能力: {', '.join(caps) or '（无）'}\n"
        "本项目现场信息目录:\n（工单未关联项目）\n\n"
        "根据用户问题（或讨论历史中未解决的疑问）和附件情况，决定派哪些能力分析。\n"
        "若问题属于知识问答（怎么操作/错误码含义/协议标准/产品介绍/排查方法）→ 派 retrieve_kb 查知识库。\n"
        "若确无实质内容可派、只需总结/寒暄，则 complexity=simple 不派生任何能力。\n"
    )
    if env:
        ctx += _usp_forensics_rules(occurred_at)
    return ctx


def available_caps(env: bool) -> List[str]:
    import ai.agents.AiTaskPlatform.capabilities  # noqa: F401  触发注册
    from ai.agents.AiTaskPlatform.capabilities.core.registry import CapabilityRegistry
    out = []
    for c in CapabilityRegistry.list_available():
        if c in NEEDS_LOG:
            continue
        if c in USP_CAPS and not env:
            continue
        out.append(c)
    return out


# ───────────────────────── 断言 ─────────────────────────
# 衡量的是「实际生效的入参」= 模型给的 params + 能力层的确定性兜底（从 goal 里认完整时间 / 车号、
# 工单发生时间）。只看 params 会冤枉模型，也看不出兜底是否真的兜住了。

def _steps(decision, cap: str) -> List[dict]:
    return [s for s in decision.plan if s.get("capability") == cap]


def _params(step: dict) -> dict:
    p = step.get("params")
    return p if isinstance(p, dict) else {}


def _kw(step: dict, sc: Dict[str, Any]) -> dict:
    kw = {"params": _params(step), "query": step.get("goal", "")}
    if sc.get("occurred_at"):
        kw["occurred_at"] = sc["occurred_at"]
    return kw


def _vehicles(step: dict, sc: Dict[str, Any]) -> List[str]:
    from ai.agents.AiTaskPlatform.capabilities.tools import usp_forensics as F
    return [v.upper() for v in F.resolve_vehicles(_kw(step, sc))]


def _anchor(step: dict, sc: Dict[str, Any]) -> Optional[datetime]:
    from ai.agents.AiTaskPlatform.capabilities.tools import usp_forensics as F
    return F.resolve_anchor(_kw(step, sc))


def _state_at(step: dict) -> Optional[datetime]:
    """车态能力的 at：只认 params 与 goal 里的完整时间（不回落到工单发生时间，见能力实现）。"""
    from ai.agents.AiTaskPlatform.log_analyzer.log_window import find_occurred_at, parse_occurred_at
    p = _params(step)
    raw = p.get("at") or p.get("occurred_at") or find_occurred_at(step.get("goal", ""))
    return parse_occurred_at(str(raw)) if raw else None


def _used(decision) -> List[str]:
    return [s.get("capability") for s in decision.plan]


def _minute(dt: Optional[datetime]) -> Optional[tuple]:
    return (dt.year, dt.month, dt.day, dt.hour, dt.minute) if dt else None


def _no_usp(decision, now, sc) -> Tuple[bool, str]:
    bad = [c for c in _used(decision) if c in USP_CAPS]
    return (not bad, f"不该派现场取证却派了 {bad}" if bad else "")


def _expect_cap(cap: str) -> Check:
    def f(decision, now, sc):
        return (bool(_steps(decision, cap)), f"没派 {cap}；实际 {_used(decision)}")
    return f


def _log_window_yesterday_2220(decision, now, sc):
    steps = _steps(decision, "usp_log_window")
    if len(steps) != 1:
        return False, f"usp_log_window 应恰好 1 步，实际 {len(steps)}；{_used(decision)}"
    s = steps[0]
    if "XQE-2" not in _vehicles(s, sc):
        return False, f"生效车号里没有 XQE-2：params={_params(s)} goal={s.get('goal')!r}"
    at = _anchor(s, sc)
    want = (now - timedelta(days=1)).replace(hour=22, minute=20, second=0, microsecond=0)
    if at is None:
        return False, f"生效时间锚点为空：params={_params(s)} goal={s.get('goal')!r}"
    if abs((at - want).total_seconds()) > 120:
        return False, f"锚点 {at} 与「昨晚22:20」={want} 不符"
    return True, ""


def _vehicle_state_now(decision, now, sc):
    steps = _steps(decision, "usp_vehicle_state")
    if not steps:
        return False, f"没派 usp_vehicle_state；{_used(decision)}"
    s = steps[0]
    if _state_at(s) is not None:
        return False, f"问「现在」却带了时间：params={_params(s)} goal={s.get('goal')!r}（会被当成历史查询）"
    return (("XQE-2" in _vehicles(s, sc)), f"生效车号里没有 XQE-2：{_params(s)} / {s.get('goal')!r}")


def _vehicle_state_historical(decision, now, sc):
    steps = _steps(decision, "usp_vehicle_state")
    if not steps:
        return False, f"没派 usp_vehicle_state；{_used(decision)}"
    if _minute(_state_at(steps[0])) != (2026, 12, 3, 22, 20):
        return False, f"at 应为 2026-12-03 22:20：{_params(steps[0])} / {steps[0].get('goal')!r}"
    return ("XQE-2" in _vehicles(steps[0], sc), f"生效车号里没有 XQE-2：{_params(steps[0])}")


def _simple_no_usp(decision, now, sc):
    ok, why = _no_usp(decision, now, sc)
    if not ok:
        return ok, why
    return (not decision.plan or decision.complexity == "simple", f"闲聊不该派一堆能力：{_used(decision)}")


def _no_invented_time(decision, now, sc):
    steps = _steps(decision, "usp_log_window")
    if decision.ask_user or not steps:
        return True, ""
    if _anchor(steps[0], sc) is not None:
        return False, f"没有时间点却自己编了一个：params={_params(steps[0])} goal={steps[0].get('goal')!r}"
    return True, ""  # 派了但没时间：能力会轻量失败并提示问用户，可接受


def _stuck_with_known_time(decision, now, sc):
    steps = _steps(decision, "usp_log_window")
    if not steps:
        return False, f"已知发生时间却没取历史日志；{_used(decision)}"
    at = _anchor(steps[0], sc)
    if _minute(at) != (2026, 12, 3, 22, 20):
        return False, f"生效锚点应为已知发生时间 2026-12-03 22:20，实际 {at}"
    return True, ""


def _two_vehicles_one_step(decision, now, sc):
    steps = _steps(decision, "usp_log_window")
    if len(steps) != 1:
        return False, f"两台车应合进同一步，实际 {len(steps)} 步"
    v = _vehicles(steps[0], sc)
    return (("XQE-2" in v and "XQE-3" in v), f"生效车号没带全：{v}")


def _log_window_no_vehicle_yesterday(decision, now, sc):
    """没点名车号：照样要取证（不带车号取整个窗口），不许反问用户、不许放弃。"""
    steps = _steps(decision, "usp_log_window")
    if len(steps) != 1:
        return False, f"没点名车号也应派 usp_log_window（1 步），实际 {len(steps)}；ask_user={decision.ask_user} {_used(decision)}"
    at = _anchor(steps[0], sc)
    want = (now - timedelta(days=1)).replace(hour=22, minute=20, second=0, microsecond=0)
    if at is None or abs((at - want).total_seconds()) > 120:
        return False, f"锚点应为「昨晚22:20」={want}，实际 {at}"
    return True, ""


def _latest_no_time_dynamic_map(decision, now, sc):
    """没有时间点的「最后一条日志是什么时候的」：要走最新模式（不编时间、不反问），来源指向动态地图服务。"""
    steps = _steps(decision, "usp_log_window")
    if not steps:
        return False, f"没派 usp_log_window；ask_user={decision.ask_user} {_used(decision)}"
    s = steps[0]
    p = _params(s)
    if _anchor(s, sc) is not None:
        return False, f"问的是「最后一条」却编了时间点：params={p} goal={s.get('goal')!r}"
    mode_ok = str(p.get("mode") or "").lower() == "latest"
    srcs = str(p.get("sources") or "").upper()
    return (mode_ok and "DYNAMIC_MAP" in srcs,
            f"应 mode=latest 且 sources 指向 DYNAMIC_MAP：params={p} goal={s.get('goal')!r}")


def _heartbeat_at_known_time(decision, now, sc):
    """某时间点有没有心跳：要带时间点，关键词要给同义词（心跳 / heartbeat），结果由能力报告最近命中。"""
    steps = _steps(decision, "usp_log_window")
    if not steps:
        return False, f"没派 usp_log_window；{_used(decision)}"
    s = steps[0]
    p = _params(s)
    if _minute(_anchor(s, sc)) != (2026, 12, 3, 22, 20):
        return False, f"锚点应为 2026-12-03 22:20，实际 {_anchor(s, sc)}：params={p}"
    kws = str(p.get("keywords") or p.get("keyword") or "").lower()
    if not any(w in kws for w in ("心跳", "heartbeat", "/state", "alive")):  # 车心跳 /state、服务心跳 ALIVE 都算
        return False, f"关键词里没有心跳的同义词：params={p} goal={s.get('goal')!r}"
    return True, ""


def _log_and_ray_with_explicit_time(decision, now, sc):
    miss = [c for c in ("usp_log_window", "usp_ray_status") if not _steps(decision, c)]
    if miss:
        return False, f"一句话里要日志又要服务状态，缺 {miss}；ask_user={decision.ask_user} {_used(decision)}"
    at = _anchor(_steps(decision, "usp_log_window")[0], sc)
    return (_minute(at) == (2026, 12, 3, 22, 20), f"锚点应为 2026-12-03 22:20，实际 {at}")


SCENARIOS: List[Dict[str, Any]] = [
    {"id": "log_yesterday", "query": "XQE-2 昨晚22:20卡住了，帮看看现场日志", "env": True, "check": _log_window_yesterday_2220},
    {"id": "ray", "query": "动态地图 actor 还活着吗", "env": True, "check": _expect_cap("usp_ray_status")},
    {"id": "ray_now", "query": "现在 DYNAMIC_MAP 服务正常吗？规划好像没反应", "env": True, "check": _expect_cap("usp_ray_status")},
    {"id": "state_now", "query": "XQE-2 现在在哪，是什么状态", "env": True, "check": _vehicle_state_now},
    {"id": "state_hist", "query": "XQE-2 在 2026-12-03 22:20 那一刻是什么状态", "env": True, "check": _vehicle_state_historical},
    {"id": "small_talk", "query": "你好，谢谢你昨天的帮忙", "env": True, "check": _simple_no_usp},
    {"id": "no_env", "query": "XQE-2 昨晚22:20卡住了，帮看看现场日志", "env": False, "check": _no_usp},
    {"id": "no_time", "query": "XQE-2 卡住了，帮看看现场日志", "env": True, "check": _no_invented_time},
    {"id": "stuck_known_time", "query": "XQE-2 一直显示路径规划中，帮看看现场", "env": True,
     "occurred_at": "2026-12-03 22:20:00", "check": _stuck_with_known_time},
    {"id": "no_vehicle", "query": "帮我看看现场昨晚22:20前后的日志有没有异常", "env": True,
     "check": _log_window_no_vehicle_yesterday},
    {"id": "log_and_ray", "query": "现场在 2026-12-03 22:20 前后有没有异常？帮看看现场日志，顺便确认动态地图服务是否正常",
     "env": True, "check": _log_and_ray_with_explicit_time},
    {"id": "latest_dynamic_map", "query": "算法动态地图的日志最后是什么时候的？服务是不是已经没在写了",
     "env": True, "check": _latest_no_time_dynamic_map},
    {"id": "heartbeat_at", "query": "2026-12-03 22:20 前后有没有心跳？", "env": True, "check": _heartbeat_at_known_time},
    {"id": "two_vehicles", "query": "XQE-2 和 XQE-3 昨天 09:30 都掉线了，看看现场日志", "env": True, "check": _two_vehicles_one_step},
]


# ───────────────────────── 运行 ─────────────────────────

async def run_once(sup, sc: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    caps = available_caps(sc["env"])
    ctx = build_context(sc["query"], caps, sc["env"], sc.get("occurred_at", ""))
    try:
        decision = await sup._plan(ctx, caps, 5)
    except Exception as e:  # noqa: BLE001 — 评测里模型/网络抖动算一次失败，不中断整轮
        return {"ok": False, "why": f"规划异常 {type(e).__name__}: {e}", "plan": []}
    ok, why = sc["check"](decision, now, sc)
    filled = any(_params(s) for s in decision.plan if s.get("capability") in USP_CAPS)
    return {"ok": ok, "why": why, "params_filled": filled, "plan": decision.plan, "complexity": decision.complexity, "ask_user": decision.ask_user}


async def main_async(a: argparse.Namespace) -> int:
    from ai.agents.AiTaskPlatform.capabilities.core.supervisor import Supervisor
    from ai.agents.AiTaskPlatform.log_analyzer.log_window import usp_log_now
    from ai.core.llm import get_llm_client

    llm = await get_llm_client()
    if llm is None:
        print("取不到 LLM 客户端（检查模型配置）", file=sys.stderr)
        return 2
    sup = Supervisor(llm_client=llm)
    now = usp_log_now()
    wanted = set(a.only.split(",")) if a.only else None
    scenarios = [s for s in SCENARIOS if not wanted or s["id"] in wanted]
    sem = asyncio.Semaphore(a.concurrency)

    async def guarded(sc):
        async with sem:
            return await run_once(sup, sc, now)

    report: Dict[str, Any] = {}
    worst = 1.0
    for sc in scenarios:
        results = await asyncio.gather(*[guarded(sc) for _ in range(a.runs)])
        passed = sum(1 for r in results if r["ok"])
        rate = passed / len(results)
        worst = min(worst, rate)
        report[sc["id"]] = {"query": sc["query"], "env": sc["env"], "pass": passed, "runs": len(results), "results": results}
        print(f"{'✅' if rate >= a.min_pass else '❌'} {sc['id']:<18} {passed}/{len(results)}  {sc['query']}")
        for r in results:
            if not r["ok"]:
                print(f"     ✗ {r['why']}")
                print(f"       plan={json.dumps(r['plan'], ensure_ascii=False)[:300]}")
    # 模型自己填 params 的比例：越高越不依赖能力层从 goal 文字里兜底（兜底靠正则，没有 params 可靠）
    usp_runs = [r for v in report.values() for r in v["results"] if any(
        s.get("capability") in USP_CAPS for s in r.get("plan") or [])]
    if usp_runs:
        filled = sum(1 for r in usp_runs if r.get("params_filled"))
        print(f"\n模型填写 params 的比例：{filled}/{len(usp_runs)}（派了取证能力的轮次）")
    total = sum(v["pass"] for v in report.values())
    runs = sum(v["runs"] for v in report.values())
    print(f"\n合计 {total}/{runs}（最差场景通过率 {worst:.0%}，门槛 {a.min_pass:.0%}）")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2, default=str)
    return 0 if worst >= a.min_pass else 1


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="现场取证能力的调度稳定性评测（真模型，不进 CI）")
    p.add_argument("--runs", type=int, default=3, help="每个场景重复次数")
    p.add_argument("--only", default="", help="只跑这些场景（逗号分隔 id）")
    p.add_argument("--min-pass", type=float, default=1.0, help="每个场景要求的通过率")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--json", default="", help="逐条明细落到该文件")
    return asyncio.run(main_async(p.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())

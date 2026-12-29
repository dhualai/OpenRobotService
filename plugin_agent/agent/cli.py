"""命令行入口：

  python -m plugin_agent.agent.cli catalog
  python -m plugin_agent.agent.cli validate --dir <plugin_dir>
  python -m plugin_agent.agent.cli smoke --dir <plugin_dir>
  python -m plugin_agent.agent.cli run --requirement "..." --out <plugin_dir>
  python -m plugin_agent.agent.cli demo [--out plugin_agent/examples/tos_full_empty_trigger]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from .agent import PluginDevAgent
from .catalog import Catalog
from .config import AGENT_ROOT, EXAMPLES_DIR, skill_version
from .llm import LLMClient, LLMError
from .smoke import run_smoke
from .validator import validate_plugin

DEMO_REQUIREMENT = (
    "韩国 TOS 项目：现场有两个输送线接任务的起点和两个输送线搬运的目标终点，起点和终点都装有 PLC 光电检测空满状态。"
    "要求任一起点有货（库位状态 FULL）且至少有一个终点有空位（库位状态 EMPTY）时，自动触发一条搬运任务："
    "从有货的起点 pick，搬运到有空位的终点 drop。同一搬运需求不要重复下单。"
    "请做一个 Service 插件实现这一逻辑：起点/终点库位列表、轮询间隔等可通过插件配置指定。"
)

DEMO_REQUIREMENT_FLOW = (
    "韩国 TOS 项目（编排版上游对接）：现场有两个输送线接任务的起点和两个输送线搬运的目标终点，起点和终点都装有 PLC 光电检测空满状态。"
    "请使用 USP 对外接口文档·编排版（接口目录里的 flow.*，/TaskFlow/usp/... 系列）实现 Service 插件："
    "任一起点库位有货（库位状态 FULL）且至少有一个终点库位有空位（库位状态 EMPTY）时，调用编排版创建任务接口（POST /TaskFlow/usp/task）"
    "自动创建一条从有货起点 pick 到有空位终点 drop 的搬运任务；同一搬运需求不要重复下单："
    "用确定性的上游业务单号作为创建任务的 id（同一业务单号未终态时编排版会幂等返回已有任务），"
    "并在下单前用编排版查询任务接口按在途状态或 sourceTaskId 查询在途任务避免重复触发；"
    "注意上游业务单号（sourceTaskId）与 USP 任务 ID（id）的区别。"
    "起点/终点库位列表、业务单号前缀、轮询间隔等通过插件配置指定。"
)


def _cmd_catalog(args: argparse.Namespace) -> int:
    cat = Catalog()
    stats = cat.stats()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if args.list:
        for it in cat.compact_list():
            flag = " [危险]" if it["danger"] else ""
            print(f"{it['id']:<22} {it['method']:<5} {it['path'] or '(客户提供)':<48} {it['name']}{flag}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    report = validate_plugin(args.dir)
    print(json.dumps({k: report[k] for k in ("ok", "errors", "warnings", "checks")}, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def _cmd_smoke(args: argparse.Namespace) -> int:
    report = run_smoke(args.dir, cycles=args.cycles, scenario=args.scenario)
    keys = ("ok", "scenario", "cycles_requested", "checks", "tasks_created", "requests_summary", "errors")
    print(json.dumps({k: report.get(k) for k in keys}, ensure_ascii=False, indent=2))
    if not report.get("ok") and report.get("plugin_stderr"):
        print("\n--- plugin_stderr ---\n" + report["plugin_stderr"], file=sys.stderr)
    return 0 if report.get("ok") else 1


def _reset_dir(out: Path) -> None:
    out = out.resolve()
    root = AGENT_ROOT.resolve()
    if out == root or root not in out.parents:
        raise SystemExit(f"拒绝清空位于 plugin_agent/ 之外的目录: {out}")
    if out.exists():
        shutil.rmtree(out)


def _cmd_run(args: argparse.Namespace, requirement: str | None = None) -> int:
    req = requirement if requirement is not None else (
        Path(args.requirement_file).read_text(encoding="utf-8") if args.requirement_file else (args.requirement or "")
    ).strip()
    if not req:
        print("缺少需求：用 --requirement 或 --requirement-file 提供", file=sys.stderr)
        return 2
    out = Path(args.out).resolve()
    if args.clean:
        _reset_dir(out)
    try:
        llm = LLMClient()
    except LLMError as exc:
        print(f"LLM 未就绪: {exc}", file=sys.stderr)
        return 2
    print(f"插件开发 Agent 启动：model={llm.model} skill_version={skill_version()} out={out}")
    agent = PluginDevAgent(llm=llm, max_steps=args.max_steps, verbose=not args.quiet)
    try:
        result = agent.run(req, out)
    except LLMError as exc:
        print(f"LLM 调用失败: {exc}", file=sys.stderr)
        return 2
    print("\n=== 运行结果 ===")
    print(json.dumps({
        "ok": result.ok, "finished": result.finished, "steps": result.steps,
        "reason": result.reason, "summary": result.summary,
        "out_dir": result.out_dir,
        "package": (result.package or {}).get("package"),
    }, ensure_ascii=False, indent=2))
    return 0 if result.ok else 1


def _cmd_demo(args: argparse.Namespace) -> int:
    case = getattr(args, "case", "tos") or "tos"
    if not getattr(args, "out", None):
        args.out = str(EXAMPLES_DIR / ("tos-full-empty-trigger-orch" if case == "flow" else "tos-full-empty-trigger"))
    args.requirement = None
    args.requirement_file = None
    args.clean = bool(args.clean)
    args.max_steps = args.max_steps
    args.quiet = bool(args.quiet)
    req = DEMO_REQUIREMENT_FLOW if case == "flow" else DEMO_REQUIREMENT
    return _cmd_run(args, requirement=req)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="plugin_agent", description="USP 插件开发 Agent（demo）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("catalog", help="查看接口目录统计/列表")
    p.add_argument("--list", action="store_true")
    p.set_defaults(func=_cmd_catalog)

    p = sub.add_parser("validate", help="校验一个插件目录")
    p.add_argument("--dir", required=True)
    p.set_defaults(func=_cmd_validate)

    p = sub.add_parser("smoke", help="对插件目录跑 Mock 冒烟")
    p.add_argument("--dir", required=True)
    p.add_argument("--cycles", type=int, default=2)
    p.add_argument("--scenario", default="full_empty_trigger", choices=["full_empty_trigger", "basic"])
    p.set_defaults(func=_cmd_smoke)

    for name in ("run", "demo"):
        p = sub.add_parser(name, help="运行插件开发 Agent" + ("（内置 TOS 演示需求）" if name == "demo" else ""))
        if name == "run":
            p.add_argument("--requirement", default="")
            p.add_argument("--requirement-file", default="")
            p.add_argument("--out", required=True)
        else:
            p.add_argument("--case", choices=["tos", "flow"], default="tos",
                           help="tos=产品接口版 TOS 案例；flow=编排版接口 TOS 案例")
            p.add_argument("--out", default=None)
        p.add_argument("--max-steps", type=int, default=45)
        p.add_argument("--clean", action="store_true", help="先清空 out 目录（仅允许 plugin_agent/ 内）")
        p.add_argument("--quiet", action="store_true")
        p.set_defaults(func=_cmd_demo if name == "demo" else _cmd_run)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

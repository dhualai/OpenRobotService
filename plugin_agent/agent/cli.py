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
from .catalog_store import import_interface_files, import_legacy_catalog
from .config import AGENT_ROOT, CATALOG_PATH, CATALOG_VERSIONS_DIR, EXAMPLES_DIR, skill_version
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
    cat = Catalog(version=getattr(args, "version", None) or None,
                  module=getattr(args, "module", None) or None)
    stats = dict(cat.stats())
    stats["catalog_path"] = str(cat.path)
    stats["available_versions"] = cat.available_versions()
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    if args.list:
        for it in cat.compact_list():
            flag = " [危险]" if it["danger"] else ""
            status = "" if it.get("status", "active") == "active" else f" [{it.get('status')}]"
            print(
                f"{it.get('module', ''):<10} {it['id']:<24} {it['method']:<5} "
                f"{it['path'] or '(客户提供)':<48} {it['name']}{flag}{status}"
            )
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    catalog = Catalog(version=getattr(args, "usp_version", None) or None)
    report = validate_plugin(args.dir, catalog=catalog)
    print(json.dumps({k: report[k] for k in ("ok", "errors", "warnings", "checks")}, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


def _cmd_smoke(args: argparse.Namespace) -> int:
    catalog = Catalog(version=getattr(args, "usp_version", None) or None)
    report = run_smoke(args.dir, cycles=args.cycles, scenario=args.scenario, catalog=catalog)
    keys = ("ok", "scenario", "scenario_requested", "cycles_requested", "checks", "tasks_created", "requests_summary", "errors")
    print(json.dumps({k: report.get(k) for k in keys}, ensure_ascii=False, indent=2))
    if not report.get("ok") and report.get("plugin_stderr"):
        print("\n--- plugin_stderr ---\n" + report["plugin_stderr"], file=sys.stderr)
    return 0 if report.get("ok") else 1


def _cmd_catalog_import(args: argparse.Namespace) -> int:
    if args.from_legacy:
        result = import_legacy_catalog(
            CATALOG_PATH, args.usp_version,
            versions_dir=CATALOG_VERSIONS_DIR, force=args.force, dry_run=args.dry_run,
        )
    else:
        if not args.files:
            print("缺少 --files（或使用 --from-legacy 生成示例模块快照）", file=sys.stderr)
            return 2
        result = import_interface_files(
            args.files, args.usp_version,
            versions_dir=CATALOG_VERSIONS_DIR,
            baseline=args.baseline,
            base_version=args.base_version or None,
            force=args.force,
            dry_run=args.dry_run,
        )
    keys = ("ok", "usp_version", "base_version", "baseline", "interfaces", "modules",
            "summary", "warnings", "errors", "snapshot_path", "diff_path")
    out = {k: result.get(k) for k in keys}
    if args.diff and isinstance(result.get("diff"), dict):
        out["changes"] = result["diff"].get("changes")
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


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
    catalog = Catalog(version=getattr(args, "usp_version", None) or None)
    print(
        f"插件开发 Agent 启动：model={llm.model} skill_version={skill_version()} "
        f"usp_version={catalog.usp_version} catalog_version={catalog.catalog_version} out={out}"
    )
    agent = PluginDevAgent(llm=llm, catalog=catalog, max_steps=args.max_steps, verbose=not args.quiet)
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

    p = sub.add_parser("catalog", help="查看接口目录统计/列表（可按 USP 版本与模块过滤）")
    p.add_argument("--list", action="store_true")
    p.add_argument("--version", default="", help="USP 版本目录快照（默认最新版本）")
    p.add_argument("--module", default="", help="只看某个模块")
    p.set_defaults(func=_cmd_catalog)

    p = sub.add_parser("catalog-import", help="导入各模块接口清单（Excel/CSV/JSON）生成 USP 版本目录快照")
    p.add_argument("--files", nargs="+", default=[], help="接口清单文件（.xlsx / .csv / .json）")
    p.add_argument("--usp-version", required=True, help="目标 USP 版本，如 2.12.0")
    p.add_argument("--baseline", action="store_true", help="第一版基线（忽略更早快照）；不传则自动找上一版本做增量")
    p.add_argument("--base-version", default="", help="手动指定对比的上一版本")
    p.add_argument("--from-legacy", action="store_true", help="把现有上游两族目录转换为示例模块版本快照")
    p.add_argument("--force", action="store_true", help="覆盖同名版本快照（仅开发期使用，已发布版本不要回改）")
    p.add_argument("--dry-run", action="store_true", help="只校验并打印摘要，不写入快照")
    p.add_argument("--diff", action="store_true", help="打印与上一版本的逐接口变化")
    p.set_defaults(func=_cmd_catalog_import)

    p = sub.add_parser("validate", help="校验一个插件目录")
    p.add_argument("--dir", required=True)
    p.add_argument("--usp-version", default="", help="按指定 USP 版本目录校验（默认最新版本）")
    p.set_defaults(func=_cmd_validate)

    p = sub.add_parser("smoke", help="对插件目录跑 Mock 冒烟")
    p.add_argument("--dir", required=True)
    p.add_argument("--cycles", type=int, default=2)
    p.add_argument("--scenario", default="auto", choices=["auto", "full_empty_trigger", "basic"])
    p.add_argument("--usp-version", default="", help="按指定 USP 版本目录冒烟（默认最新版本）")
    p.set_defaults(func=_cmd_smoke)

    for name in ("run", "demo"):
        p = sub.add_parser(name, help="运行插件开发 Agent" + ("（内置示例需求）" if name == "demo" else ""))
        if name == "run":
            p.add_argument("--requirement", default="")
            p.add_argument("--requirement-file", default="")
            p.add_argument("--out", required=True)
        else:
            p.add_argument("--case", choices=["tos", "flow"], default="tos",
                           help="tos=示例案例（产品接口）；flow=示例案例（编排版接口）")
            p.add_argument("--out", default=None)
        p.add_argument("--usp-version", default="", help="目标 USP 版本目录（默认最新版本）")
        p.add_argument("--max-steps", type=int, default=45)
        p.add_argument("--clean", action="store_true", help="先清空 out 目录（仅允许 plugin_agent/ 内）")
        p.add_argument("--quiet", action="store_true")
        p.set_defaults(func=_cmd_demo if name == "demo" else _cmd_run)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

"""USP 日志按时间窗 / 车号 / 任务号拉取（CLI，只读）。

流程：
  1. 取 SSH 配置：--env-id 走后端 usp_env（复用开发者模式已配置的 SSH），或 --ssh-host 等命令行直连
  2. SSH 执行 remote_window_extract.py：脚本经 stdin 送入容器（docker exec -i ... python3 -），不落盘，不需清理
  3. 解析远端返回的 JSON，写本地目录：summary.md（摘要）+ 每来源 *.log（命中原文）+ result.json（机器可读）

全程只读：远端脚本只 open 读源文件，不写不删。
本地运行示例（在仓库根目录）：
  .venv\\Scripts\\python.exe -m ai.agents.AiTaskPlatform.server_pull.pull_usp_window --env-id 1 \\
      --start "2026-12-03 22:20" --end "2026-12-03 22:25" --vehicle XQE-2
  .venv\\Scripts\\python.exe -m ai.agents.AiTaskPlatform.server_pull.pull_usp_window --env-id 1 \\
      --snapshot-at "2026-12-03 22:24:30" --vehicle XQE-2
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import shlex
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ai.agents.AiTaskPlatform.server_pull.remote_exec import (  # noqa: F401  (再导出，保持旧接口)
    DEFAULT_SOURCES,
    DEFAULT_SSH_TIMEOUT_S,
    CommandRunner,
    SshRunner,
    build_remote_args,
    build_remote_command,
    load_remote_script,
    parse_result,
    resolve_env_config,
    run_remote,
)


# ───────────────────────── 配置 ─────────────────────────

def direct_config(args: argparse.Namespace) -> Dict[str, Any]:
    """命令行直连：密码从环境变量读，不通过参数传，避免进入 shell 历史。"""
    pwd = os.environ.get(args.ssh_password_env, "") if args.ssh_password_env else ""
    return {
        "host": args.ssh_host,
        "port": args.ssh_port,
        "user": args.ssh_user,
        "password": pwd,
        "key_path": args.ssh_key or "",
        "connect_timeout": 8.0,
        "docker_container": args.docker_container or "",
        "docker_sudo": args.docker_sudo,
    }


# ───────────────────────── 输出 ─────────────────────────

def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "source"


def _short_path(path: str) -> str:
    """保留最后两级（目录/文件名），区分 algo 各服务下同名的 debug_logs.log。"""
    parts = (path or "").replace("\\", "/").rstrip("/").split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else path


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


def render_summary(res: Dict[str, Any]) -> str:
    if not res.get("ok"):
        parts = ["# USP 日志拉取失败", "", f"- 错误：{res.get('error')}"]
        if res.get("stderr_tail"):
            parts += ["- 远端 stderr 尾部：", "```", str(res["stderr_tail"]), "```"]
        return "\n".join(parts) + "\n"
    lines: List[str] = []
    mode = res.get("mode")
    lines.append("# USP 日志拉取摘要")
    lines.append("")
    lines.append(f"- 模式：{'窗口' if mode == 'window' else '快照（车态还原）'}")
    lines.append("- 时间基准：容器本地时间（CST，UTC+8）。数据库里的 UTC 时间需要先转换。")
    lines.append(f"- 远端耗时：{res.get('elapsed_ms')} ms")
    if mode == "window":
        w = res.get("window", {})
        sel = res.get("selectors", {})
        lines.append(f"- 时间窗：`{w.get('start')}` ~ `{w.get('end')}`")
        lines.append(f"- 车号：{', '.join(sel.get('vehicle') or []) or '未指定'}；"
                     f"任务号：{', '.join(sel.get('task') or []) or '未指定'}")
        lines.append(f"- 回传：{_fmt_mb(int(res.get('returned_bytes') or 0))}")
        if res.get("excludes"):
            lines.append(f"- 默认排除（噪声）：{'; '.join('`%s`' % x for x in res['excludes'])}")
        lines.append("")
        lines.append("## 各来源")
        lines.append("")
        lines.append("| 来源 | 命中 | 回传 | 截断 |")
        lines.append("|---|---|---|---|")
        for name, s in (res.get("sources") or {}).items():
            lines.append(f"| {name} | {s.get('count')} | {s.get('returned')} | {'是' if s.get('truncated') else '否'} |")
        lines.append("")
        lines.append("## 注意事项")
        lines.append("")
        notes = window_notes(res)
        lines.extend(notes or ["- 无"])
        lines.append("")
        manifest = res.get("manifest") or []
        if manifest:
            lines.append("## 扫描文件（最多列 40 个）")
            lines.append("")
            lines.append("| 来源 | 文件 | 大小 | 扫描行 | 首条时间 | 末条时间 | 命中 |")
            lines.append("|---|---|---|---|---|---|---|")
            for m in manifest[:40]:
                lines.append(
                    f"| {m.get('source')} | `{_short_path(m.get('file', ''))}` | {_fmt_mb(int(m.get('size') or 0))} "
                    f"| {m.get('lines_scanned')} | {m.get('first_ts')} | {m.get('last_ts')} | {m.get('hits')} |"
                )
            lines.append("")
        lines.append("各来源原文见同目录下的 `<来源>.log`。")
    else:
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


def write_output(res: Dict[str, Any], out_dir: str) -> Path:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    if res.get("mode") == "window":
        for name, src in (res.get("sources") or {}).items():
            body = "\n".join(src.get("entries") or [])
            (out / f"{_safe_name(name)}.log").write_text(body + ("\n" if body else ""), encoding="utf-8")
    (out / "summary.md").write_text(render_summary(res), encoding="utf-8")
    return out


def default_out_dir(vehicles: Sequence[str], tasks: Sequence[str]) -> str:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = "-".join(list(vehicles) + [f"task{t}" for t in tasks]) or "all"
    return os.path.join("usp_pull_out", f"{stamp}_{_safe_name(tag)}")


# ───────────────────────── 入口 ─────────────────────────

def _parse_cli(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="USP 日志只读拉取（窗口 / 车号 / 任务号 / 快照）")
    src = p.add_argument_group("连接（二选一）")
    src.add_argument("--env-id", type=int, help="后端 usp_env 的 id（复用开发者模式的 SSH 配置）")
    src.add_argument("--ssh-host", help="直连：SSH 主机")
    src.add_argument("--ssh-port", type=int, default=22)
    src.add_argument("--ssh-user", default="")
    src.add_argument("--ssh-key", default="", help="直连：私钥路径")
    src.add_argument("--ssh-password-env", default="", help="直连：密码所在的环境变量名")
    src.add_argument("--docker-container", default="", help="USP 所在容器名，如 usp_app；留空则在宿主机直接执行")
    src.add_argument("--docker-sudo", action="store_true")

    w = p.add_argument_group("选择器")
    w.add_argument("--start", help="窗口开始 YYYY-MM-DD HH:MM[:SS]")
    w.add_argument("--end", help="窗口结束 YYYY-MM-DD HH:MM[:SS]")
    w.add_argument("--vehicle", action="append", default=[], help="车号，可重复")
    w.add_argument("--task", action="append", default=[], help="任务号 / 原子任务号，可重复")
    w.add_argument("--sources", default=DEFAULT_SOURCES,
                   help="逗号分隔：base.task,base.robot,base.web,base.mqtt,base.socket,algo,algo:NAME,"
                        "device,storage,taskflow,map,monitor,robot_adapter,data_analysis,simulator_platform,"
                        "stderr,mod:<模块名>（任意模块，真实现场用 --discover 查看），discovered（全部模块），all"
                        "（base.socket 单行可达 2MB，窄窗口才用）")
    w.add_argument("--exclude", action="append", default=[], help="额外排除的正则，可重复")
    w.add_argument("--raw", action="store_true", help="不应用默认噪声排除")
    w.add_argument("--max-bytes", type=int, default=None, help="单次回传上限（默认 1.5MB）")

    s = p.add_argument_group("快照（车态还原）")
    s.add_argument("--snapshot-at", help="还原该时刻车辆状态，如 2026-12-03 22:24:30")
    s.add_argument("--lookback-min", type=int, default=None, help="快照向前回看分钟数（默认 10）")

    p.add_argument("--out-dir", default="", help="输出目录（默认 ./usp_pull_out/<时间>_<车号>）")
    p.add_argument("--timeout", type=float, default=DEFAULT_SSH_TIMEOUT_S, help="远端执行超时秒数")
    p.add_argument("--discover", action="store_true",
                   help="只读盘点平台清单（各模块日志、时间戳格式、首尾时间），输出 inventory.md")
    return p.parse_args(argv)


def _load_cfg(a: argparse.Namespace):
    """返回 (cfg, 错误信息)。--env-id 走后端 usp_env，--ssh-host 直连。"""
    if a.env_id is not None:
        cfg = asyncio.run(resolve_env_config(a.env_id))
    elif a.ssh_host:
        cfg = direct_config(a)
    else:
        return None, "错误：请指定 --env-id 或 --ssh-host"
    if not cfg.get("host") or not cfg.get("user"):
        return None, "错误：SSH 配置不完整（host/user）"
    return cfg, None


def render_inventory(res: Dict[str, Any]) -> str:
    """平台清单：每个模块的目录、supervisor 登记情况、时间戳格式与文件首尾时间。"""
    if not res.get("ok"):
        return f"# USP 平台清单失败\n\n- 错误：{res.get('error')}\n"
    lines: List[str] = ["# USP 平台日志清单（--discover）", ""]
    lines.append(f"- 根目录：`{res.get('root')}`")
    progs = res.get("supervisor_programs") or []
    lines.append(f"- supervisor 登记的程序（{len(progs)} 个）：{', '.join(progs) or '无'}")
    unmapped = res.get("unmapped_programs") or []
    if unmapped:
        lines.append(f"- 未对应任何日志模块的 supervisor 程序：{', '.join(unmapped)}（日志可能在 /usp_algorithm_logs 或 stderr 中，需人工确认）")
    arch = res.get("archives") or {}
    if arch:
        lines.append("- 历史归档（`log_archive`，在线日志轮转掉之后的数据在这里，整目录 tar.gz，需另行解包）：")
        for name, a in sorted(arch.items()):
            lines.append(f"  - {name}：{a.get('count')} 份，{a.get('oldest')} ~ {a.get('newest')}，"
                         f"共 {_fmt_mb(int(a.get('total_bytes') or 0))}")
    lines.append("")
    lines.append("| 模块 | supervisor 程序 | 日志文件数 | 时间戳格式 | 日志目录 |")
    lines.append("|---|---|---|---|---|")
    for m in res.get("modules") or []:
        sup = ", ".join(m.get("supervised_programs") or []) or "（未登记，可能是备份/历史目录）"
        fmts = ", ".join(m.get("ts_formats") or []) or "—"
        dirs = ", ".join(f"`{d}`" for d in m.get("log_dirs") or [])
        lines.append(f"| {m['module']} | {sup} | {m.get('file_count')} | {fmts} | {dirs} |")
    for m in res.get("modules") or []:
        files = m.get("files") or []
        total = m.get("file_count") or len(files)
        lines += ["", f"## {m['module']}（共 {total} 个文件" + (f"，仅列出末条时间最新的 {len(files)} 个" if total > len(files) else "") + "）",
                  "", "| 文件 | 大小 | 时间戳格式 | 首条时间 | 末条时间 |", "|---|---|---|---|---|"]
        for f in files:
            lines.append(f"| `{_short_path(f['file'])}` | {_fmt_mb(int(f.get('size') or 0))} | {f.get('ts_format')} "
                         f"| {f.get('first_ts') or '—'} | {f.get('last_ts') or '—'} |")
    lines += ["", "注：时间戳格式为 `none` 的文件无法按时间窗过滤（会被跳过并在拉取结果中列出），"
                  "需要现场确认其时间写法后再决定如何接入。"]
    return "\n".join(lines) + "\n"


def _main_discover(a: argparse.Namespace) -> int:
    cfg, err = _load_cfg(a)
    if err:
        print(err, file=sys.stderr)
        return 2
    res = run_remote(
        SshRunner(cfg), ["--discover"],
        docker_container=cfg.get("docker_container", ""),
        docker_sudo=bool(cfg.get("docker_sudo")),
        timeout=a.timeout,
    )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = Path(a.out_dir or os.path.join("usp_pull_out", f"{stamp}_discover"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "inventory.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "inventory.md").write_text(render_inventory(res), encoding="utf-8")
    if not res.get("ok"):
        print(f"失败：{res.get('error')}。详情见 {out / 'inventory.md'}", file=sys.stderr)
        return 1
    print(f"平台清单：{out / 'inventory.md'}（{len(res.get('modules') or [])} 个模块）")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    a = _parse_cli(argv)
    if a.discover:
        return _main_discover(a)
    if a.snapshot_at and (a.start or a.end):
        print("错误：快照模式与窗口模式不能同时指定", file=sys.stderr)
        return 2
    if not a.snapshot_at and not (a.start and a.end):
        print("错误：需要 --start/--end（窗口模式）或 --snapshot-at（快照模式）", file=sys.stderr)
        return 2
    if a.snapshot_at and not a.vehicle:
        print("错误：快照模式需要 --vehicle", file=sys.stderr)
        return 2

    cfg, err = _load_cfg(a)
    if err:
        print(err, file=sys.stderr)
        return 2

    args = build_remote_args(
        start=a.start, end=a.end, snapshot_at=a.snapshot_at,
        vehicles=a.vehicle, tasks=a.task, sources=a.sources,
        excludes=a.exclude, raw=a.raw, lookback_min=a.lookback_min, max_bytes=a.max_bytes,
    )
    t0 = time.time()
    res = run_remote(
        SshRunner(cfg), args,
        docker_container=cfg.get("docker_container", ""),
        docker_sudo=bool(cfg.get("docker_sudo")),
        timeout=a.timeout,
    )
    wall = round((time.time() - t0) * 1000)

    out_dir = a.out_dir or default_out_dir(a.vehicle, a.task)
    if not res.get("ok"):
        out = write_output(res, out_dir)
        print(f"失败：{res.get('error')}（wall {wall} ms）。详情见 {out / 'result.json'}", file=sys.stderr)
        return 1
    out = write_output(res, out_dir)
    print(f"完成：{out}（远端 {res.get('elapsed_ms')} ms，总耗时 {wall} ms）")
    print(f"摘要：{out / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

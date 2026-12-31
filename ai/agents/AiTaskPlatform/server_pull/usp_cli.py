"""USP 只读取证。构建方式 python usp_cli.py --pack usp.pyz，现场只需 Python 3.9+。"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from . import ray_actor_status, remote_exec, usp_live_probe
    from .redact import redact_text
else:  # 直接运行时来自同目录，pack() 将这四个模块放在 usp.pyz 根目录。
    import ray_actor_status  # import-audit: allow
    import remote_exec  # import-audit: allow
    import usp_live_probe  # import-audit: allow
    from redact import redact_text  # import-audit: allow

SCRIPTS = {"logs": "remote_window_extract.py", "actors": "ray_actor_status_remote.py"}
SOURCES = {"actors": "Ray GCS / named actors", "live": "Ray robot state",
           "snapshot": "MQTT state / DYNAMIC_MAP", "discover": "USP inventory"}


def evidence(operation, args, container, sudo, result):
    """只记录实际传入探针的参数，不序列化连接配置或现场原文。"""
    mode = result.get("mode", operation) if operation == "logs" else operation
    info = {"mode": mode, "operation": operation,
            "source": result.get("source") or SOURCES.get(mode) or result.get("sources_requested") or "USP logs",
            "collected_at": datetime.now(timezone.utc).isoformat()}
    if mode in ("window", "snapshot", "latest"):
        rows = list(result.get("manifest") or []) + list((result.get("groups") or {}).values())
        rows.extend(result[k] for k in ("mqtt_state", "dynamic_map") if result.get(k))
        files = list(dict.fromkeys(redact_text(row["file"])[0] for row in rows if row.get("file")))
        info.update(files=files[:20], file_count=len(files), missing=result.get("missing_sources", []),
                    partial=bool(result.get("time_budget_exhausted") or result.get("unsupported_files")
                                 or result.get("untimestamped_files") or result.get("missing_sources")
                                 or any(row.get("partial") for row in rows)
                                 or any(s.get("truncated") for s in (result.get("sources") or {}).values())))
    target = (["--sudo"] if sudo else []) + ["--container", container] if container else ["--host"]
    argv = [*target, operation, *args]
    if any(not a.isprintable() or "```" in a or redact_text(a)[1] for a in argv):
        return info
    if any((flag, val) in BINDINGS for flag, val in zip(args, args[1:])):
        return info  # 字面查询值与管道占位符冲突，不生成会等待 stdin 的命令。
    return dict(info, container=container, args=list(args),
                command=shlex.join(["python3", "./usp.pyz", *argv]))


BINDINGS = {("--vehicle", "@vehicle"), ("--task", "@task")}


def bind(args, previous, container):
    """只允许从上一步结构化结果取标识，不解释来自日志的命令或表达式。"""
    if previous.get("ok") is not True or previous.get("evidence", {}).get("container") != container:
        raise ValueError("上一步未成功或目标不一致")
    data = previous["data"]
    fields = {"--vehicle": data.get("vehicle") or data.get("robot_id"), "--task": data.get("task_id")}
    args = list(args)
    for i, flag in enumerate(args[:-1]):
        if (flag, args[i + 1]) in BINDINGS:
            value = fields[flag]
            if value is None or not re.fullmatch(r"[\w][\w.:-]{0,127}", str(value)):
                raise ValueError("上一步没有可用标识 " + flag)
            args[i + 1] = str(value)
    return args


def pack(path):
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as archive:
        archive.write(__file__, "__main__.py")
        for name in (*SCRIPTS.values(), "remote_exec.py", "ray_actor_status.py", "usp_live_probe.py", "redact.py"):
            archive.write(Path(__file__).with_name(name), name)


def run(opts):
    container, op, args = opts.container or "", opts.operation, opts.args
    if not opts.host and not re.fullmatch(r"[\w][\w.-]*", container):
        raise ValueError("容器名无效")
    if opts.host and opts.sudo:
        raise ValueError("--sudo 只适用于 Docker")
    if any(pair in BINDINGS for pair in zip(args, args[1:])):
        args = bind(args, json.load(sys.stdin), container)
    cmd = (["sudo"] if opts.sudo else []) + ["docker", "exec", "-i", container] if container else []
    if op == "live":
        p = argparse.ArgumentParser(allow_abbrev=False)
        p.add_argument("--workdir", required=True)
        p.add_argument("--vehicle", default="")
        p.add_argument("--map", default="")
        a = p.parse_args(args)
        cmd += usp_live_probe.probe_argv(a.workdir, a.vehicle, a.map)
        script = usp_live_probe._REMOTE_SCRIPT.encode()
    else:
        if op == "logs" and sum(k.split("=")[0] in ("--start", "--latest", "--snapshot-at", "--discover") for k in args) != 1:
            raise ValueError("请指定一种日志模式 --start/--end、--latest、--snapshot-at 或 --discover")
        if hasattr(__loader__, "archive"):
            with zipfile.ZipFile(__loader__.archive) as archive:
                script = archive.read(SCRIPTS[op])
        else:
            script = Path(__file__).with_name(SCRIPTS[op]).read_bytes()
        python = "python3" if container else sys.executable
        cmd += [ray_actor_status.DEFAULT_PYTHON if op == "actors" else python, "-B", "-", *args]
    proc = subprocess.run(cmd, input=script, capture_output=True, timeout=120)
    out = proc.stdout.decode(errors="replace")
    if not out.strip():
        raise RuntimeError(proc.stderr.decode(errors="replace")[-400:] or "没有探针输出")
    if op == "live":
        data = usp_live_probe.parse_summary(out, a.vehicle)
    else:
        data = remote_exec.parse_result(out)
    return {"ok": bool(data.get("ok")) and proc.returncode == 0, "error": data.get("error") or (
            f"probe exit {proc.returncode}" if proc.returncode else None),
            "evidence": evidence(op, args, container, opts.sudo, data), "data": data}


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--pack" and not hasattr(__loader__, "archive"):
        pack(sys.argv[2])
        return 0
    p = argparse.ArgumentParser(description="logs --latest / --start ... --end ... / --snapshot-at ... / --discover | "
                                "actors [--name ...] | live --workdir ... [--vehicle ...]。"
                                "管道可传 --vehicle @vehicle 或 --task @task。", allow_abbrev=False)
    target = p.add_mutually_exclusive_group(required=True)
    target.add_argument("--container")
    target.add_argument("--host", action="store_true")
    p.add_argument("--sudo", action="store_true", help="使用 sudo docker")
    p.add_argument("operation", choices=[*SCRIPTS, "live"])
    p.add_argument("args", nargs=argparse.REMAINDER)
    opts = p.parse_args()
    try:
        result = run(opts)
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, KeyError, AttributeError, TypeError) as exc:
        result = {"ok": False, "error": redact_text(str(exc))[0], "data": None, "evidence": None}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

"""USP 算法层 Ray actor 存活查询（CLI，只读，不依赖 Dashboard）。

回答工程师的问题，例如：「算法的 DYNAMIC-MAP actor 现在还活着吗？」

  .venv\\Scripts\\python.exe -m ai.agents.AiTaskPlatform.server_pull.ray_actor_status --env-id <usp_env id>
  .venv\\Scripts\\python.exe -m ai.agents.AiTaskPlatform.server_pull.ray_actor_status --env-id <id> --all

查询方式（远端脚本 ray_actor_status_remote.py，用算法环境 Python 执行）：
  - 命名 actor 与 namespace：GCS
  - 判活：ray.get_actor + __ray_ready__ ping（超时即判失败）
  - 死亡原因、未命名 actor：GCS actor 表
全程只读，不 kill 也不重启任何 actor。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ai.agents.AiTaskPlatform.server_pull.pull_usp_window import (
    DEFAULT_SSH_TIMEOUT_S,
    SshRunner,
    direct_config,
    resolve_env_config,
    run_remote,
)

_SCRIPT_PATH = Path(__file__).with_name("ray_actor_status_remote.py")
DEFAULT_PYTHON = "/opt/conda-envs/usp-algorithm/bin/python"  # 算法环境，ray 在这里
# 默认只关心的关键 actor（子串匹配），--all 看全部命名 actor
KEY_NAME_HINTS = [
    "DYNAMIC-MAP-SERVICES-ACTOR",
    "TMS-SERVICES-ACTOR",
    "TASK-MANAGER-SERVICES-ACTOR",
    "AI-SERVICES-ACTOR",
    "MAP-PREPROCESS-SERVICES-ACTOR",
    "PROGRESS-COLLECTOR",
    "LOAD_LEVEL_DISPATCHER",
]


def load_remote_script() -> bytes:
    return _SCRIPT_PATH.read_bytes()


def build_remote_args(address: str, names: Sequence[str], timeout: float) -> List[str]:
    args = ["--address", address, "--timeout", str(timeout)]
    for n in names:
        args += ["--name", n]
    return args


def _mark(ok: Optional[bool]) -> str:
    return "✅" if ok is True else ("❌" if ok is False else "—")


def render_markdown(res: Dict[str, Any], key_hints: Sequence[str] = KEY_NAME_HINTS, show_all: bool = False) -> str:
    lines: List[str] = ["# Ray actor 存活查询", ""]
    if not res.get("ok"):
        lines += [f"- 查询失败：{res.get('error') or 'unknown'}"]
        if res.get("stderr_tail"):
            lines += ["- 远端 stderr 尾部：", "```", str(res["stderr_tail"]), "```"]
        return "\n".join(lines) + "\n"

    actors = res.get("named_actors") or []
    if not show_all:
        actors = [a for a in actors if any(h in (a.get("name") or "") for h in key_hints)]
    lines.append(f"- Ray {res.get('ray_version')}，集群地址 `{res.get('address')}`")
    nodes = res.get("nodes") or []
    if nodes:
        alive = sum(1 for n in nodes if n.get("alive"))
        lines.append(f"- 节点：{alive}/{len(nodes)} 存活")
    if res.get("gcs_state_count"):
        lines.append(f"- GCS actor 状态统计：{res['gcs_state_count']}")
    lines.append("")

    # 关键 actor 缺失检查（只对默认关键名单有意义）
    if not show_all:
        present = [(a.get("name") or "") for a in res.get("named_actors") or []]
        for h in key_hints:
            if not any(h in p for p in present):
                lines.append(f"> ⚠️ 未找到命名 actor：`{h}`（可能未启动或已被销毁）")
        lines.append("")

    lines.append("| Actor | namespace | 判活(ping) | GCS 状态 | 说明 |")
    lines.append("|---|---|---|---|---|")
    for a in sorted(actors, key=lambda x: (x.get("name") or "")):
        ping = a.get("ping")
        ok = True if ping == "ok" else (False if ping == "fail" else None)
        states = ",".join(a.get("gcs_states") or []) or "—"
        note = (a.get("ping_error") or "")[:120].replace("|", "/")
        lines.append(f"| `{a.get('name')}` | `{a.get('namespace')}` | {_mark(ok)} {ping or '—'} | {states} | {note} |")
    if not actors:
        lines.append("| （无） | | | | |")
    lines.append("")

    dead = res.get("gcs_dead") or []
    if dead:
        lines.append(f"## GCS 中非 ALIVE 的 actor（最多 {len(dead)} 条）")
        lines.append("")
        for d in dead[:10]:
            reason = (d.get("death") or "").replace("\n", " ")[:160]
            lines.append(f"- `{d.get('name') or '(未命名)'}` {d.get('state')} {d.get('class') or ''}：{reason}")
        lines.append("")
    if res.get("gcs_error"):
        lines.append(f"> GCS actor 表查询失败（不影响判活结果）：{res['gcs_error']}")
    return "\n".join(lines) + "\n"


def _parse_cli(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="USP 算法层 Ray actor 存活查询（只读，不依赖 Dashboard）")
    src = p.add_argument_group("连接（二选一）")
    src.add_argument("--env-id", type=int, help="后端 usp_env 的 id")
    src.add_argument("--ssh-host")
    src.add_argument("--ssh-port", type=int, default=22)
    src.add_argument("--ssh-user", default="")
    src.add_argument("--ssh-key", default="")
    src.add_argument("--ssh-password-env", default="", help="密码所在的环境变量名")
    src.add_argument("--docker-container", default="usp_app", help="USP 容器名；留空则宿主机执行")
    src.add_argument("--docker-sudo", action="store_true")

    q = p.add_argument_group("查询")
    q.add_argument("--address", default="auto", help="ray 集群地址，默认 auto")
    q.add_argument("--python", default=DEFAULT_PYTHON, help="算法环境 Python（需能导入 ray）")
    q.add_argument("--name", action="append", default=[], help="只看名字包含该子串的 actor，可重复")
    q.add_argument("--all", action="store_true", help="看全部命名 actor，不只看关键 actor")
    q.add_argument("--judge-timeout", type=float, default=10.0, help="单个 actor 判活超时秒数")
    q.add_argument("--timeout", type=float, default=DEFAULT_SSH_TIMEOUT_S, help="SSH 执行超时秒数")
    q.add_argument("--out-dir", default="", help="若指定，同时写 ray_actors.md 与 ray_actors.json")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    a = _parse_cli(argv)
    if a.env_id is not None:
        cfg = asyncio.run(resolve_env_config(a.env_id))
    elif a.ssh_host:
        cfg = direct_config(a)
    else:
        print("错误：请指定 --env-id 或 --ssh-host", file=sys.stderr)
        return 2
    if not cfg.get("host") or not cfg.get("user"):
        print("错误：SSH 配置不完整（host/user）", file=sys.stderr)
        return 2

    # 远端只判活需要的 actor：--all 不过滤；--name 用自定义；默认用关键名单（避免无谓的 ping 超时）
    names = [] if a.all else (a.name or KEY_NAME_HINTS)
    args = build_remote_args(a.address, names, a.judge_timeout)
    res = run_remote(
        SshRunner(cfg), args,
        docker_container=cfg.get("docker_container", ""),
        docker_sudo=bool(cfg.get("docker_sudo")),
        timeout=a.timeout,
        python_bin=a.python,
        script=load_remote_script(),
    )
    md = render_markdown(res, key_hints=(a.name or KEY_NAME_HINTS), show_all=a.all)
    print(md)
    if a.out_dir:
        out = Path(a.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "ray_actors.md").write_text(md, encoding="utf-8")
        (out / "ray_actors.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())

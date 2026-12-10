"""Ray Actor 只读查询的远端脚本和结果渲染。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_SCRIPT_PATH = Path(__file__).with_name("ray_actor_status_remote.py")
DEFAULT_PYTHON = "/opt/conda-envs/usp-algorithm/bin/python"  # 算法环境，ray 在这里
# 默认查询的关键 Actor（按名称包含关系匹配）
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

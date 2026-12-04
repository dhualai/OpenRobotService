"""USP 远程执行底层（只读）：命令组装、SSH 执行、结果解析、环境 SSH 配置。

供 CLI（pull_usp_window / ray_actor_status）与服务层（usp_ops）共用。
脚本经 base64 走 stdin，不在目标机落盘；输出是单行 JSON，容忍 docker / wsl 的告警行。
"""
from __future__ import annotations

import base64
import json
import shlex
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

_SCRIPT_PATH = Path(__file__).with_name("remote_window_extract.py")
DEFAULT_SOURCES = "base.task,base.robot,base.mqtt,algo"
DEFAULT_SSH_TIMEOUT_S = 180.0


# ───────────────────────── 远端命令 ─────────────────────────

def load_remote_script() -> bytes:
    return _SCRIPT_PATH.read_bytes()


def build_remote_args(
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    snapshot_at: Optional[str] = None,
    vehicles: Sequence[str] = (),
    tasks: Sequence[str] = (),
    sources: Optional[str] = DEFAULT_SOURCES,
    excludes: Sequence[str] = (),
    raw: bool = False,
    lookback_min: Optional[int] = None,
    max_bytes: Optional[int] = None,
    time_budget_s: Optional[float] = None,
    keywords: Sequence[str] = (),
    anchor: Optional[str] = None,
    latest: bool = False,
) -> List[str]:
    """组装传给 remote_window_extract.py 的参数列表（最新模式 / 窗口模式 / 快照模式三选一）。"""
    args: List[str] = []
    if latest:
        args.append("--latest")
        if sources:
            args += ["--sources", sources]
    elif snapshot_at:
        args += ["--snapshot-at", snapshot_at]
        if lookback_min is not None:
            args += ["--lookback-min", str(lookback_min)]
    else:
        if not (start and end):
            raise ValueError("窗口模式需要 start 与 end")
        args += ["--start", start, "--end", end]
        if sources:
            args += ["--sources", sources]
        if anchor:
            args += ["--anchor", anchor]
    for v in vehicles:
        args += ["--vehicle", v]
    for t_ in tasks:
        args += ["--task", t_]
    for k in keywords:
        args += ["--keyword", k]
    for x in excludes:
        args += ["--exclude", x]
    if raw:
        args.append("--raw")
    if max_bytes:
        args += ["--max-bytes", str(max_bytes)]
    if time_budget_s and not snapshot_at and not latest:
        args += ["--time-budget-s", str(time_budget_s)]
    return args


def build_remote_command(
    args: Sequence[str],
    *,
    docker_container: str = "",
    docker_sudo: bool = False,
    python_bin: str = "python3",
    script: Optional[bytes] = None,
) -> str:
    """生成一条远端 shell 命令：base64 解码脚本 → 管道进容器的 python 执行。

    脚本不落盘：base64 经 stdin 直接喂给 `<python_bin> -`，避免在目标机留下临时文件。
    script 缺省时使用 remote_window_extract.py；ray 查询等其它脚本可传入自己的字节内容。
    """
    body = load_remote_script() if script is None else script
    b64 = base64.b64encode(body).decode("ascii")
    py = f"{python_bin} - " + " ".join(shlex.quote(a) for a in args)
    if docker_container:
        docker = "sudo docker" if docker_sudo else "docker"
        py = f"{docker} exec -i {shlex.quote(docker_container)} {py}"
    return f"printf '%s' {shlex.quote(b64)} | base64 -d | {py}"


def parse_result(stdout: str) -> Dict[str, Any]:
    """远端可能夹杂 docker/wsl 的告警行，取最后一行以 { 开头的 JSON。"""
    lines = [ln for ln in (stdout or "").splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError(f"远端无 JSON 输出，stdout 尾部: {(stdout or '')[-300:]!r}")
    data = json.loads(lines[-1])
    if not isinstance(data, dict):
        raise RuntimeError("远端返回的不是 JSON 对象")
    return data


class CommandRunner:
    """执行远端命令的抽象：返回 (exit_code, stdout, stderr)。"""

    def run(self, cmd: str, timeout: float) -> tuple:  # pragma: no cover - 接口
        raise NotImplementedError


class SshRunner(CommandRunner):
    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def run(self, cmd: str, timeout: float) -> tuple:
        from ai.agents.AiTaskPlatform.server_pull.ssh_client import SshClient

        c = self.cfg
        with SshClient(
            host=c["host"],
            port=int(c.get("port") or 22),
            username=c.get("user") or "",
            password=c.get("password") or "",
            private_key_path=c.get("key_path") or "",
            connect_timeout=float(c.get("connect_timeout") or 8.0),
        ) as ssh:
            return ssh.run(cmd, timeout=timeout)


def run_remote(
    runner: CommandRunner,
    args: Sequence[str],
    *,
    docker_container: str = "",
    docker_sudo: bool = False,
    timeout: float = DEFAULT_SSH_TIMEOUT_S,
    python_bin: str = "python3",
    script: Optional[bytes] = None,
) -> Dict[str, Any]:
    cmd = build_remote_command(args, docker_container=docker_container, docker_sudo=docker_sudo,
                               python_bin=python_bin, script=script)
    try:
        code, out, err = runner.run(cmd, timeout)
    except Exception as e:  # noqa: BLE001 — 超时 / 连接失败 / 认证失败：返回失败结果，不抛给调用方
        kind = "timeout" if isinstance(e, TimeoutError) else type(e).__name__
        return {"ok": False, "error": f"runner_failed: {kind}: {str(e)[:200]}", "timeout": kind == "timeout"}
    try:
        res = parse_result(out)
    except Exception as e:  # noqa: BLE001 — 解析失败要把 stderr 带回去，方便定位
        return {"ok": False, "error": f"parse_failed exit={code}: {e}", "stderr_tail": (err or "")[-400:]}
    res["_exit_code"] = code
    if err and err.strip():
        res["stderr_tail"] = err.strip()[-400:]
    return res


# ───────────────────────── 配置 ─────────────────────────

async def resolve_env_config(env_id: int) -> Dict[str, Any]:
    """经后端 usp_env 取 SSH 配置（与开发者模式同一份配置，密码只在服务端解密）。"""
    from ai.agents.AiTaskPlatform.server_pull.env_client import fetch_usp_env_ssh_config

    raw = await fetch_usp_env_ssh_config(int(env_id))
    if not raw:
        raise RuntimeError(f"无法获取 usp_env={env_id} 的 SSH 配置（检查后端与 internal_api_key）")
    auth = (raw.get("ssh_auth_type") or "password").strip().lower()
    return {
        "host": (raw.get("ssh_host") or "").strip(),
        "port": raw.get("ssh_port") or 22,
        "user": (raw.get("ssh_user") or "").strip(),
        "password": "" if auth == "key" else (raw.get("ssh_password") or ""),
        "key_path": (raw.get("ssh_private_key_path") or "").strip() if auth == "key" else "",
        "connect_timeout": raw.get("ssh_connect_timeout_s") or 8.0,
        "docker_container": (raw.get("docker_container") or "").strip(),
        "docker_sudo": bool(raw.get("docker_sudo", False)),
    }

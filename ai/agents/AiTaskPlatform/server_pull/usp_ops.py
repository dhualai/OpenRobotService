"""USP 现场取证服务层（只读）：供 task_agent 的能力（capabilities）与 CLI 共用。

只做四件事，全部返回结构化 dict，**绝不抛异常**（失败是 {"ok": False, "error": ...}）：
  - pull_window      按时间窗 × 车号 / 任务号 × 来源取日志命中
  - vehicle_state_at 还原历史时刻的车态（MQTT state + DYNAMIC_MAP）
  - ray_status       算法层 Ray actor 存活（不依赖 Dashboard）
  - discover         平台清单（含 supervisor 登记、时间戳格式、log_archive 归档）

约束：
  - target 可以是 usp_env 的 id（int，经后端内部接口取 SSH 配置），或已解析好的配置 dict。
  - 同一台目标机同一时间只开一个 SSH 会话（按 host:port 加锁）：调度器会并发派能力，
    不加锁会同时开多条会话去扫同一批大文件。
  - 同步的 paramiko 调用放进线程，不阻塞事件循环。
  - 平台清单进程内缓存（TTL 1 小时）：它只用来给调度器一份可选来源目录，不必每次都盘点。
"""
from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Tuple, Union

from ai.core.logging import get_logger
from ai.agents.AiTaskPlatform.server_pull.host_queue import HostQueueTimeout, gate_for_cfg
from ai.agents.AiTaskPlatform.server_pull.remote_exec import (
    DEFAULT_SOURCES,
    CommandRunner,
    SshRunner,
    build_remote_args,
    resolve_env_config,
    run_remote,
)

logger = get_logger("TASK_AGENT")

Target = Union[int, Dict[str, Any]]

DEFAULT_OP_TIMEOUT_S = 120.0     # 单次 SSH 执行上限（含连接与远端扫描）
_BUDGET_MARGIN_S = 25.0          # 远端扫描预算 = 超时 - 余量，保证脚本能自己收尾并返回「没读完」的说明
INVENTORY_TTL_S = 3600.0

# 测试 / 本地联调注入点：fn(target) -> (runner, cfg)，可同步或 async。生产路径不设置。
_runner_factory: Optional[Callable[[Target], Any]] = None
_inventory_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def set_runner_factory(fn: Optional[Callable[[Target], Any]]) -> None:
    """注入 (runner, cfg) 的来源；传 None 恢复默认。仅测试 / 本地联调使用。"""
    global _runner_factory
    _runner_factory = fn


def clear_inventory_cache() -> None:
    _inventory_cache.clear()


def _fail(error: str, **extra: Any) -> Dict[str, Any]:
    return {"ok": False, "error": error, **extra}


async def _prepare(target: Target) -> Tuple[CommandRunner, Dict[str, Any]]:
    if _runner_factory is not None:
        got = _runner_factory(target)
        if inspect.isawaitable(got):
            got = await got
        return got
    cfg = target if isinstance(target, dict) else await resolve_env_config(int(target))
    if not cfg.get("host") or not cfg.get("user"):
        raise RuntimeError("SSH 配置不完整（host/user）")
    return SshRunner(cfg), cfg


async def execute(
    target: Target,
    args: Sequence[str],
    *,
    python_bin: str = "python3",
    script: Optional[bytes] = None,
    timeout: float = DEFAULT_OP_TIMEOUT_S,
) -> Dict[str, Any]:
    """在目标机（容器内）只读执行远端脚本。绝不抛异常。"""
    t0 = time.time()
    try:
        runner, cfg = await _prepare(target)
    except Exception as e:  # noqa: BLE001 — 取不到配置也是失败结果，调度器据此降级
        return _fail(f"env_config_failed: {type(e).__name__}: {str(e)[:200]}")
    try:
        async with gate_for_cfg(cfg):
            fut = asyncio.ensure_future(asyncio.to_thread(
                run_remote, runner, args,
                docker_container=cfg.get("docker_container", "") or "",
                docker_sudo=bool(cfg.get("docker_sudo")),
                timeout=timeout, python_bin=python_bin, script=script,
            ))
            try:
                res = await asyncio.shield(fut)
            except asyncio.CancelledError:
                # 本运行被取消，但远端命令还在跑：等它退出再让主机名额释放，
                # 否则同一台机会同时开第二条会话（文档「运行与并发」第 4 条）。
                await asyncio.wait([fut])
                if fut.done() and not fut.cancelled():
                    fut.exception()  # 消费异常，避免「未取异常」告警
                raise
    except HostQueueTimeout as e:
        return _fail(f"host_queue_timeout: {e}", retryable=True)
    except Exception as e:  # noqa: BLE001
        return _fail(f"execute_failed: {type(e).__name__}: {str(e)[:200]}")
    res["_wall_ms"] = round((time.time() - t0) * 1000)
    if res.get("ok"):
        from .usp_cli import evidence
        res["_evidence"] = evidence("actors" if script is not None else "logs", args,
                                    cfg.get("docker_container") or "", cfg.get("docker_sudo"), res)
    return res


# ───────────────────────── 四个操作 ─────────────────────────

async def pull_window(
    target: Target,
    *,
    start: str,
    end: str,
    vehicles: Sequence[str] = (),
    tasks: Sequence[str] = (),
    sources: str = DEFAULT_SOURCES,
    excludes: Sequence[str] = (),
    raw: bool = False,
    max_bytes: Optional[int] = None,
    timeout: float = DEFAULT_OP_TIMEOUT_S,
    keywords: Sequence[str] = (),
    anchor: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        args = build_remote_args(
            start=start, end=end, vehicles=vehicles, tasks=tasks, sources=sources,
            excludes=excludes, raw=raw, max_bytes=max_bytes, keywords=keywords, anchor=anchor,
            time_budget_s=max(10.0, timeout - _BUDGET_MARGIN_S),
        )
    except ValueError as e:
        return _fail(f"bad_args: {e}")
    return await execute(target, args, timeout=timeout)


async def latest(
    target: Target,
    *,
    vehicles: Sequence[str] = (),
    tasks: Sequence[str] = (),
    keywords: Sequence[str] = (),
    sources: str = DEFAULT_SOURCES,
    timeout: float = DEFAULT_OP_TIMEOUT_S,
) -> Dict[str, Any]:
    """最新模式：不需要时间点，每个服务最新文件末尾的最后一行与最后命中。"""
    args = build_remote_args(latest=True, sources=sources, vehicles=vehicles, tasks=tasks, keywords=keywords)
    return await execute(target, args, timeout=timeout)


async def vehicle_state_at(
    target: Target,
    *,
    at: str,
    vehicle: str,
    lookback_min: int = 10,
    timeout: float = DEFAULT_OP_TIMEOUT_S,
) -> Dict[str, Any]:
    if not vehicle:
        return _fail("bad_args: 还原车态需要车号")
    args = build_remote_args(snapshot_at=at, vehicles=[vehicle], lookback_min=lookback_min)
    return await execute(target, args, timeout=timeout)


async def ray_status(
    target: Target,
    *,
    names: Sequence[str] = (),
    show_all: bool = False,
    address: str = "auto",
    judge_timeout: float = 10.0,
    timeout: float = DEFAULT_OP_TIMEOUT_S,
) -> Dict[str, Any]:
    from ai.agents.AiTaskPlatform.server_pull import ray_actor_status as R

    # --all 不过滤；--name 用自定义；默认用关键名单（避免对无关 actor 白白 ping 超时）
    want = [] if show_all else (list(names) or list(R.KEY_NAME_HINTS))
    args = R.build_remote_args(address, want, judge_timeout)
    return await execute(target, args, python_bin=R.DEFAULT_PYTHON, script=R.load_remote_script(), timeout=timeout)


def _inventory_key(target: Target) -> str:
    if isinstance(target, dict):
        return f"{target.get('host')}:{target.get('port') or 22}:{target.get('docker_container') or ''}"
    return f"env:{int(target)}"


async def discover(target: Target, *, timeout: float = DEFAULT_OP_TIMEOUT_S) -> Dict[str, Any]:
    return await execute(target, ["--discover"], timeout=timeout)


async def get_inventory(target: Target, *, force: bool = False, ttl: float = INVENTORY_TTL_S) -> Dict[str, Any]:
    """带缓存的平台清单。只缓存成功结果；失败不缓存，下次还会重试。"""
    key = _inventory_key(target)
    hit = _inventory_cache.get(key)
    if hit and not force and time.time() - hit[0] < ttl:
        return hit[1]
    res = await discover(target)
    if res.get("ok"):
        _inventory_cache[key] = (time.time(), res)
    return res


def peek_inventory(target: Target, *, ttl: float = INVENTORY_TTL_S) -> Optional[Dict[str, Any]]:
    """只看缓存，不发 SSH。取证能力顺手附带「还有哪些平台可查」时用，别为了附注多盘点一次。"""
    hit = _inventory_cache.get(_inventory_key(target))
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    return None


def inventory_catalog(inv: Dict[str, Any], *, max_modules: int = 20) -> str:
    """给调度器 / 模型看的平台目录：只有名称与口径，不含日志内容、路径细节。

    未登记 supervisor 的模块（多为备份 / 历史目录）单独标出；有历史归档时提示窗口早于在线日志要看归档。
    """
    if not inv or not inv.get("ok"):
        return ""
    live, other = [], []
    for m in inv.get("modules") or []:
        (live if m.get("supervised") else other).append(m)
    lines = ["可取证的平台来源（来源名写成 mod:<模块名>；base 与 algo 用专用来源）："]
    for m in live[:max_modules]:
        fmts = ",".join(f for f in (m.get("ts_formats") or []) if f != "compressed") or "无时间戳"
        lines.append(f"- mod:{m['module']}（{m.get('file_count')} 个文件，时间格式 {fmts}）")
    if other:
        lines.append("- 未在运行的目录（多为备份 / 历史，默认不查，需要时显式指定）："
                     + "、".join(m["module"] for m in other[:8]))
    arch = inv.get("archives") or {}
    if arch:
        oldest = min(a.get("oldest") or "99999999" for a in arch.values())
        lines.append(f"- 在线日志轮转之后的历史数据在 log_archive 归档里（最早 {oldest}，整目录 tar.gz，本工具不解压读取）")
    return "\n".join(lines)

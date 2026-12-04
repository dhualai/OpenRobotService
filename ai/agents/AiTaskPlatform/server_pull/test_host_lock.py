"""同一台现场机的 SSH 会话串行化：usp_ops 与 usp_live_probe 共用 host_lock。"""
from __future__ import annotations

import asyncio
import threading
import time

from ai.agents.AiTaskPlatform.server_pull import host_lock
from ai.agents.AiTaskPlatform.server_pull import usp_live_probe as P


def test_lock_same_host_shared_different_host_separate():
    async def go():
        a = host_lock.lock_for("10.0.0.1", 22)
        b = host_lock.lock_for("10.0.0.1", 22)
        c = host_lock.lock_for("10.0.0.2", 22)
        return a is b, a is c

    assert asyncio.run(go()) == (True, False)


def test_lock_keyed_by_loop_not_shared_across_asyncio_runs():
    async def get():
        return host_lock.lock_for("10.0.0.1", 22)

    first = asyncio.run(get())
    second = asyncio.run(get())
    assert first is not second  # asyncio.Lock 绑定循环，换循环不能复用


def _fake_cfg(host: str):
    async def fake(env_id):
        return {
            "ssh_host": host, "ssh_user": "u", "export_workdir": "/w",
            "ssh_auth_type": "password", "ssh_password": "x", "ssh_port": 22,
        }
    return fake


def test_probe_sessions_on_same_host_do_not_overlap(monkeypatch):
    active = {"n": 0, "max": 0}
    guard = threading.Lock()

    class FakeSsh:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def run(self, cmd, timeout=None):
            with guard:
                active["n"] += 1
                active["max"] = max(active["max"], active["n"])
            time.sleep(0.05)
            with guard:
                active["n"] -= 1
            return 0, (
                "###USP_LIVE_PROBE_JSON###\n"
                '{"ok": false, "error": "fake"}\n'
                "###USP_LIVE_PROBE_END###"
            ), ""

    monkeypatch.setattr(P, "fetch_usp_env_ssh_config", _fake_cfg("10.0.0.1"))
    monkeypatch.setattr(P, "SshClient", FakeSsh)

    async def go():
        return await asyncio.gather(P.probe_usp_robot_live(1), P.probe_usp_robot_live(2))

    results = asyncio.run(go())
    assert all(r.get("ok") is False for r in results)
    assert active["max"] == 1, "同一台机的两次探测不应同时持有 SSH 会话"


def test_probe_sessions_on_different_hosts_may_overlap(monkeypatch):
    # 不同机器互不阻塞：两把锁各自独立
    async def go():
        return host_lock.lock_for("10.0.0.1", 22) is not host_lock.lock_for("10.0.0.2", 22)

    assert asyncio.run(go()) is True

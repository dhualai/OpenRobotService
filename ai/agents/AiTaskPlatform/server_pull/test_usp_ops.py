"""usp_ops 服务层测试：用假 runner 注入，不连 SSH。

重点：绝不抛异常、同一台机器串行、清单缓存只缓存成功、目录里不泄漏内容。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from ai.agents.AiTaskPlatform.server_pull import usp_ops as U
from ai.agents.AiTaskPlatform.server_pull.remote_exec import CommandRunner

CFG = {"host": "10.0.0.1", "port": 22, "user": "u", "docker_container": "usp_app", "docker_sudo": False}


class FakeRunner(CommandRunner):
    def __init__(self, payload=None, delay=0.0, exc=None):
        self.payload = payload if payload is not None else {"ok": True}
        self.delay, self.exc = delay, exc
        self.cmds = []
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    def run(self, cmd, timeout):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.cmds.append(cmd)
        try:
            if self.delay:
                time.sleep(self.delay)
            if self.exc:
                raise self.exc
            return 0, json.dumps(self.payload) + "\n", ""
        finally:
            with self._lock:
                self.active -= 1


@pytest.fixture(autouse=True)
def _reset():
    U.set_runner_factory(None)
    U.clear_inventory_cache()
    yield
    U.set_runner_factory(None)
    U.clear_inventory_cache()


def _use(runner, cfg=CFG):
    U.set_runner_factory(lambda target: (runner, cfg))
    return runner


def test_pull_window_builds_args_and_returns_parsed_result():
    r = _use(FakeRunner({"ok": True, "mode": "window", "sources": {}}))
    res = asyncio.run(U.pull_window(7, start="2026-12-03 22:20", end="2026-12-03 22:25",
                                    vehicles=["XQE-2"], sources="base.task", timeout=120))
    assert res["ok"] is True and res["mode"] == "window" and "_wall_ms" in res
    cmd = r.cmds[0]
    assert "docker exec -i usp_app" in cmd
    assert "--vehicle" in cmd and "XQE-2" in cmd and "--time-budget-s" in cmd


def test_time_budget_is_below_ssh_timeout_so_script_can_report_incomplete():
    r = _use(FakeRunner())
    asyncio.run(U.pull_window(1, start="2026-12-03 22:20", end="2026-12-03 22:25", timeout=60))
    cmd = r.cmds[0]
    budget = float(cmd.split("--time-budget-s")[1].split()[0].strip("'\""))
    assert budget < 60  # 远端预算必须小于 SSH 超时，脚本才有机会自己说明「没读完」


def test_pull_window_bad_args_do_not_raise():
    _use(FakeRunner())
    res = asyncio.run(U.pull_window(1, start="", end=""))
    assert res["ok"] is False and "bad_args" in res["error"]


def test_vehicle_state_requires_vehicle():
    _use(FakeRunner())
    res = asyncio.run(U.vehicle_state_at(1, at="2026-12-03 22:24", vehicle=""))
    assert res["ok"] is False and "车号" in res["error"]


def test_vehicle_state_sends_snapshot_args():
    r = _use(FakeRunner({"ok": True, "mode": "snapshot"}))
    res = asyncio.run(U.vehicle_state_at(1, at="2026-12-03 22:24:30", vehicle="XQE-2", lookback_min=5))
    assert res["ok"] is True
    assert "--snapshot-at" in r.cmds[0] and "--lookback-min" in r.cmds[0]


def test_env_config_failure_is_a_result_not_an_exception():
    def boom(target):
        raise RuntimeError("无法获取 usp_env=9 的 SSH 配置")
    U.set_runner_factory(boom)
    res = asyncio.run(U.pull_window(9, start="2026-12-03 22:20", end="2026-12-03 22:25"))
    assert res["ok"] is False and "env_config_failed" in res["error"]


def test_ssh_timeout_is_a_result_not_an_exception():
    _use(FakeRunner(exc=TimeoutError("read timed out")))
    res = asyncio.run(U.discover(1))
    assert res["ok"] is False and res["timeout"] is True


def test_same_host_runs_are_serialized():
    r = _use(FakeRunner({"ok": True}, delay=0.15))

    async def go():
        await asyncio.gather(*[U.discover(1) for _ in range(3)])

    asyncio.run(go())
    assert len(r.cmds) == 3 and r.max_active == 1  # 调度器并发派能力也不会同时开多条 SSH 去扫同一批文件


def test_different_hosts_do_not_block_each_other():
    r = FakeRunner({"ok": True}, delay=0.2)
    U.set_runner_factory(lambda t: (r, {**CFG, "host": f"10.0.0.{t}"}))

    async def go():
        await asyncio.gather(U.discover(1), U.discover(2))

    asyncio.run(go())
    assert r.max_active == 2


def test_ray_status_uses_algo_python_and_default_key_actors():
    r = _use(FakeRunner({"ok": True, "named_actors": []}))
    asyncio.run(U.ray_status(1))
    cmd = r.cmds[0]
    assert "/opt/conda-envs/usp-algorithm/bin/python" in cmd
    assert "DYNAMIC-MAP-SERVICES-ACTOR" in cmd


def test_ray_status_show_all_sends_no_name_filter():
    r = _use(FakeRunner({"ok": True, "named_actors": []}))
    asyncio.run(U.ray_status(1, show_all=True))
    assert "--name" not in r.cmds[0]


def test_inventory_is_cached_only_on_success():
    ok = _use(FakeRunner({"ok": True, "mode": "discover", "modules": []}))
    asyncio.run(U.get_inventory(1))
    asyncio.run(U.get_inventory(1))
    assert len(ok.cmds) == 1  # 第二次走缓存
    asyncio.run(U.get_inventory(1, force=True))
    assert len(ok.cmds) == 2


def test_failed_inventory_is_not_cached():
    bad = _use(FakeRunner({"ok": False, "error": "x"}))
    asyncio.run(U.get_inventory(1))
    asyncio.run(U.get_inventory(1))
    assert len(bad.cmds) == 2  # 失败不缓存，下次还要重试


def test_inventory_cache_is_per_target():
    r = _use(FakeRunner({"ok": True, "modules": []}))
    asyncio.run(U.get_inventory(1))
    asyncio.run(U.get_inventory(2))
    assert len(r.cmds) == 2


def _inv():
    return {
        "ok": True,
        "modules": [
            {"module": "devicePlatform", "supervised": True, "file_count": 24, "ts_formats": ["bare"],
             "files": [{"file": "/home/ubuntu/usp/devicePlatform/logs/device.log"}]},
            {"module": "base-bak", "supervised": False, "file_count": 2294, "ts_formats": ["bare"], "files": []},
            {"module": "taskFlowPlatform", "supervised": True, "file_count": 9, "ts_formats": ["bracket"], "files": []},
        ],
        "archives": {"base": {"oldest": "20260601", "newest": "20261201"}},
    }


def test_catalog_lists_running_modules_and_flags_backups():
    text = U.inventory_catalog(_inv())
    assert "mod:devicePlatform" in text and "mod:taskFlowPlatform" in text
    assert "base-bak" in text and "未在运行" in text
    assert "mod:base-bak" not in text  # 备份目录不作为默认可选来源推给调度器
    assert "log_archive" in text and "20260601" in text


def test_catalog_does_not_leak_paths_or_content():
    text = U.inventory_catalog(_inv())
    assert "/home/ubuntu" not in text


def test_catalog_empty_when_inventory_failed():
    assert U.inventory_catalog({"ok": False, "error": "x"}) == ""
    assert U.inventory_catalog({}) == ""


def test_cancel_during_ssh_keeps_host_slot_until_thread_exits():
    """取消时远端命令还在跑：名额不能提前释放，否则同机会并发开两条会话。"""
    from ai.agents.AiTaskPlatform.server_pull import host_queue

    async def go():
        host_queue.reset_all()
        runner = _use(FakeRunner(delay=0.25))
        task = asyncio.create_task(U.execute(CFG, ["x"], timeout=10))
        await asyncio.sleep(0.05)  # 线程已开始
        gate = host_queue.gate_for(CFG["host"], CFG["port"])
        assert gate.snapshot()["busy"] is True

        task.cancel()
        await asyncio.sleep(0.02)
        # 已被取消，但线程还没退出：名额必须继续被占着
        assert gate.snapshot()["busy"] is True, "取消后不得立刻放掉主机名额"

        with pytest.raises(asyncio.CancelledError):
            await task
        assert gate.snapshot()["busy"] is False
        assert runner.max_active == 1

    try:
        asyncio.run(go())
    finally:
        host_queue.reset_all()

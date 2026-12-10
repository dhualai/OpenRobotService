"""端到端：服务层 → 远端脚本 → 能力 → 证据块，跑在**本地 usp_app 容器**上（经 `wsl docker exec`）。

不是 SSH：用测试专用 Runner 把「ssh 上执行的 shell 命令」改成「在本机 WSL 里执行」，
其余链路（base64 脚本投递、docker exec、JSON 解析、能力渲染）与现场完全一致。
容器 / WSL 不可用时整组自动跳过，不影响没有环境的机器。

只读：只会跑 `--discover` 与窗口 / Ray 查询，不写容器里的任何东西。
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from datetime import timedelta

import pytest

from ai.agents.AiTaskPlatform.log_analyzer.log_window import usp_log_now
from ai.agents.AiTaskPlatform.server_pull import usp_ops
from ai.agents.AiTaskPlatform.server_pull.remote_exec import CommandRunner

CONTAINER = "usp_app"
CFG = {"host": "local-wsl", "port": 22, "user": "local", "docker_container": CONTAINER, "docker_sudo": False}


class WslBashRunner(CommandRunner):
    """把命令经 stdin 交给 WSL 的 bash 执行（命令含整份 base64 脚本，超过 Windows 命令行长度上限，不能走参数）。"""

    def run(self, cmd, timeout):
        p = subprocess.run(["wsl", "bash", "-s"], input=(cmd + "\n").encode("utf-8"),
                           capture_output=True, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


@pytest.fixture(scope="module")
def container():
    if not shutil.which("wsl"):
        pytest.skip("无 WSL")
    try:
        p = subprocess.run(["wsl", "docker", "exec", CONTAINER, "echo", "ok"], capture_output=True, timeout=20)
    except Exception:  # noqa: BLE001
        pytest.skip("WSL/docker 不可用")
    if p.returncode != 0 or b"ok" not in p.stdout:
        pytest.skip(f"容器 {CONTAINER} 不可用")
    return CONTAINER


@pytest.fixture(autouse=True)
def _runner(container):
    usp_ops.set_runner_factory(lambda t: (WslBashRunner(), CFG))
    usp_ops.clear_inventory_cache()
    yield
    usp_ops.set_runner_factory(None)
    usp_ops.clear_inventory_cache()


def run(coro):
    return asyncio.run(coro)


def test_discover_lists_modules_and_catalog_is_clean():
    inv = run(usp_ops.discover(1, timeout=100))
    assert inv["ok"] is True and inv["mode"] == "discover" and inv["modules"]
    text = usp_ops.inventory_catalog(inv)
    assert text.startswith("可取证的平台来源")
    assert "/home/" not in text  # 目录里不带路径


def test_window_pull_returns_structured_result_and_ssh_lock_released():
    end = usp_log_now()
    # 窄窗口 + 单来源：本地模拟车的 MQTT 日志单条约 56KB，宽窗口会读上百 MB，慢是本地数据量问题，不是被测对象
    res = run(usp_ops.pull_window(1, start=(end - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S"),
                                  end=end.strftime("%Y-%m-%d %H:%M:%S"), sources="base.task", timeout=100))
    assert res["ok"] is True and res["mode"] == "window"
    assert "sources" in res and "window" in res and res.get("elapsed_ms") is not None
    # 同一事件循环里再来一次不死锁（锁已释放）
    res2 = run(usp_ops.discover(1, timeout=100))
    assert res2["ok"] is True, res2.get("error")


def test_log_window_capability_end_to_end():
    from ai.agents.AiTaskPlatform.capabilities.tools.usp_forensics import UspLogWindowCapability
    end = usp_log_now()
    events = []
    r = run(UspLogWindowCapability()(
        usp_env_id=1, query="整体看一下", progress_emitter=events.append,
        params={"at": end.strftime("%Y-%m-%d %H:%M:%S"), "window_minutes": 2, "sources": "base.task"},
    ))
    assert r.ok, r.error
    assert "## 命中概览" in r.text and "## 注意事项" in r.text and "本次只查了" in r.text
    assert [e["status"] for e in events] == ["in_progress", "completed"]
    for d in r.meta["artifacts"]["tmp_dirs"]:
        shutil.rmtree(d, ignore_errors=True)


def test_missing_time_goes_to_latest_mode_read_only():
    # 旧契约是「没有时间点就不碰容器」；现在没有时间点 = 看最新记录（只读末尾），不是失败
    from ai.agents.AiTaskPlatform.capabilities.tools.usp_forensics import UspLogWindowCapability
    calls = []

    class Spy(WslBashRunner):
        def run(self, cmd, timeout):
            calls.append(cmd)
            return super().run(cmd, timeout)

    usp_ops.set_runner_factory(lambda t: (Spy(), CFG))
    r = run(UspLogWindowCapability()(usp_env_id=1, query="车卡住了", params={}))
    assert r.ok and r.meta.get("mode") == "latest"
    assert calls and all("--latest" in c and "--snapshot-at" not in c for c in calls)

def test_ray_status_end_to_end_returns_a_result_either_way():
    """本地容器里不一定起了 Ray：成功就验证渲染，失败就验证是轻量失败而不是异常。"""
    from ai.agents.AiTaskPlatform.capabilities.tools.usp_forensics import UspRayStatusCapability
    r = run(UspRayStatusCapability()(usp_env_id=1, params={}))
    if r.ok:
        assert "Ray actor 存活" in r.text and "此刻状态" in r.text
    else:
        assert "Ray 查询失败" in r.error


def test_latest_mode_runs_in_container_and_reports_last_lines_per_service():
    # 最新模式不需要时间点：只读每个服务最新文件的末尾，同样走 base64 脚本投递 + docker exec 的真实路径
    res = run(usp_ops.latest(1, sources="base.task", keywords=["心跳", "heartbeat"]))
    assert res["ok"] is True and res["mode"] == "latest" and res.get("now")
    g = res["groups"].get("base.task")
    assert g is not None and g["file"] and g["mtime"] and isinstance(g["age_s"], int)
    assert g["partial"] is True  # 本地模拟车的 task 日志远大于 2MB：只读了末尾，且要如实标出
    assert g["last_line_ts"] is not None  # 末尾能解析出时间戳
    # 关键词没命中也要回报 None，而不是报错或编造
    assert g["last_hit_ts"] is None or g["last_hit_ts"] <= g["last_line_ts"]

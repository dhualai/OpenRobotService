"""平台清单（--discover）与选择器零命中提示的本地渲染测试。"""
from __future__ import annotations

from ai.agents.AiTaskPlatform.server_pull import pull_usp_window as P


def _inventory(**over):
    res = {
        "ok": True, "mode": "discover", "root": "/home/ubuntu/usp",
        "supervisor_programs": ["devicePlatform"],
        "modules": [
            {
                "module": "devicePlatform", "log_dirs": ["/home/ubuntu/usp/devicePlatform/logs"],
                "supervised_programs": ["devicePlatform"], "file_count": 2,
                "ts_formats": ["bare"],
                "files": [
                    {"file": "/home/ubuntu/usp/devicePlatform/logs/device.log", "size": 2 * 1024 * 1024,
                     "mtime": "2026-12-03 22:30:00", "ts_format": "bare",
                     "first_ts": "2026-12-03 00:00:01", "last_ts": "2026-12-03 22:29:59"},
                ],
            },
            {
                "module": "robotAdapter", "log_dirs": ["/home/ubuntu/usp/robotAdapter/src/log"],
                "supervised_programs": [], "file_count": 1, "ts_formats": ["none"],
                "files": [
                    {"file": "/home/ubuntu/usp/robotAdapter/src/log/ep_uhx.log", "size": 10,
                     "mtime": "2026-12-03 22:30:00", "ts_format": "none", "first_ts": None, "last_ts": None},
                ],
            },
        ],
    }
    res.update(over)
    return res


def test_render_inventory_lists_modules_formats_and_unsupervised_flag():
    md = P.render_inventory(_inventory())
    assert "| devicePlatform | devicePlatform | 2 | bare |" in md
    assert "| robotAdapter | （未登记，可能是备份/历史目录） | 1 | none |" in md  # 未登记的模块要能一眼看出来
    assert "## devicePlatform" in md and "device.log" in md
    assert "无法按时间窗过滤" in md  # none 格式的说明必须出现


class _RaisingRunner(P.CommandRunner):
    def __init__(self, exc):
        self.exc = exc

    def run(self, cmd, timeout):
        raise self.exc


def test_run_remote_turns_ssh_timeout_into_failure_result():
    res = P.run_remote(_RaisingRunner(TimeoutError("read timed out")), ["--discover"])
    assert res["ok"] is False and res["timeout"] is True
    assert "timeout" in res["error"]


def test_run_remote_turns_auth_failure_into_failure_result():
    res = P.run_remote(_RaisingRunner(RuntimeError("Authentication failed")), ["--discover"])
    assert res["ok"] is False and res["timeout"] is False
    assert "RuntimeError" in res["error"]


def test_render_inventory_failure_shows_error():
    md = P.render_inventory({"ok": False, "error": "FileNotFoundError: /home/ubuntu/usp"})
    assert "失败" in md and "FileNotFoundError" in md


def test_render_inventory_lists_archives():
    res = _inventory(archives={"base": {"count": 94, "oldest": "20260601", "newest": "20261201",
                                         "total_bytes": 5 * 1024 ** 3, "latest_file": "/x"}})
    md = P.render_inventory(res)
    assert "log_archive" in md and "base：94 份，20260601 ~ 20261201" in md


def _window_res(**over):
    res = {
        "ok": True, "mode": "window", "elapsed_ms": 1, "returned_bytes": 0,
        "window": {"start": "2026-11-24 10:00:00", "end": "2026-11-24 10:05:59"},
        "selectors": {"vehicle": [], "task": []},
        "excludes": [], "sources": {}, "missing_sources": [], "untimestamped_files": [],
        "skipped_files": 0, "manifest": [],
    }
    res.update(over)
    return res


def test_summary_points_to_archive_and_says_it_was_not_read():
    md = P.render_summary(_window_res(archive_hints=[{
        "source": "base.task", "module": "base", "archive": "/home/ubuntu/usp/log_archive/base/base_20261125_020000.tar.gz",
        "archive_date": "20261125", "size": 1_200_000_000}]))
    assert "base_20261125_020000.tar.gz" in md and "未读取" in md


def test_summary_flags_unscanned_and_unsupported_files():
    md = P.render_summary(_window_res(
        unsupported_files=[{"source": "x", "file": "/a.gz"}],
        time_budget_exhausted=True, unscanned_files=[{"source": "x", "file": "/b.log"}] * 3))
    assert "未解压读取" in md
    assert "3 个文件未读" in md and "结果不完整" in md


def test_summary_zero_selector_hits_note_is_explicit_not_silent():
    res = {
        "ok": True, "mode": "window", "elapsed_ms": 1, "returned_bytes": 0,
        "window": {"start": "2026-12-03 22:20:00", "end": "2026-12-03 22:25:59"},
        "selectors": {"vehicle": ["XQE-2"], "task": []},
        "excludes": [], "sources": {}, "missing_sources": [], "untimestamped_files": [],
        "skipped_files": 0, "manifest": [],
        "zero_selector_hits": ["monitor"],
    }
    md = P.render_summary(res)
    assert "命中为 0" in md and "monitor" in md
    assert "不要据此判定“无数据”" in md

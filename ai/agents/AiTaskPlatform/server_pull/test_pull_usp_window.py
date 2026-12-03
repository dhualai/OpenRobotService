"""pull_usp_window 单元测试：只测本地纯逻辑（参数、命令、解析、摘要、输出），不触网、不连 SSH。"""
from __future__ import annotations

import base64
import json
import shlex

import pytest

from ai.agents.AiTaskPlatform.server_pull import pull_usp_window as P


# ───────── 参数组装 ─────────

def test_window_args_include_selectors_and_sources():
    args = P.build_remote_args(start="2026-12-03 22:20", end="2026-12-03 22:25",
                               vehicles=["XQE-2"], tasks=["34156"], sources="base.task,algo")
    assert args[:4] == ["--start", "2026-12-03 22:20", "--end", "2026-12-03 22:25"]
    assert ["--sources", "base.task,algo"] == args[4:6]
    assert args.count("--vehicle") == 1 and "XQE-2" in args
    assert ["--task", "34156"] == args[args.index("--task"): args.index("--task") + 2]


def test_snapshot_args_do_not_carry_window_flags():
    args = P.build_remote_args(snapshot_at="2026-12-03 22:24:30", vehicles=["XQE-2"], lookback_min=5)
    assert "--start" not in args and "--sources" not in args
    assert args[:2] == ["--snapshot-at", "2026-12-03 22:24:30"]
    assert args[args.index("--lookback-min") + 1] == "5"


def test_window_without_end_is_rejected():
    with pytest.raises(ValueError):
        P.build_remote_args(start="2026-12-03 22:20")


def test_raw_and_excludes_are_forwarded():
    args = P.build_remote_args(start="a", end="b", raw=True, excludes=["foo", "bar"])
    assert "--raw" in args
    assert args.count("--exclude") == 2


# ───────── 远端命令 ─────────

def test_remote_command_pipes_base64_script_into_container_stdin():
    cmd = P.build_remote_command(["--start", "x"], docker_container="usp_app")
    assert "base64 -d" in cmd
    assert "docker exec -i usp_app python3 -" in cmd
    # 脚本经 base64 原样送达，不落盘
    b64 = cmd.split("printf '%s' ", 1)[1].split(" | base64", 1)[0]
    assert base64.b64decode(shlex.split(b64)[0]) == P.load_remote_script()


def test_remote_command_without_container_runs_on_host():
    cmd = P.build_remote_command(["--start", "x"], docker_container="")
    assert "docker" not in cmd
    assert "| python3 - --start x" in cmd


def test_remote_command_sudo_docker():
    cmd = P.build_remote_command([], docker_container="usp_app", docker_sudo=True)
    assert "sudo docker exec -i usp_app" in cmd


def test_args_with_spaces_and_shell_metachars_are_quoted():
    cmd = P.build_remote_command(["--start", "2026-12-03 22:20", "--vehicle", "a;rm -rf /"], docker_container="c")
    assert shlex.quote("a;rm -rf /") in cmd
    assert shlex.quote("2026-12-03 22:20") in cmd


# ───────── 解析 ─────────

def test_parse_result_takes_last_json_line_and_skips_noise():
    out = "wsl: 检测到 localhost 代理配置\n{\"ok\": true, \"x\": 1}\n"
    assert P.parse_result(out) == {"ok": True, "x": 1}


def test_parse_result_raises_without_json():
    with pytest.raises(RuntimeError):
        P.parse_result("only noise\n")


class _FakeRunner(P.CommandRunner):
    def __init__(self, out: str, err: str = "", code: int = 0):
        self.out, self.err, self.code = out, err, code
        self.cmds = []

    def run(self, cmd, timeout):
        self.cmds.append(cmd)
        return self.code, self.out, self.err


def test_run_remote_returns_parsed_result_and_exit_code():
    r = _FakeRunner('{"ok": true, "mode": "window", "sources": {}}\n', code=0)
    res = P.run_remote(r, ["--start", "a", "--end", "b"], docker_container="usp_app")
    assert res["ok"] is True and res["_exit_code"] == 0
    assert "docker exec -i usp_app" in r.cmds[0]


def test_run_remote_parse_failure_keeps_stderr_tail():
    r = _FakeRunner("no json", err="Traceback: boom", code=1)
    res = P.run_remote(r, [])
    assert res["ok"] is False
    assert "parse_failed" in res["error"]
    assert "boom" in res["stderr_tail"]


# ───────── 摘要 ─────────

def _window_result(**over):
    res = {
        "ok": True, "mode": "window", "elapsed_ms": 1234, "returned_bytes": 2048,
        "window": {"start": "2026-12-03 22:20:00", "end": "2026-12-03 22:25:59"},
        "selectors": {"vehicle": ["XQE-2"], "task": []},
        "excludes": ["refreshRobotStates"],
        "sources": {
            "base.task": {"count": 3, "returned": 3, "truncated": False, "entries": ["a", "b", "c"]},
            "algo": {"count": 9, "returned": 2, "truncated": True, "entries": ["x", "y"]},
        },
        "missing_sources": ["stderr"],
        "untimestamped_files": [{"source": "stderr", "file": "/var/log/supervisor/main.err.log.1"},
                                {"source": "stderr", "file": "/var/log/supervisor/main.err.log.2"}],
        "skipped_files": 4,
        "manifest": [{"source": "base.task", "file": "/x/task.debug.log", "size": 2048,
                      "lines_scanned": 10, "first_ts": "22:20:00", "last_ts": "22:25:59", "hits": 3}],
    }
    res.update(over)
    return res


def test_summary_flags_truncation_untimestamped_and_missing():
    md = P.render_summary(_window_result())
    assert "| algo | 9 | 2 | 是 |" in md
    assert "保留窗口开头与结尾、省略中间" in md and "algo" in md
    assert "没有时间戳" in md and "stderr 2 个" in md
    assert "与窗口不相交而跳过的文件：4 个" in md
    assert "窗口内没有对应日志文件的来源：stderr" in md
    assert "XQE-2" in md


def test_summary_snapshot_lists_parsed_state_fields():
    res = {
        "ok": True, "mode": "snapshot", "vehicle": "XQE-2", "at": "2026-12-03 22:24:30",
        "lookback_start": "2026-12-03 22:14:30", "elapsed_ms": 10,
        "found": {"mqtt_state": True, "dynamic_map": False},
        "mqtt_state": {"ts": "2026-12-03 22:24:30", "file": "m",
                       "parsed": {"driving": False, "operatingMode": "AUTOMATIC", "secret_ignored": 1},
                       "raw": "..."},
        "dynamic_map": None,
    }
    md = P.render_summary(res)
    assert "`driving`: false" in md
    assert "`operatingMode`: \"AUTOMATIC\"" in md
    assert "secret_ignored" not in md  # 只展示白名单字段，不把整包 JSON 塞进摘要


def test_summary_failure_shows_error_and_stderr():
    md = P.render_summary({"ok": False, "error": "parse_failed exit=1: boom", "stderr_tail": "Traceback"})
    assert "拉取失败" in md and "parse_failed" in md and "Traceback" in md


# ───────── 输出文件 ─────────

def test_write_output_creates_result_per_source_logs_and_summary(tmp_path):
    res = _window_result()
    res["sources"]["algo:DYNAMIC_MAP"] = {"count": 1, "returned": 1, "truncated": False, "entries": ["line1\nline2"]}
    out = P.write_output(res, str(tmp_path / "o"))
    assert json.loads((out / "result.json").read_text(encoding="utf-8"))["ok"] is True
    assert (out / "base.task.log").read_text(encoding="utf-8") == "a\nb\nc\n"
    assert (out / "algo.log").exists()
    assert (out / "algo_DYNAMIC_MAP.log").read_text(encoding="utf-8") == "line1\nline2\n"
    assert "# USP 日志拉取摘要" in (out / "summary.md").read_text(encoding="utf-8")


def test_write_output_on_failure_still_writes_result_and_summary(tmp_path):
    out = P.write_output({"ok": False, "error": "ssh down"}, str(tmp_path / "f"))
    assert "ssh down" in (out / "summary.md").read_text(encoding="utf-8")
    assert not list(out.glob("*.log"))


def test_short_path_keeps_service_dir_to_tell_same_named_logs_apart():
    assert P._short_path("/usp_algorithm_logs/DYNAMIC_MAP-USPA-LOGS-/debug_logs.log") == \
        "DYNAMIC_MAP-USPA-LOGS-/debug_logs.log"
    assert P._short_path("task.debug.log") == "task.debug.log"


def test_default_out_dir_contains_vehicle_and_task():
    d = P.default_out_dir(["XQE-2"], ["34156"])
    assert "XQE-2-task34156" in d.replace("\\", "/")


# ───────── CLI 参数校验（不触网）─────────

@pytest.mark.parametrize("argv", [
    [],                                                    # 缺时间窗
    ["--start", "2026-12-03 22:20", "--end", "2026-12-03 22:25"],   # 缺连接
    ["--snapshot-at", "2026-12-03 22:24:30", "--env-id", "1"],      # 快照缺车号
    ["--snapshot-at", "x", "--start", "a", "--end", "b", "--vehicle", "XQE-2", "--env-id", "1"],  # 模式冲突
])
def test_cli_rejects_invalid_combinations(argv):
    assert P.main(argv) == 2

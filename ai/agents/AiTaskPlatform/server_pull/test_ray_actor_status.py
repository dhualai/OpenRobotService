"""ray_actor_status 单元测试：只测本地纯逻辑，不连 SSH，不连 ray。"""
from __future__ import annotations

import base64
import shlex

import pytest

from ai.agents.AiTaskPlatform.server_pull import ray_actor_status as R
from ai.agents.AiTaskPlatform.server_pull import pull_usp_window as P


def _ok(actors, **over):
    res = {
        "ok": True, "ray_version": "2.49.1", "address": "auto",
        "nodes": [{"ip": "172.17.0.2", "alive": True, "cpu": 24.0}],
        "gcs_state_count": {"ALIVE": 9, "DEAD": 1},
        "gcs_dead": [{"name": "PREPROCESS_WORKER_X", "state": "DEAD", "class": "DistributedPreprocessor",
                      "death": "actor_died_error_context { error_message: killed by ray.kill }"}],
        "named_actors": actors,
    }
    res.update(over)
    return res


def _actor(name, ping="ok", err=None, states=("ALIVE",), ns="USP-ALGORITHM-SERVICES"):
    return {"name": name, "namespace": ns, "ping": ping, "ping_error": err, "gcs_states": list(states)}


# ───────── 参数与脚本 ─────────

def test_build_remote_args_carries_address_timeout_and_names():
    args = R.build_remote_args("auto", ["DYNAMIC-MAP-SERVICES-ACTOR"], 7.5)
    assert args[:4] == ["--address", "auto", "--timeout", "7.5"]
    assert args[4:] == ["--name", "DYNAMIC-MAP-SERVICES-ACTOR"]


def test_default_key_names_cover_dynamic_map():
    assert "DYNAMIC-MAP-SERVICES-ACTOR" in R.KEY_NAME_HINTS


def test_remote_command_uses_algo_python_and_ray_script():
    cmd = P.build_remote_command(["--address", "auto"], docker_container="usp_app",
                                 python_bin=R.DEFAULT_PYTHON, script=R.load_remote_script())
    assert f"docker exec -i usp_app {R.DEFAULT_PYTHON} - --address auto" in cmd
    b64 = cmd.split("printf '%s' ", 1)[1].split(" | base64", 1)[0]
    assert base64.b64decode(shlex.split(b64)[0]) == R.load_remote_script()
    body = R.load_remote_script()
    assert b"ray.get_actor" in body and b"__ray_ready__" in body
    assert b".kill(" not in body and b"restart" not in body.lower()  # 只读：不得调用 kill / 重启类接口


# ───────── 渲染 ─────────

def test_render_shows_key_actor_alive_and_marks_ping_failure():
    res = _ok([
        _actor("DYNAMIC-MAP-SERVICES-ACTOR"),
        _actor("TMS-SERVICES-ACTOR", ping="fail", err="ActorDiedError: killed", states=("DEAD",)),
    ])
    md = R.render_markdown(res)
    assert "✅ ok" in md and "DYNAMIC-MAP-SERVICES-ACTOR" in md
    assert "❌ fail" in md and "ActorDiedError" in md
    assert "节点：1/1 存活" in md


def test_missing_key_actor_is_warned_not_silently_dropped():
    res = _ok([_actor("DYNAMIC-MAP-SERVICES-ACTOR")])
    md = R.render_markdown(res)
    assert "未找到命名 actor：`TASK-MANAGER-SERVICES-ACTOR`" in md


def test_non_key_actor_hidden_by_default_and_shown_with_all():
    res = _ok([_actor("DYNAMIC-MAP-SERVICES-ACTOR"), _actor("SOME-OTHER-ACTOR")])
    assert "SOME-OTHER-ACTOR" not in R.render_markdown(res)
    assert "SOME-OTHER-ACTOR" in R.render_markdown(res, show_all=True)


def test_custom_name_filter_is_respected_in_render():
    res = _ok([_actor("CUSTOM-ACTOR-X")])
    md = R.render_markdown(res, key_hints=["CUSTOM-ACTOR"], show_all=False)
    assert "CUSTOM-ACTOR-X" in md


def test_dead_gcs_actors_listed_with_reason():
    md = R.render_markdown(_ok([_actor("DYNAMIC-MAP-SERVICES-ACTOR")]))
    assert "非 ALIVE 的 actor" in md and "PREPROCESS_WORKER_X" in md and "ray.kill" in md


def test_failure_result_renders_error_and_stderr():
    md = R.render_markdown({"ok": False, "error": "ray_init: no cluster", "stderr_tail": "Traceback"})
    assert "查询失败" in md and "ray_init" in md and "Traceback" in md


def test_gcs_error_does_not_hide_ping_results():
    res = _ok([_actor("DYNAMIC-MAP-SERVICES-ACTOR")], gcs_error="AttributeError: x", gcs_dead=[])
    md = R.render_markdown(res)
    assert "✅ ok" in md
    assert "GCS actor 表查询失败（不影响判活结果）" in md


# ───────── CLI 校验（不触网）─────────

def test_cli_requires_connection():
    assert R.main([]) == 2

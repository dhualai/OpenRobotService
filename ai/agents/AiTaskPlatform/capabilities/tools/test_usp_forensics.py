"""USP 现场取证能力测试：入参确定性解析、证据块格式、脱敏、失败降级、产物并入调度器。

不连真实 SSH：用 usp_ops.set_runner_factory 注入假 runner。
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta

import pytest

from ai.agents.AiTaskPlatform.capabilities.core.registry import CapabilityRegistry
from ai.agents.AiTaskPlatform.capabilities.tools import usp_forensics as F
from ai.agents.AiTaskPlatform.server_pull import usp_ops
from ai.agents.AiTaskPlatform.server_pull.remote_exec import CommandRunner

CFG = {"host": "10.0.0.1", "port": 22, "user": "u", "docker_container": "usp_app", "docker_sudo": False}


class FakeRunner(CommandRunner):
    def __init__(self, payload):
        self.payload, self.cmds = payload, []

    def run(self, cmd, timeout):
        self.cmds.append(cmd)
        return 0, json.dumps(self.payload) + "\n", ""


def _use(payload):
    r = FakeRunner(payload)
    usp_ops.set_runner_factory(lambda target: (r, CFG))
    return r


@pytest.fixture(autouse=True)
def _reset():
    usp_ops.set_runner_factory(None)
    usp_ops.clear_inventory_cache()
    yield
    usp_ops.set_runner_factory(None)
    usp_ops.clear_inventory_cache()


def _src(entries, count=None, truncated=False):
    return {"count": len(entries) if count is None else count, "returned": len(entries), "omitted": 0,
            "truncated": truncated, "deadline_hit": False, "entries": entries}


def _window_payload(sources=None, **extra):
    return {"ok": True, "mode": "window", "elapsed_ms": 5, "returned_bytes": 100,
            "window": {"start": "2026-12-03 22:05:00", "end": "2026-12-03 22:20:00"},
            "selectors": {"vehicle": ["XQE-2"], "task": []}, "manifest": [],
            "sources": sources if sources is not None else {}, **extra}


def run(cap, **kw):
    return asyncio.run(cap(**kw))


# ───────────────────────── 时间窗 ─────────────────────────

def test_window_from_params_at_default_15_minutes_before():
    s, e, anchor, notes = F.resolve_window({"params": {"at": "2026-12-03 22:20:00"}})
    assert (s, e) == (datetime(2026, 12, 3, 22, 5), datetime(2026, 12, 3, 22, 20)) and not notes
    assert "前 15 分钟" in anchor


def test_window_params_override_runtime_ctx():
    kw = {"occurred_at": "2026-12-03 10:00", "window_minutes": 15, "before_minutes": 15, "after_minutes": 5,
          "params": {"at": "2026-12-03 22:20", "window_minutes": 30, "after_minutes": 2}}
    s, e, _, _ = F.resolve_window(kw)
    assert (s, e) == (datetime(2026, 12, 3, 21, 50), datetime(2026, 12, 3, 22, 22))


def test_window_falls_back_to_ticket_occurrence_time_and_runtime_window():
    kw = {"occurred_at": "2026-12-03 22:20:00", "before_minutes": 15, "after_minutes": 5}
    s, e, _, _ = F.resolve_window(kw)
    assert (s, e) == (datetime(2026, 12, 3, 22, 5), datetime(2026, 12, 3, 22, 25))


def test_window_explicit_start_end_even_if_swapped():
    s, e, anchor, _ = F.resolve_window({"params": {"start": "2026-12-03 22:30", "end": "2026-12-03 22:10"}})
    assert s < e and s == datetime(2026, 12, 3, 22, 10)


def test_window_picks_full_timestamp_from_query():
    s, e, _, _ = F.resolve_window({"query": "XQE-2 在 2026-12-03 22:20 卡住了"})
    assert e == datetime(2026, 12, 3, 22, 20)


def test_window_without_any_anchor_is_an_error_not_a_guess():
    with pytest.raises(ValueError) as ei:
        F.resolve_window({"query": "车卡住了"})
    assert "时间" in str(ei.value)


def test_window_unparseable_start_end_is_an_error():
    with pytest.raises(ValueError):
        F.resolve_window({"params": {"start": "昨晚", "end": "今早"}})


def test_window_without_date_is_noted():
    _, _, _, notes = F.resolve_window({"params": {"at": "22:20"}})
    assert any("不含日期" in n for n in notes)


def test_window_is_clamped_to_upper_bound_with_note():
    s, e, _, notes = F.resolve_window({"params": {"at": "2026-12-03 22:20", "window_minutes": 600}})
    assert (e - s).total_seconds() == F.MAX_WINDOW_MIN * 60 and any("上限" in n for n in notes)


# ───────────────────────── 选择器 ─────────────────────────

def test_vehicles_from_params_are_authoritative_and_validated():
    kw = {"query": "ORS-837 XQE-9", "params": {"vehicles": ["XQE-2", "bad name;rm -rf", "1004"]}}
    assert F.resolve_vehicles(kw) == ["XQE-2", "1004"]


def test_vehicles_from_query_skip_ticket_numbers_and_service_names():
    out = F.resolve_vehicles({"query": "工单 ORS-837 里 XQE-2 卡住，TMS-MAP-3 日志 task_12 无"})
    assert out == ["XQE-2"]


def test_selectors_are_capped():
    out = F.resolve_vehicles({"params": {"vehicles": [f"V-{i}" for i in range(20)]}})
    assert len(out) == F.MAX_SELECTORS


def test_sources_default_and_invalid_dropped():
    assert F.resolve_sources({}) == "base.task,base.robot,base.mqtt,algo"
    assert F.resolve_sources({"params": {"sources": "mod:device, a$b, `x`"}}) == "mod:device"
    assert F.resolve_sources({"params": {"sources": ["algo", "a b", "../x"]}}) == "algo"
    assert F.resolve_sources({"params": {"sources": "$(id)"}}) == "base.task,base.robot,base.mqtt,algo"  # 全非法 → 回默认


# ───────────────────────── 文本预算 ─────────────────────────

def test_clip_keeps_everything_under_budget():
    out, omitted = F._clip_entries(["a", "b", "c"], 1000)
    assert out == ["a", "b", "c"] and omitted == 0


def test_clip_keeps_head_and_more_tail_with_marker():
    entries = [f"e{i:03d}" + "x" * 40 for i in range(100)]
    out, omitted = F._clip_entries(entries, 1000)
    assert omitted > 0 and any("省略" in x for x in out)
    gap = next(i for i, x in enumerate(out) if "省略" in x)
    assert out[0] == entries[0] and out[-1] == entries[-1]
    assert (len(out) - gap - 1) > gap  # 尾部（靠近故障时刻）比开头保留得多
    assert sum(len(x) + 1 for x in out) < 1200


def test_clip_truncates_long_entries():
    out, _ = F._clip_entries(["z" * 2000], 10000)
    assert len(out[0]) <= F.ENTRY_CHARS + 1


# ───────────────────────── usp_log_window ─────────────────────────

def test_log_window_requires_env():
    r = run(F.UspLogWindowCapability(), query="q", params={"at": "2026-12-03 22:20"})
    assert not r.ok and "usp_env_id" in r.error


def test_env_id_prefers_dedicated_key_and_tolerates_garbage():
    assert F._env_id({"usp_ssh_env_id": 4, "usp_env_id": 9}) == 4
    assert F._env_id({"usp_env_id": "9"}) == 9
    assert F._env_id({"usp_ssh_env_id": "abc", "usp_env_id": 9}) == 9
    assert F._env_id({"usp_ssh_env_id": "", "usp_env_id": None}) is None
    assert F._env_id({}) is None


def test_log_window_builds_evidence_with_overview_notes_and_excerpt():
    runner = _use(_window_payload({
        "base.task": _src(["2026-12-03 22:06:00 task 34156 下发", "2026-12-03 22:07:00 task 34156 完成"]),
        "base.mqtt": _src([]),
    }))
    events = []
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="XQE-2 卡住",
            params={"at": "2026-12-03 22:20:00", "vehicles": ["XQE-2"]},
            progress_emitter=events.append)
    assert r.ok
    t = r.text
    assert "环境 #1" in t and "XQE-2" in t and "## 命中概览" in t and "## 注意事项" in t and "## 原文节选" in t
    assert "base.task：命中 2 条" in t and "34156 下发" in t
    assert "本次只查了" in t  # 未覆盖来源必须说清
    assert "--vehicle" in runner.cmds[0] and "XQE-2" in runner.cmds[0]
    assert [e["status"] for e in events] == ["in_progress", "completed"]
    assert r.meta["hits"] == {"base.task": 2, "base.mqtt": 0}


def test_log_window_zero_hits_never_claims_nothing_happened():
    _use(_window_payload({"base.task": _src([])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert r.ok and "命中 0 条" in r.text and "不代表没发生" in r.text


def test_log_window_reports_truncation_and_incomplete():
    _use(_window_payload(
        {"base.task": _src(["l1", "l2"], count=9000, truncated=True)},
        time_budget_exhausted=True, unscanned_files=["a", "b", "c"],
    ))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert "已截断" in r.text and "未读" in r.text
    assert r.meta["truncated"] is True and r.meta["incomplete"] is True


def test_log_window_redacts_before_text_and_before_temp_files():
    _use(_window_payload({"base.task": _src([
        "2026-12-03 22:06:00 login password=Abc12345 user=a",
        "2026-12-03 22:06:01 联系 13812345678",
    ])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert "Abc12345" not in r.text and "13812345678" not in r.text and "已对口令" in r.text
    assert r.meta["redacted"] == 2
    paths = r.meta["artifacts"]["log_paths"]
    assert len(paths) == 1 and os.path.basename(paths[0]) == "base.task.log"
    body = open(paths[0], encoding="utf-8").read()
    assert "Abc12345" not in body and "password=***" in body  # 临时文件也是脱敏后的，log_analyze 读它不会泄漏
    import shutil
    for d in r.meta["artifacts"]["tmp_dirs"]:
        shutil.rmtree(d, ignore_errors=True)


def test_log_window_no_artifacts_when_nothing_hit():
    _use(_window_payload({"base.task": _src([])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert r.meta["artifacts"] == {"log_paths": [], "tmp_dirs": []}


def test_log_window_ssh_failure_is_a_light_failure():
    _use({"ok": False, "error": "x"})
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert not r.ok and "现场取证失败" in r.error


def test_log_window_env_config_failure_is_a_light_failure():
    def boom(target):
        raise RuntimeError("无法获取 SSH 配置")
    usp_ops.set_runner_factory(boom)
    r = run(F.UspLogWindowCapability(), usp_env_id=9, params={"at": "2026-12-03 22:20"})
    assert not r.ok and "env_config_failed" in r.error


def test_log_window_mentions_other_platforms_when_inventory_is_cached():
    usp_ops._inventory_cache[usp_ops._inventory_key(1)] = (
        __import__("time").time(),
        {"ok": True, "modules": [
            {"module": "base", "supervised": True}, {"module": "devicePlatform", "supervised": True},
            {"module": "old-bak", "supervised": False},
        ]},
    )
    _use(_window_payload({"base.task": _src(["l"])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert "mod:devicePlatform" in r.text and "old-bak" not in r.text


def test_stale_tmp_dirs_are_swept_but_fresh_and_foreign_ones_are_kept(tmp_path, monkeypatch):
    import tempfile
    import time
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    old, fresh, foreign = tmp_path / "usp_win_old", tmp_path / "usp_win_fresh", tmp_path / "other_old"
    for d in (old, fresh, foreign):
        d.mkdir()
    long_ago = time.time() - F.STALE_TMP_AGE_S - 60
    os.utime(old, (long_ago, long_ago))
    os.utime(foreign, (long_ago, long_ago))
    assert F._sweep_stale_tmp() == 1
    assert not old.exists() and fresh.exists() and foreign.exists()  # 只动自己前缀、且确实过期的目录


def test_materialize_sweeps_before_creating(tmp_path, monkeypatch):
    import tempfile
    import time
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    stale = tmp_path / "usp_win_leaked"
    stale.mkdir()
    long_ago = time.time() - F.STALE_TMP_AGE_S - 60
    os.utime(stale, (long_ago, long_ago))
    paths, dirs = F._materialize({"base.task": {"entries": ["l1"]}})
    assert not stale.exists() and len(paths) == 1 and os.path.isdir(dirs[0])


def test_rules_and_description_do_not_make_vehicle_mandatory():
    # 评测发现：把「必填 vehicles」写死，模型会因为没点名车号而反问用户 / 放弃取证
    from ai.agents.AiTaskPlatform.handlers import discuss_flow as D
    rules = D._usp_forensics_rules("")
    assert "没有车号也照样派" in rules and "不要因为缺车号就反问用户" in rules
    assert "不给 = 不限车" in F.UspLogWindowCapability.description


def test_log_window_without_vehicle_pulls_the_whole_window():
    runner = _use(_window_payload({"base.task": _src(["l"])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="看看现场日志", params={"at": "2026-12-03 22:20"})
    assert r.ok and "--vehicle" not in runner.cmds[0] and "车号 未指定" in r.text


# ───────────────────────── usp_vehicle_state ─────────────────────────

def _snapshot(found_mqtt=True):
    return {"ok": True, "mode": "snapshot", "at": "2026-12-03 22:20:00", "lookback_start": "2026-12-03 22:10:00",
            "vehicle": "XQE-2", "elapsed_ms": 3,
            "found": {"mqtt_state": found_mqtt, "dynamic_map": False},
            "mqtt_state": {"ts": "2026-12-03 22:19:58", "parsed": {"driving": False, "errors": []}} if found_mqtt else {}}


def test_vehicle_state_historical_requires_vehicle():
    r = run(F.UspVehicleStateCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20"})
    assert not r.ok and r.meta.get("need") == "vehicle"


def test_vehicle_state_historical_renders_snapshot():
    runner = _use(_snapshot())
    r = run(F.UspVehicleStateCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20", "vehicle": "XQE-2"})
    assert r.ok and r.meta["mode"] == "historical" and "历史车态还原" in r.text and "driving" in r.text
    assert "--snapshot-at" in runner.cmds[0]


def test_vehicle_state_historical_not_found_does_not_claim_vehicle_missing():
    _use(_snapshot(found_mqtt=False))
    r = run(F.UspVehicleStateCapability(), usp_env_id=1, params={"at": "2026-12-03 22:20", "vehicle": "XQE-2"})
    assert r.ok and "不代表车不存在" in r.text


def test_vehicle_state_without_at_is_live_and_ignores_ticket_occurrence_time(monkeypatch):
    seen = {}

    async def fake_probe(env_id, robot_id="", map_id=""):
        seen.update(env_id=env_id, robot_id=robot_id)
        return {"ok": True, "robot_id": "XQE-2", "map_id": "7", "path_id_none": True, "task_id": "1",
                "notes": ["【现场 Ray 快照】车=`XQE-2` password=Abc12345"]}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_live_probe.probe_usp_robot_live", fake_probe)
    r = run(F.UspVehicleStateCapability(), usp_env_id=3, query="XQE-2 现在在哪",
            occurred_at="2026-12-03 22:20:00", params={})
    assert r.ok and r.meta["mode"] == "live"  # 工单发生时间不能把「现在」偷换成历史查询
    assert seen == {"env_id": 3, "robot_id": "XQE-2"}
    assert "实时车态" in r.text and "Abc12345" not in r.text and r.meta["path_id_none"] is True


def test_vehicle_state_live_failure_is_light(monkeypatch):
    async def fake_probe(env_id, robot_id="", map_id=""):
        return {"ok": False, "error": "ssh down"}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_live_probe.probe_usp_robot_live", fake_probe)
    r = run(F.UspVehicleStateCapability(), usp_env_id=3, params={})
    assert not r.ok and "ssh down" in r.error


# ───────────────────────── usp_ray_status ─────────────────────────

def test_ray_status_renders_and_flags_missing_actor():
    runner = _use({
        "ok": True, "ray_version": "2.9.0", "address": "auto", "nodes": [{"alive": True}],
        "named_actors": [{"name": "DYNAMIC-MAP-SERVICES-ACTOR", "namespace": "ns", "ping": "ok", "gcs_states": ["ALIVE"]}],
        "gcs_dead": [],
    })
    r = run(F.UspRayStatusCapability(), usp_env_id=1, params={})
    assert r.ok and "DYNAMIC-MAP-SERVICES-ACTOR" in r.text and "此刻状态" in r.text
    assert "未找到命名 actor" in r.text  # 默认关键名单里其它 actor 不在 → 必须点出来
    assert "/opt/conda-envs/usp-algorithm/bin/python" in runner.cmds[0]


def test_ray_status_requires_env_and_fails_lightly():
    assert not run(F.UspRayStatusCapability(), params={}).ok
    _use({"ok": False, "error": "ray not found"})
    r = run(F.UspRayStatusCapability(), usp_env_id=1, params={})
    assert not r.ok and "ray not found" in r.error


# ───────────────────────── 注册 / 调度器接入 ─────────────────────────

def test_three_capabilities_are_registered_with_quota():
    for name, quota in (("usp_log_window", 3), ("usp_vehicle_state", 3), ("usp_ray_status", 2)):
        cap = CapabilityRegistry.get(name)
        assert cap is not None and cap.max_usage_per_session == quota and not cap.requires_approval
        assert "params" in cap.description  # 调度器要靠描述知道怎么填 params


def test_supervisor_merges_artifacts_into_runtime_ctx():
    from ai.agents.AiTaskPlatform.capabilities.core.supervisor import Supervisor
    sup = Supervisor(llm_client=None)
    sup._runtime_ctx = {"log_paths": ["/a.log"], "_tmp_dirs": ["/t0"]}
    sup._absorb_artifacts({"meta": {"artifacts": {"log_paths": ["/b.log", "/a.log"], "tmp_dirs": ["/t1"]}}})
    assert sup._runtime_ctx["log_paths"] == ["/a.log", "/b.log"]  # 追加、去重、保序
    assert sup._runtime_ctx["_tmp_dirs"] == ["/t0", "/t1"]


def test_supervisor_absorb_creates_missing_keys_and_ignores_garbage():
    from ai.agents.AiTaskPlatform.capabilities.core.supervisor import Supervisor
    sup = Supervisor(llm_client=None)
    sup._runtime_ctx = {}
    sup._absorb_artifacts({"meta": {"artifacts": {"log_paths": ["/b.log"], "tmp_dirs": ["/t1"]}}})
    assert sup._runtime_ctx["log_paths"] == ["/b.log"] and sup._runtime_ctx["_tmp_dirs"] == ["/t1"]
    sup._absorb_artifacts({"meta": None})
    sup._absorb_artifacts({})
    sup._absorb_artifacts({"meta": {"artifacts": "oops"}})  # 不抛


def test_plan_tool_schema_exposes_params():
    from ai.agents.AiTaskPlatform.capabilities.core.supervisor import _PLAN_TOOL
    item = _PLAN_TOOL["function"]["parameters"]["properties"]["plan"]["items"]["properties"]
    assert item["params"]["type"] == "object"


# ───────────────────────── 不需要时间点的问法：最新记录 / 关键词 / 时间点前后最近命中 ─────────────────────────

def _latest_payload(groups, **extra):
    return {"ok": True, "mode": "latest", "now": "2026-12-04 09:00:00", "elapsed_ms": 3,
            "groups": groups, "missing_sources": [], "unsupported_files": [], **extra}


def _group(last_line=None, mtime="2026-12-04 08:59:00", age=60, last_hit=None, entries=()):
    return {"file": "/x", "mtime": mtime, "age_s": age, "last_line_ts": last_line, "untimestamped": last_line is None,
            "hits_in_tail": len(entries), "last_hit_ts": last_hit, "partial": True, "entries": list(entries)}


def test_no_time_goes_to_latest_mode_instead_of_failing():
    runner = _use(_latest_payload({"base.task": _group("2026-12-04 08:59:00")}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="车卡住了，看看现场日志")
    assert r.ok and "最新" in r.text and "--latest" in runner.cmds[0]


def test_latest_mode_is_forced_by_params_even_when_ticket_has_a_time():
    runner = _use(_latest_payload({"algo:DYNAMIC_MAP": _group("2026-12-04 08:59:00")}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="算法动态地图日志最后是什么时候的",
            occurred_at="2026-12-03 22:20", params={"mode": "latest", "sources": "algo:DYNAMIC_MAP"})
    assert r.ok and r.meta["mode"] == "latest" and "--latest" in runner.cmds[0] and "algo:DYNAMIC_MAP" in runner.cmds[0]


def test_ticket_time_alone_keeps_window_mode_unless_latest_is_asked():
    assert F.wants_latest({"query": "x", "occurred_at": "2026-12-03 22:20"}) is False
    assert F.wants_latest({"query": "x", "params": {"mode": "latest"}, "occurred_at": "2026-12-03 22:20"}) is True
    assert F.wants_latest({"query": "x", "params": {"start": "2026-12-03 22:00", "end": "2026-12-03 22:10"}}) is False
    assert F.wants_latest({"query": "x"}) is True


def test_latest_renders_last_line_age_and_stale_warning():
    runner = _use(_latest_payload({"algo:DYNAMIC_MAP": _group("2026-12-03 10:00:00", mtime="2026-12-03 10:00:01",
                                                             age=82800)}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="算法动态地图的日志是什么时候的",
            params={"mode": "latest", "sources": "algo:DYNAMIC_MAP"})
    assert r.ok
    assert "超过 10 分钟没有新写入的来源（1 个" in r.text and "algo:DYNAMIC_MAP（2026-12-03）" in r.text
    assert "不能据此直接断定服务挂了" in r.text
    assert "只看了每个服务最新一个文件的末尾" in r.text


def test_latest_keyword_no_hit_never_claims_absence():
    _use(_latest_payload({"base.task": _group("2026-12-04 08:59:00", last_hit=None)}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="最近有没有心跳", params={"mode": "latest", "keywords": ["心跳", "heartbeat"]})
    assert r.ok and "最后命中 无（最新文件末尾内未命中）" in r.text and "不代表没有" in r.text


def test_latest_passes_keywords_and_vehicles_to_remote():
    runner = _use(_latest_payload({"base.task": _group("2026-12-04 08:59:00", last_hit="2026-12-04 08:58:00",
                                                       entries=["2026-12-04 08:58:00 心跳 XQE-2"])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="最近有没有心跳", params={"mode": "latest", "keywords": "心跳，heartbeat"})
    cmd = runner.cmds[0]
    assert r.ok and "--keyword" in cmd and "--vehicle" not in cmd  # 关键词按逗号切分，不按空格
    assert "最后命中原文" in r.text and "心跳 XQE-2" in r.text


def test_keywords_split_on_commas_not_spaces_and_are_bounded():
    assert F.resolve_keywords({"params": {"keywords": "heart beat, 心跳；心跳"}}) == ["heart beat", "心跳"]
    assert F.resolve_keywords({"params": {"keyword": ["心跳", "", "x" * 50, "ok\x01bad"]}}) == ["心跳"]
    assert len(F.resolve_keywords({"params": {"keywords": [f"k{i}" for i in range(20)]}})) == F._KW_MAX
    assert F.resolve_keywords({}) == []


def test_task_and_vehicle_aliases_from_other_platform_names():
    assert F.resolve_tasks({"params": {"taskNodeId": "TN-9"}}) == ["TN-9"]
    assert F.resolve_tasks({"params": {"task_node_id": "TN-10", "subtask_id": "S-1"}}) == ["TN-10", "S-1"]
    assert sorted(F.resolve_tasks({"params": {"taskId": "T-1", "taskNodeId": "T-1", "tasks": ["T-2"]}})) == ["T-1", "T-2"]
    assert F.resolve_tasks({"params": {"原子任务号": "AT-3"}}) == ["AT-3"]
    assert F.resolve_vehicles({"params": {"agv": "XQE-5"}, "query": ""}) == ["XQE-5"]
    assert F.resolve_vehicles({"params": {"robotId": "XQE-6"}, "query": ""}) == ["XQE-6"]


def test_window_sends_keywords_and_anchor_and_renders_nearest_hits():
    s = _src(["2026-12-03 22:19:50 [INFO] 心跳 ok"])
    s["nearest_before"] = "2026-12-03 22:19:50"
    s["nearest_after"] = None
    runner = _use(_window_payload({"base.task": s}, anchor="2026-12-03 22:20:00"))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="22:20 有没有心跳",
            params={"at": "2026-12-03 22:20", "keywords": ["心跳", "heartbeat"]})
    cmd = runner.cmds[0]
    assert "--anchor" in cmd and "--keyword" in cmd
    assert "时间点前最近命中 2026-12-03 22:19:50（早 10 秒），之后最近命中 无（" not in r.text  # 之后无命中的写法见下
    assert "时间点前最近命中 2026-12-03 22:19:50（早 10 秒）" in r.text and "之后最近命中 无" in r.text
    assert "关键词 心跳 / heartbeat" in r.text


def test_window_without_anchor_keeps_old_text_no_nearest_clause():
    runner = _use(_window_payload({"base.task": _src(["2026-12-03 22:10:00 [INFO] x XQE-2"])}))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="XQE-2 22:20 卡住", params={"at": "2026-12-03 22:20"})
    assert r.ok and "时间点前最近命中" not in r.text and "--anchor" in runner.cmds[0]


def test_fresh_sources_listed_individually_and_stale_collapsed():
    groups = {"algo:DYNAMIC_MAP": _group("2026-12-04 08:59:59", age=1),
              "algo:TMS-MAP-2": _group("2026-01-26 09:36:07", age=26955648),
              "algo:TMS-MAP-3": _group("2025-10-31 10:19:07", age=34469867)}
    _use(_latest_payload(groups))
    r = run(F.UspLogWindowCapability(), usp_env_id=1, query="服务还在写吗", params={"mode": "latest"})
    assert "- algo:DYNAMIC_MAP：最后一行日志 2026-12-04 08:59:59" in r.text          # 活跃的逐条列
    assert "- algo:TMS-MAP-2：" not in r.text                                        # 陈旧的不逐条列
    assert "（2 个，多为未在运行的模块" in r.text and "algo:TMS-MAP-2（2026-01-26）" in r.text


def test_anchor_keeps_seconds_for_nearest_hit_precision():
    # 共享解析器会把 HH:MM:SS 截成分钟；能力层必须保留秒，否则「离时间点最近」会差出整整几十秒
    assert F._to_dt("2026-12-04 09:17:48") == datetime(2026, 12, 4, 9, 17, 48)
    assert F._to_dt("2026-12-04 09:17") == datetime(2026, 12, 4, 9, 17, 0)
    assert F._to_dt("2026-12-4T9:05:07") == datetime(2026, 12, 4, 9, 5, 7)
    runner = _use(_window_payload({"base.mqtt": _src(["x"])}, anchor="2026-12-03 22:20:48"))
    run(F.UspLogWindowCapability(), usp_env_id=1, query="x", params={"at": "2026-12-03 22:20:48", "keywords": ["/state]"]})
    assert "--anchor" in runner.cmds[0] and "2026-12-03 22:20:48" in runner.cmds[0]


def test_utc_suffix_converted_to_cst():
    # 库里是 UTC：带 UTC / Z / +00:00 的时间必须换算成现场 CST（+8），不能原样当 CST 用
    assert F._to_dt("2026-12-04 01:20:00 UTC") == datetime(2026, 12, 4, 9, 20, 0)
    assert F._to_dt("2026-12-04T01:20:00Z") == datetime(2026, 12, 4, 9, 20, 0)
    assert F._to_dt("2026-12-04 01:20:30+00:00") == datetime(2026, 12, 4, 9, 20, 30)


def test_explicit_cst_offset_is_kept_as_cst():
    assert F._to_dt("2026-12-04 09:20:00 +08:00") == datetime(2026, 12, 4, 9, 20, 0)
    assert F._to_dt("2026-12-04 09:20 +0800") == datetime(2026, 12, 4, 9, 20, 0)


def test_naive_time_unchanged_and_no_tz_note_without_tz():
    assert F._to_dt("2026-12-04 09:20:15") == datetime(2026, 12, 4, 9, 20, 15)
    s, e, _anchor, notes = F.resolve_window({"params": {"at": "2026-12-04 09:20:15"}})
    assert e - s == timedelta(minutes=F.DEFAULT_WINDOW_MIN)
    assert not any("换算" in n for n in notes)


def test_resolve_window_converts_utc_anchor_and_notes_it():
    s, e, anchor, notes = F.resolve_window({"params": {"at": "2026-12-04 01:20:00 UTC", "before_minutes": 5, "after_minutes": 0}})
    assert anchor.startswith("锚点 2026-12-04 09:20:00")
    assert e == datetime(2026, 12, 4, 9, 20, 0)
    assert any("已换算为现场 CST" in n for n in notes)


# ───────────────────────── 任务号 ↔ 原子任务号扩展 ─────────────────────────

def test_expand_task_ids_pulls_node_ids_from_same_line_only():
    res = {"sources": {"base.task": {"entries": [
        "2026-12-04 09:58:36,181 Enqueued task node status change event: taskId=408667, taskNodeId=610802, status=CANCELED",
        "2026-12-04 09:58:37,000 unrelated taskNodeId=699999 without the task",
    ]}}}
    assert F.expand_task_ids(res, ["408667"]) == ["610802"]


def test_expand_task_ids_skips_wanted_ids_and_respects_cap():
    res = {"sources": {"s": {"entries": [
        "taskId=408667 taskNodeId=610801 task_node_id=610802 taskNodeId=610803 taskNodeId=610804 taskNodeId=610805",
    ]}}}
    got = F.expand_task_ids(res, ["408667", "610801"])
    assert "408667" not in got and "610801" not in got
    assert got == ["610802", "610803", "610804", "610805"][: F.MAX_EXPANDED_IDS]


def test_expand_task_ids_does_not_match_inside_longer_numbers():
    res = {"sources": {"s": {"entries": ["taskId=4086671 taskNodeId=610802"]}}}
    assert F.expand_task_ids(res, ["408667"]) == []


def test_window_run_repulls_with_node_ids_found_on_task_lines(monkeypatch):
    calls = []

    async def fake_pull(env_id, **kw):
        calls.append(sorted(kw.get("tasks") or []))
        if len(calls) == 1:
            entries = ["2026-12-04 09:58:36,181 taskId=408667, taskNodeId=610802, status=CANCELED"]
        else:  # 第二轮应当把原子任务号也带进去
            entries = ["2026-12-04 09:58:40,642 [order] id:610802,content:{...}"]
        return {"ok": True, "window": {"start": "x", "end": "y"}, "sources": {
            "base.task": {"count": len(entries), "entries": entries, "returned": len(entries)}},
            "missing_sources": [], "zero_selector_hits": [], "untimestamped_files": [],
            "unsupported_files": [], "unscanned_files": [], "archive_hints": [], "manifest": []}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_ops.pull_window", fake_pull)
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-04 09:58:36", "tasks": ["408667"]})
    assert r.ok
    assert calls == [["408667"], ["408667", "610802"]]
    assert "610802" in r.text and "两套号段" in r.text


def test_window_run_without_task_does_not_repull(monkeypatch):
    calls = []

    async def fake_pull(env_id, **kw):
        calls.append(1)
        return {"ok": True, "window": {}, "sources": {"s": {"count": 1, "entries": ["taskNodeId=610802 x"]}},
                "missing_sources": [], "zero_selector_hits": [], "untimestamped_files": [],
                "unsupported_files": [], "unscanned_files": [], "archive_hints": [], "manifest": []}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_ops.pull_window", fake_pull)
    run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-04 09:58:36", "vehicle": "XQE-3"})
    assert len(calls) == 1


# ───────────────────────── 任务号 ↔ 原子任务号扩展 ─────────────────────────

def test_expand_task_ids_pulls_node_ids_from_same_line_only():
    res = {"sources": {"base.task": {"entries": [
        "2026-12-04 09:58:36,181 Enqueued task node status change event: taskId=408667, taskNodeId=610802, status=CANCELED",
        "2026-12-04 09:58:37,000 unrelated taskNodeId=699999 without the task",
    ]}}}
    assert F.expand_task_ids(res, ["408667"]) == ["610802"]


def test_expand_task_ids_skips_wanted_ids_and_respects_cap():
    res = {"sources": {"s": {"entries": [
        "taskId=408667 taskNodeId=610801 task_node_id=610802 taskNodeId=610803 taskNodeId=610804 taskNodeId=610805",
    ]}}}
    got = F.expand_task_ids(res, ["408667", "610801"])
    assert "408667" not in got and "610801" not in got
    assert got == ["610802", "610803", "610804", "610805"][: F.MAX_EXPANDED_IDS]


def test_expand_task_ids_does_not_match_inside_longer_numbers():
    res = {"sources": {"s": {"entries": ["taskId=4086671 taskNodeId=610802"]}}}
    assert F.expand_task_ids(res, ["408667"]) == []


def test_window_run_repulls_with_node_ids_found_on_task_lines(monkeypatch):
    calls = []

    async def fake_pull(env_id, **kw):
        calls.append(sorted(kw.get("tasks") or []))
        if len(calls) == 1:
            entries = ["2026-12-04 09:58:36,181 taskId=408667, taskNodeId=610802, status=CANCELED"]
        else:  # 第二轮应当把原子任务号也带进去
            entries = ["2026-12-04 09:58:40,642 [order] id:610802,content:{...}"]
        return {"ok": True, "window": {"start": "x", "end": "y"}, "sources": {
            "base.task": {"count": len(entries), "entries": entries, "returned": len(entries)}},
            "missing_sources": [], "zero_selector_hits": [], "untimestamped_files": [],
            "unsupported_files": [], "unscanned_files": [], "archive_hints": [], "manifest": []}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_ops.pull_window", fake_pull)
    r = run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-04 09:58:36", "tasks": ["408667"]})
    assert r.ok
    assert calls == [["408667"], ["408667", "610802"]]
    assert "610802" in r.text and "两套号段" in r.text


def test_window_run_without_task_does_not_repull(monkeypatch):
    calls = []

    async def fake_pull(env_id, **kw):
        calls.append(1)
        return {"ok": True, "window": {}, "sources": {"s": {"count": 1, "entries": ["taskNodeId=610802 x"]}},
                "missing_sources": [], "zero_selector_hits": [], "untimestamped_files": [],
                "unsupported_files": [], "unscanned_files": [], "archive_hints": [], "manifest": []}

    monkeypatch.setattr("ai.agents.AiTaskPlatform.server_pull.usp_ops.pull_window", fake_pull)
    run(F.UspLogWindowCapability(), usp_env_id=1, params={"at": "2026-12-04 09:58:36", "vehicle": "XQE-3"})
    assert len(calls) == 1

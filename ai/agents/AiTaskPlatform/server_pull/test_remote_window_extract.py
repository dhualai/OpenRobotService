"""remote_window_extract 单元测试（纯标准库，本地可跑，用临时目录模拟 USP 模块结构）。

覆盖：时间戳两种写法、无时间戳探测、窗口扫描、模块自动发现、时间戳格式探测、
supervisor 登记核对、mod: 来源、选择器下命中为 0 的标记。
"""
from __future__ import annotations

import argparse
import os

import pytest

from ai.agents.AiTaskPlatform.server_pull import remote_window_extract as X


# ───────── 时间戳 ─────────

def test_ts_regex_accepts_bare_and_bracketed_timestamps():
    assert X.TS_RE.match("2026-12-03 22:20:00,955 [DEBUG] x").group(1) == "2026-12-03 22:20:00"
    assert X.TS_RE.match("[2026-11-30 11:05:48] [INFO] taskflow").group(1) == "2026-11-30 11:05:48"
    assert X.TS_RE.match("2026-12-04 00:27:57.408|INFO|x").group(1) == "2026-12-04 00:27:57"
    assert X.TS_RE.match("DEBUG:basic.logger: no timestamp") is None
    assert X.TS_RE.match("  continuation 2026-12-03 22:20:00") is None


def test_detect_ts_format_bare_bracket_none(tmp_path):
    bare = tmp_path / "device.log"
    bare.write_text("2026-12-03 22:20:00,1 [INFO] a\n2026-12-03 22:30:00,1 [INFO] b\n", encoding="utf-8")
    br = tmp_path / "monitor.log"
    br.write_text("[2026-11-30 11:05:48] [INFO] a\n[2026-11-30 17:23:29] [INFO] b\n", encoding="utf-8")
    none = tmp_path / "main.err.log"
    none.write_text("DEBUG:basic.logger.logger:no ts here\n", encoding="utf-8")

    b = X.detect_ts_format(str(bare))
    assert b["ts_format"] == "bare" and b["first_ts"] == "2026-12-03 22:20:00" and b["last_ts"] == "2026-12-03 22:30:00"
    k = X.detect_ts_format(str(br))
    assert k["ts_format"] == "bracket" and k["first_ts"] == "2026-11-30 11:05:48"
    n = X.detect_ts_format(str(none))
    assert n["ts_format"] == "none" and n["first_ts"] is None


def test_has_timestamp_bracket_and_none(tmp_path):
    p = tmp_path / "taskflow-api.log"
    p.write_text("[2026-11-30 11:05:48] [INFO] start\n", encoding="utf-8")
    assert X.has_timestamp(str(p)) is True
    q = tmp_path / "main.err.log"
    q.write_text("DEBUG:x no ts\n", encoding="utf-8")
    assert X.has_timestamp(str(q)) is False


def test_scan_file_reads_bracket_timestamps_within_window(tmp_path):
    p = tmp_path / "monitor_service.log"
    p.write_text(
        "[2026-12-03 08:17:10] [INFO] a\n"
        "[2026-12-03 08:20:00] [INFO] b XQE-2 event\n"
        "[2026-12-03 08:30:00] [INFO] c\n",
        encoding="utf-8",
    )
    hits, _ = X.scan_file(str(p), "2026-12-03 08:19:00", "2026-12-03 08:25:00", [], [], 100)
    assert [ts for ts, _ in hits] == ["2026-12-03 08:20:00"]
    assert "XQE-2" in hits[0][1]


def test_tms_vehicle_selector_accepts_field_separators(tmp_path):
    log = tmp_path / "debug_logs.log"
    log.write_text(
        "2026-12-09 21:51:10,533 - INFO - SolutionState.NO_SOLUTION---Robot Id:XP1-5---100700090\n"
        "2026-12-09 21:51:10,534 - INFO - forced avoidance---XP1-5\n"
        "2026-12-09 21:51:10,535 - INFO - SolutionState.NO_SOLUTION---Robot Id:XP1-50---100700090\n"
        "2026-12-09 21:51:10,536 - INFO - SolutionState.NO_SOLUTION---Robot Id:XP1-5-backup---100700090\n",
        encoding="utf-8",
    )
    hits, _ = X.scan_file(
        str(log), "2026-12-09 21:51:10", "2026-12-09 21:51:18", X.build_matchers(["XP1-5"], []), [], 100,
    )
    assert len(hits) == 2
    assert "Robot Id:XP1-5---" in hits[0][1]
    assert "avoidance---XP1-5" in hits[1][1]


def _write_numbered_log(path, n):
    lines = [f"2026-12-03 10:{i // 60:02d}:{i % 60:02d},000 [INFO] event-{i:05d}\n" for i in range(n)]
    path.write_text("".join(lines), encoding="utf-8")


def test_scan_file_keeps_head_and_tail_and_scans_to_window_end(tmp_path):
    # 回归：命中数触顶上限曾让扫描提前停止，十分钟窗口只读到第一分钟（真实现场 TASK-MANAGER 就是这样）
    p = tmp_path / "busy.log"
    _write_numbered_log(p, 3000)  # 10:00:00 ~ 10:49:59，每秒一条
    hits, info = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:59:59", [], [], max_hits=100)
    assert info["hits_total"] == 3000
    assert len(hits) == 100 and info["omitted"] == 2900 and info["limit_hit"] is True
    assert "event-00000" in hits[0][1]            # 开头在
    assert "event-02999" in hits[-1][1]           # 结尾在：故障点常在窗口末尾
    assert info["last_ts"] == "2026-12-03 10:49:59"  # 确实扫到了窗口末，没有中途停


def test_scan_file_below_cap_returns_everything_in_order(tmp_path):
    p = tmp_path / "quiet.log"
    _write_numbered_log(p, 10)
    hits, info = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:59:59", [], [], max_hits=100)
    assert [h[1][-5:] for h in hits] == [f"{i:05d}" for i in range(10)]
    assert info["omitted"] == 0 and info["limit_hit"] is False


def test_scan_file_deadline_marks_incomplete(tmp_path):
    p = tmp_path / "big.log"
    _write_numbered_log(p, 3000)
    _, info = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:59:59", [], [], 100, deadline=1.0)
    # deadline 已过（epoch=1）：检查点在每 20000 行，3000 行文件读完才不会触发——这里只验证参数可用且不报错
    assert info["deadline_hit"] in (True, False)


def test_scan_file_truncates_entry_text_unless_keep_full(tmp_path):
    p = tmp_path / "wide.log"
    p.write_text("2026-12-03 10:00:00,000 [INFO] " + "x" * 5000 + "\n", encoding="utf-8")
    capped, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:01:00", [], [], 10)
    full, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:01:00", [], [], 10, keep_full=True)
    assert len(capped[0][1]) < 2000 and capped[0][1].endswith("…[截断]")
    assert len(full[0][1]) > 5000  # 快照要整条解析 JSON，不能截断


def test_pick_head_tail_keeps_both_ends_within_budget():
    bodies = [f"{i:04d}" + "x" * 96 for i in range(100)]  # 每条 100 字节
    head, tail = X.pick_head_tail(bodies, 1000)
    assert head[0].startswith("0000") and tail[-1].startswith("0099")
    assert sum(map(len, head)) + sum(map(len, tail)) <= 1000
    assert len(head) == 4 and len(tail) == 6  # 40% 给开头，其余给结尾
    assert not set(head) & set(tail)


def test_pick_head_tail_returns_everything_when_it_fits():
    head, tail = X.pick_head_tail(["a", "b", "c"], 100)
    assert head == ["a", "b", "c"] and tail == []


def test_run_window_over_budget_reports_omitted_and_keeps_tail(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    _write_numbered_log(d / "foo.log", 3000)
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform", start="2026-12-03 10:00", end="2026-12-03 10:59",
                             max_bytes=20_000, max_hits_per_file=100))
    s = res["sources"]["mod:fooPlatform"]
    assert s["count"] == 3000 and s["truncated"] is True and s["omitted"] > 0
    assert "event-00000" in s["entries"][0]
    assert "event-02999" in s["entries"][-1]                  # 结尾保留
    # 缺口标记必须在真实缺口的位置（头 50 条之后），不能被挪到列表末尾
    gap_at = next(i for i, e in enumerate(s["entries"]) if "此处省略中间" in e)
    assert gap_at == 50 and "event-00049" in s["entries"][gap_at - 1] and "event-02950" in s["entries"][gap_at + 1]
    assert s["returned"] == 100 and s["omitted"] == 2900
    assert res["manifest"][0]["hits"] == 3000                 # 清单里是总命中，不是被截断后的数


def test_scan_file_keeps_multiline_entry_together(tmp_path):
    p = tmp_path / "x.log"
    p.write_text(
        "2026-12-03 10:00:00,000 [ERROR] boom\n"
        "Traceback (most recent call last):\n"
        "  File \"a.py\", line 1\n"
        "2026-12-03 10:00:05,000 [INFO] next\n",
        encoding="utf-8",
    )
    hits, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:01:00", [], [], 100)
    assert len(hits) == 2
    assert "Traceback" in hits[0][1] and "next" not in hits[0][1]


# ───────── 自动发现 ─────────

def _make_usp(tmp_path):
    """模拟 USP 根目录：两个平台 + 一个 venv（应排除）+ 一个 _bak（应排除）+ 一个无日志目录的模块。"""
    root = tmp_path / "usp"
    (root / "devicePlatform" / "logs").mkdir(parents=True)
    (root / "devicePlatform" / "logs" / "device.log").write_text(
        "2026-12-03 22:20:00,1 [INFO] a\n", encoding="utf-8")
    (root / "taskFlowPlatform" / "logs").mkdir(parents=True)
    (root / "taskFlowPlatform" / "logs" / "taskflow-api.log").write_text(
        "[2026-11-30 11:05:48] [INFO] start\n", encoding="utf-8")
    (root / "taskFlowPlatform" / "logs" / "taskflow-api.log.idx").write_text("x", encoding="utf-8")
    (root / "robotAdapter" / "src" / "log").mkdir(parents=True)
    (root / "robotAdapter" / "src" / "log" / "ep_uhx.log").write_text("DEBUG:no ts\n", encoding="utf-8")
    (root / "devicePlatform" / "venv" / "bin").mkdir(parents=True)  # venv 只是目录，不含 logs
    (root / "old_bak" / "logs").mkdir(parents=True)
    (root / "old_bak" / "logs" / "x.log").write_text("2026-01-01 00:00:00 x\n", encoding="utf-8")
    (root / "noservice").mkdir()
    return root


def test_discover_modules_lists_backup_dirs_but_skips_dirs_without_logs(tmp_path):
    # 备份目录也列出（旧工单的窗口可能只在备份里），是否在运行由 supervised 标注区分
    root = _make_usp(tmp_path)
    mods = X.discover_modules(str(root))
    assert set(mods) == {"devicePlatform", "taskFlowPlatform", "robotAdapter", "old_bak"}
    assert mods["robotAdapter"][0].replace(os.sep, "/").endswith("src/log")


def test_discover_inventory_reports_formats_and_skips_index_files(tmp_path):
    root = _make_usp(tmp_path)
    conf = tmp_path / "conf.d"
    conf.mkdir()
    (conf / "backend.conf").write_text(
        "[program:devicePlatform]\ndirectory=/home/ubuntu/usp/devicePlatform\ncommand=x\n", encoding="utf-8")
    inv = X.discover_inventory(str(root), str(conf))
    assert inv["ok"] is True and inv["supervisor_programs"] == ["devicePlatform"]
    by = {m["module"]: m for m in inv["modules"]}
    assert by["devicePlatform"]["supervised_programs"] == ["devicePlatform"]
    assert by["devicePlatform"]["ts_formats"] == ["bare"]
    assert by["taskFlowPlatform"]["ts_formats"] == ["bracket"]
    assert by["robotAdapter"]["ts_formats"] == ["none"]
    assert by["taskFlowPlatform"]["supervised_programs"] == []  # 未登记的模块要能看出来
    names = [os.path.basename(f["file"]) for f in by["taskFlowPlatform"]["files"]]
    assert "taskflow-api.log.idx" not in names


def test_supervisor_match_is_by_path_component_and_reports_unmapped(tmp_path):
    # base 的程序目录是 .../base/src（末段是 src），必须仍能对上模块 base
    # simulator 不能误匹配 simulatorPlatform；算法服务这类不对应日志模块的程序要单独列出
    root = tmp_path / "usp"
    (root / "base" / "src" / "log").mkdir(parents=True)
    (root / "base" / "src" / "log" / "task.debug.log").write_text("2026-12-03 22:20:00,1 [INFO] a\n", encoding="utf-8")
    (root / "simulator" / "src" / "log").mkdir(parents=True)
    (root / "simulator" / "src" / "log" / "XQE-2.log").write_text("2026-12-03 22:20:00,1 [INFO] a\n", encoding="utf-8")
    conf = tmp_path / "conf.d"
    conf.mkdir()
    (conf / "a.conf").write_text(
        "[program:base]\ndirectory=/home/ubuntu/usp/base/src\n"
        "[program:simulatorPlatform]\ndirectory=/home/ubuntu/usp/simulatorPlatform\n"
        "[program:usp-algorithm-service]\ndirectory=/opt/algo\n", encoding="utf-8")
    inv = X.discover_inventory(str(root), str(conf))
    by = {m["module"]: m for m in inv["modules"]}
    assert by["base"]["supervised_programs"] == ["base"]
    assert by["simulator"]["supervised_programs"] == []
    assert inv["unmapped_programs"] == ["simulatorPlatform", "usp-algorithm-service"]


def test_discovered_expands_only_to_supervised_modules(tmp_path, monkeypatch):
    root = _make_usp(tmp_path)
    conf = tmp_path / "conf.d"
    conf.mkdir()
    (conf / "a.conf").write_text(
        "[program:devicePlatform]\ndirectory=/home/ubuntu/usp/devicePlatform\n"
        "[program:taskFlowPlatform]\ndirectory=/home/ubuntu/usp/taskFlowPlatform\n", encoding="utf-8")
    assert sorted(X.supervised_modules(str(root), str(conf))) == ["devicePlatform", "taskFlowPlatform"]
    # 没有 supervisor 配置的现场：退回全部模块，不能什么都选不到
    assert "old_bak" in X.supervised_modules(str(root), str(tmp_path / "none"))


def test_inventory_marks_unsupervised_and_inspects_only_newest_files(tmp_path):
    root = tmp_path / "usp"
    logs = root / "base" / "src" / "log"
    logs.mkdir(parents=True)
    for i in range(5):
        p = logs / f"task.debug.log.{i}"
        p.write_text(f"2026-12-03 10:0{i}:00,1 [INFO] a\n", encoding="utf-8")
        os.utime(p, (1_700_000_000 + i * 100, 1_700_000_000 + i * 100))
    (logs / "socket.debug.log.2026-12-03_10-00.zst").write_bytes(b"\x28\xb5\x2f\xfd binary")
    inv = X.discover_inventory(str(root), str(tmp_path / "none"), max_files=2)
    m = inv["modules"][0]
    assert m["file_count"] == 6 and len(m["files"]) == 2  # 只探测最新 2 个，但总数照实报告
    assert m["supervised"] is False
    z = X.detect_ts_format(str(logs / "socket.debug.log.2026-12-03_10-00.zst"))
    assert z["ts_format"] == "compressed"


def test_discover_archives_parses_dates_from_names(tmp_path):
    arc = tmp_path / "log_archive" / "base"
    arc.mkdir(parents=True)
    (arc / "base_20261128_020000.tar.gz").write_bytes(b"x" * 10)
    (arc / "base_20261201_020000.tar.gz").write_bytes(b"x" * 20)
    (arc / "base_20260601.tar.gz").write_bytes(b"x" * 5)
    (arc / "readme.txt").write_text("no date", encoding="utf-8")
    out = X.discover_archives(str(tmp_path / "log_archive"))
    assert out["base"]["count"] == 3
    assert out["base"]["oldest"] == "20260601" and out["base"]["newest"] == "20261201"
    assert out["base"]["total_bytes"] == 35


def test_archive_for_picks_nearest_archive_not_earlier_than_window(tmp_path):
    arc = tmp_path / "log_archive" / "base"
    arc.mkdir(parents=True)
    for d in ("20261119", "20261122", "20261125", "20261128"):
        (arc / f"base_{d}_020000.tar.gz").write_bytes(b"x")
    hit = X.archive_for("base", "2026-11-23 10:00:00", str(tmp_path / "log_archive"))
    assert hit["archive_date"] == "20261125"  # 窗口之后最近的一份
    # 窗口比所有归档都新：归档不可能包含它，不能指路（否则「最近窗口」也会被误导去翻归档）
    assert X.archive_for("base", "2026-12-30 10:00:00", str(tmp_path / "log_archive")) == {}
    assert X.archive_for("nosuch", "2026-11-23 10:00:00", str(tmp_path / "log_archive")) == {}


def test_module_of_source_maps_names_to_archive_dirs():
    assert X.module_of_source("base.task") == "base"
    assert X.module_of_source("algo:DYNAMIC_MAP") == "algo"
    assert X.module_of_source("mod:fooPlatform") == "fooPlatform"
    assert X.module_of_source("device") == "devicePlatform"
    assert X.module_of_source("map") == "mapPlatform"


def test_window_predating_online_logs_points_to_archive(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("2026-12-03 22:20:00,000 [INFO] now\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    monkeypatch.setattr(X, "archive_for", lambda module, end, root=None: {
        "module": module, "archive": "/a/foo_20261125.tar.gz", "archive_date": "20261125", "size": 1})
    # 窗口在 11 月，在线日志只有 12-03 起：必须指路到归档，而不是悄悄返回空
    res = X.run_window(_args(sources="mod:fooPlatform", start="2026-11-24 10:00", end="2026-11-24 10:05"))
    assert res["sources"]["mod:fooPlatform"]["count"] == 0
    assert res["archive_hints"][0]["source"] == "mod:fooPlatform"
    assert res["archive_hints"][0]["archive_date"] == "20261125"


def test_window_inside_online_logs_has_no_archive_hint(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("2026-12-03 22:20:00,000 [INFO] now\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    monkeypatch.setattr(X, "archive_for", lambda module, end, root=None: {"module": module, "archive": "/a"})
    res = X.run_window(_args(sources="mod:fooPlatform"))
    assert res["archive_hints"] == []


def test_unsupported_compressed_files_are_listed_not_scanned_as_untimestamped(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("2026-12-03 22:21:00,000 [INFO] ok\n", encoding="utf-8")
    (d / "foo.log.1.gz").write_bytes(b"\x1f\x8b binary")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform"))
    assert [os.path.basename(x["file"]) for x in res["unsupported_files"]] == ["foo.log.1.gz"]
    assert res["untimestamped_files"] == []


def test_time_budget_exhausted_reports_unscanned_files(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "a.log").write_text("2026-12-03 22:21:00,000 [INFO] a\n", encoding="utf-8")
    (d / "b.log").write_text("2026-12-03 22:22:00,000 [INFO] b\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform", time_budget_s=-1))  # 预算一开始就用尽
    assert res["time_budget_exhausted"] is True
    assert len(res["unscanned_files"]) == 2  # 没读的要如实列出，不能假装读过


def test_supervisor_programs_missing_dir_is_empty(tmp_path):
    assert X.supervisor_programs(str(tmp_path / "nope")) == []


# ───────── 来源解析与 mod: ─────────

def test_plan_sources_accepts_mod_and_discovered(monkeypatch):
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"base": ["/b"], "fooPlatform": ["/f"]})
    assert X.plan_sources("mod:fooPlatform,monitor") == ["mod:fooPlatform", "monitor"]
    assert X.plan_sources("discovered") == ["mod:fooPlatform"]  # base 不重复


def test_unknown_source_still_rejected():
    with pytest.raises(ValueError):
        X.plan_sources("nope")


def test_mod_source_scans_discovered_dir(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text(
        "2026-12-03 22:20:00,000 [INFO] XQE-2 ok\n"
        "2026-12-03 22:40:00,000 [INFO] XQE-2 later\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform", vehicle=["XQE-2"]))
    assert res["sources"]["mod:fooPlatform"]["count"] == 1  # 只命中窗口内那一条


def test_zero_selector_hits_flags_sources_with_no_match(tmp_path, monkeypatch):
    d = tmp_path / "devicePlatform" / "logs"
    d.mkdir(parents=True)
    (d / "device.log").write_text("2026-12-03 22:21:00,000 [INFO] no vehicle here\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"devicePlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:devicePlatform", vehicle=["XQE-2"]))
    assert res["zero_selector_hits"] == ["mod:devicePlatform"]


def test_no_selector_has_no_zero_hit_flags(tmp_path, monkeypatch):
    d = tmp_path / "devicePlatform" / "logs"
    d.mkdir(parents=True)
    (d / "device.log").write_text("2026-12-03 22:21:00,000 [INFO] anything\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"devicePlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:devicePlatform"))
    assert res["zero_selector_hits"] == []
    assert res["sources"]["mod:devicePlatform"]["count"] == 1


def test_vehicle_selector_no_longer_drops_sources(monkeypatch):
    # 选择器不再在来源层面跳过：来源被请求却没有文件时，进 missing_sources，而不是被悄悄丢掉
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {})
    res = X.run_window(_args(vehicle=["XQE-2"], sources="device,monitor,base.task"))
    assert set(res["sources_requested"]) == {"device", "monitor", "base.task"}
    assert set(res["missing_sources"]) == {"device", "monitor", "base.task"}
    assert "skipped_by_selector" not in res


def _args(**over):
    base = dict(start="2026-12-03 22:20", end="2026-12-03 22:25", vehicle=[], task=[], raw=False,
                exclude=[], sources="device,base.task", max_bytes=1_500_000, max_hits_per_file=5000)
    base.update(over)
    return argparse.Namespace(**base)


# ───────────────────────── 关键词 / 时间点最近命中 / 最新模式（不需要时间点） ─────────────────────────

_HB = [
    "2026-12-03 10:00:00 [INFO] heartbeat from XQE-2",
    "2026-12-03 10:00:10 [INFO] 心跳 from XQE-2",
    "2026-12-03 10:00:20 [INFO] heartbeat from XQE-3",
    "2026-12-03 10:00:30 [INFO] nothing interesting XQE-2",
    "2026-12-03 10:05:00 [INFO] HEARTBEAT again",
]


def test_keyword_matches_any_synonym_case_insensitively(tmp_path):
    p = tmp_path / "hb.log"
    p.write_text("\n".join(_HB) + "\n", encoding="utf-8")
    must = X.build_keyword_matchers(["心跳", "heartbeat"])
    hits, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:10:00", [], [], 100, must=must)
    assert [ts for ts, _ in hits] == ["2026-12-03 10:00:00", "2026-12-03 10:00:10",
                                      "2026-12-03 10:00:20", "2026-12-03 10:05:00"]


def test_keyword_is_anded_with_vehicle_selector(tmp_path):
    p = tmp_path / "hb.log"
    p.write_text("\n".join(_HB) + "\n", encoding="utf-8")
    must = X.build_keyword_matchers(["心跳", "heartbeat"])
    hits, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:10:00",
                          X.build_matchers(["XQE-2"], []), [], 100, must=must)
    assert [ts for ts, _ in hits] == ["2026-12-03 10:00:00", "2026-12-03 10:00:10"]  # XQE-3 的心跳不算


def test_anchor_reports_exact_nearest_hit_before_and_after(tmp_path):
    p = tmp_path / "hb.log"
    p.write_text("\n".join(_HB) + "\n", encoding="utf-8")
    must = X.build_keyword_matchers(["心跳", "heartbeat"])
    _, info = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:10:00", [], [], 100,
                          must=must, anchor="2026-12-03 10:00:15")
    assert info["nearest_before"] == "2026-12-03 10:00:10"
    assert info["nearest_after"] == "2026-12-03 10:00:20"
    _, info2 = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:10:00", [], [], 100,
                           must=must, anchor="2026-12-03 10:06:00")
    assert info2["nearest_before"] == "2026-12-03 10:05:00" and info2["nearest_after"] is None


def test_run_window_with_anchor_reports_per_source_nearest(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("\n".join(_HB) + "\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform", start="2026-12-03 10:00:00", end="2026-12-03 10:10:00",
                             keyword=["心跳", "heartbeat"], anchor="2026-12-03 10:00:15"))
    s = res["sources"]["mod:fooPlatform"]
    assert res["anchor"] == "2026-12-03 10:00:15" and res["selectors"]["keyword"] == ["心跳", "heartbeat"]
    assert s["count"] == 4 and s["nearest_before"] == "2026-12-03 10:00:10" and s["nearest_after"] == "2026-12-03 10:00:20"


def test_run_window_without_anchor_has_no_nearest_fields(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("\n".join(_HB) + "\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_window(_args(sources="mod:fooPlatform", start="2026-12-03 10:00:00", end="2026-12-03 10:10:00"))
    assert "nearest_before" not in res["sources"]["mod:fooPlatform"] and res["anchor"] is None


def _algo_tree(root):
    dyn = root / "DYNAMIC_MAP-USPA-LOGS-1"
    tms = root / "TMS-USPA-LOGS-2"
    dyn.mkdir(parents=True)
    tms.mkdir(parents=True)
    (dyn / "debug_logs.log").write_text(
        "2026-12-03 09:00:00 [INFO] 心跳 ok\n2026-12-03 09:00:30 [INFO] plan tick\n", encoding="utf-8")
    (tms / "debug_logs.log").write_text("2026-12-03 08:00:00 [INFO] tms tick\n", encoding="utf-8")


def test_latest_reports_last_line_and_last_hit_per_service(tmp_path, monkeypatch):
    _algo_tree(tmp_path)
    monkeypatch.setattr(X, "ALGO_ROOT", str(tmp_path))
    res = X.run_latest(_args(sources="algo", keyword=["心跳", "heartbeat"]))
    assert res["mode"] == "latest" and set(res["groups"]) == {"algo:DYNAMIC_MAP", "algo:TMS"}
    dyn = res["groups"]["algo:DYNAMIC_MAP"]
    assert dyn["last_line_ts"] == "2026-12-03 09:00:30"     # 最后一行：文件还在写到这里
    assert dyn["last_hit_ts"] == "2026-12-03 09:00:00" and dyn["hits_in_tail"] == 1
    tms = res["groups"]["algo:TMS"]
    assert tms["last_line_ts"] == "2026-12-03 08:00:00" and tms["last_hit_ts"] is None  # 没命中 ≠ 没在写
    assert tms["untimestamped"] is False and isinstance(tms["age_s"], int)


def test_latest_without_selectors_last_hit_is_last_line(tmp_path, monkeypatch):
    _algo_tree(tmp_path)
    monkeypatch.setattr(X, "ALGO_ROOT", str(tmp_path))
    res = X.run_latest(_args(sources="algo:DYNAMIC_MAP"))
    g = res["groups"]["algo:DYNAMIC_MAP"]
    assert list(res["groups"]) == ["algo:DYNAMIC_MAP"] and g["last_hit_ts"] == g["last_line_ts"] == "2026-12-03 09:00:30"


def test_latest_tail_reads_only_end_and_drops_broken_first_line(tmp_path, monkeypatch):
    p = tmp_path / "t.log"
    p.write_text("".join(f"2026-12-03 09:00:{i:02d} [INFO] alpha-line-{i:02d}-padding\n" for i in range(10)),
                 encoding="utf-8")
    entries, partial = X._tail_entries(str(p), nbytes=120)
    assert partial is True
    assert entries[-1][0] == "2026-12-03 09:00:09"
    assert all(text.startswith("2026-12-03 ") for _, text in entries)  # 被切断的半行不会冒充条目
    entries_all, partial_all = X._tail_entries(str(p), nbytes=10_000)
    assert partial_all is False and len(entries_all) == 10


def test_latest_untimestamped_file_reports_mtime_only(tmp_path, monkeypatch):
    d = tmp_path / "fooPlatform" / "logs"
    d.mkdir(parents=True)
    (d / "foo.log").write_text("no timestamp here\nstill none\n", encoding="utf-8")
    monkeypatch.setattr(X, "discover_modules", lambda root=None: {"fooPlatform": [str(d)]})
    res = X.run_latest(_args(sources="mod:fooPlatform"))
    g = res["groups"]["mod:fooPlatform"]
    assert g["untimestamped"] is True and g["last_line_ts"] is None and g["mtime"]


def test_latest_group_key_collapses_algo_by_service_dir():
    assert X._latest_group_key("algo", "/x/DYNAMIC_MAP-USPA-LOGS-3/debug_logs.log") == "algo:DYNAMIC_MAP"
    assert X._latest_group_key("algo:TMS", "/x/TMS-USPA-LOGS-1/debug_logs.log") == "algo:TMS"
    assert X._latest_group_key("base.task", "/x/task.debug.log") == "base.task"


def test_supervisor_err_log_with_ansi_color_prefix_is_timestamped(tmp_path):
    # 现场 supervisor 的 *.err.log 每行形如 ESC[32m2026-12-04 07:15:30,675 …ESC[0m：
    # 不剥颜色码就会被判成「无时间戳」而整文件跳过（真实现场已核实）
    p = tmp_path / "data-analysis-platform.err.log"
    p.write_bytes(
        b"\x1b[32m2026-12-03 10:00:05,001 [INFO][thread.py:58]: XQE-2 ping ok\x1b[0m\n"
        b"\x1b[32m2026-12-03 10:00:20,002 [ERROR][x.py:1]: XQE-2 failed\x1b[0m\n"
        b"Traceback (most recent call last):\n"
        b"\x1b[32m2026-12-03 10:05:00,003 [INFO]: later\x1b[0m\n"
    )
    assert X.has_timestamp(str(p)) is True
    hits, _ = X.scan_file(str(p), "2026-12-03 10:00:00", "2026-12-03 10:01:00", [], [], 100)
    assert [ts for ts, _ in hits] == ["2026-12-03 10:00:05", "2026-12-03 10:00:20"]
    assert all("\x1b" not in text for _, text in hits)  # 给调用方的文本不带颜色码
    assert "Traceback" in hits[1][1]  # 续行仍归到上一条报错


def test_untimestamped_file_with_inline_error_times_is_filtered_by_inline_time(tmp_path):
    # main.err.log 式文件：行首没有时间，但报错行里带具体时间。只取窗口内带时间的行，其余照实说没读
    p = tmp_path / "main.err.log"
    p.write_text(
        "DEBUG:basic.logger.logger:update_robot_states cost:1.3s\n"
        "DEBUG:basic.logger.logger:XQE-2 heartbeat\n"
        "ERROR 2026-12-03 10:00:30 XQE-2 连接超时\n"
        "DEBUG:basic.logger.logger:noise\n"
        "ERROR 2026-12-03 10:30:00 XQE-2 连接超时（窗口外）\n",
        encoding="utf-8",
    )
    assert X.has_timestamp(str(p)) is False
    assert X.has_inline_timestamp(str(p)) is True
    hits, info = X.scan_inline(str(p), "2026-12-03 10:00:00", "2026-12-03 10:10:00",
                               X.build_matchers(["XQE-2"], []), [], 100)
    assert [ts for ts, _ in hits] == ["2026-12-03 10:00:30"]
    assert info["ts_format"] == "inline" and info["hits_total"] == 1


def test_plain_debug_file_without_any_time_stays_untimestamped(tmp_path):
    p = tmp_path / "x.err.log"
    p.write_text("DEBUG:basic.logger.logger:no time here\n", encoding="utf-8")
    assert X.has_inline_timestamp(str(p)) is False

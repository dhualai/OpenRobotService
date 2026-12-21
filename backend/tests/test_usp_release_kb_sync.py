import importlib.util
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parents[1] / "scripts" / "usp_release_kb_sync.py"


def _load():
    spec = importlib.util.spec_from_file_location("usp_release_kb_sync", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sync = _load()


def test_build_markdown_from_database_sections():
    release = {
        "version": "2.11.1",
        "date": "2026-12-04",
        "added": "新增与优化功能（2）\n- 网格功能\n- 交管资源接口",
        "fixed": "修复的问题（1）\n- [地图]库位连接提示",
        "remark": "其他缺陷处理（1）\n- 设计如此",
        "notes": [{"title": "地图", "relative": "v1.2", "note": "库位连接调整"}],
    }
    text = sync.build_markdown(release)
    assert text.startswith("## v2.11.1（2026-12-04）")
    assert "v2.11.1 版本新增 2 项功能、修复 1 个问题。" in text
    assert "### 新增与优化功能（2）" in text
    assert "- 网格功能" in text
    assert "### 修复的问题（1）" in text
    assert "### 备注" in text
    assert "### 模块变更说明（1）" in text
    assert "- 地图（v1.2）：库位连接调整" in text


def test_empty_sections_use_database_placeholder():
    release = {"version": "2.10.2", "date": "2026-11-13", "added": "", "fixed": "", "remark": "", "notes": []}
    text = sync.build_markdown(release)
    assert "新增 0 项功能、修复 0 个问题" in text
    assert "- 本版本数据库未记录新增功能。" in text
    assert "- 本版本数据库未记录修复问题。" in text
    assert "### 备注" not in text


@pytest.mark.parametrize(("raw", "count", "body"), [
    ("新增与优化功能（3）\n- a\n- b\n- c", 3, "- a\n- b\n- c"),
    ("- a\n- b", 2, "- a\n- b"),
    ("", 0, ""),
])
def test_split_section(raw, count, body):
    assert sync._split_section(raw, "新增与优化功能") == (count, body)


@pytest.mark.parametrize(("value", "expected"), [
    (datetime(2026, 12, 11, 20, 0), "2026-12-12"),  # naive 视为 UTC，转 +8
    (datetime(2026, 12, 11, 20, 0, tzinfo=timezone.utc), "2026-12-12"),
    (datetime(2026, 12, 11, 20, 0, tzinfo=timezone.utc).astimezone(sync.CHINA), "2026-12-12"),
])
def test_local_date(value, expected):
    assert sync._local_date(value) == expected


def test_has_release_items():
    base = {"added": "", "fixed": "", "remark": "", "notes": []}
    assert not sync.has_release_items({**base, "notes": [{"title": "a", "relative": "", "note": "b"}]})
    assert sync.has_release_items({**base, "added": "新增与优化功能（1）\n- 网格功能"})
    assert sync.has_release_items({**base, "fixed": "修复的问题（1）\n- 修复 X"})
    assert sync.has_release_items({**base, "remark": "其他缺陷处理（1）\n- 设计如此"})


def _patch_common(monkeypatch, tmp_path, releases, ingest_calls):
    monkeypatch.setattr(sync, "resolve_settings", lambda args: ("sqlite://", "k" * 32))
    monkeypatch.setattr(sync, "load_published", lambda engine, crypto: releases)
    monkeypatch.setattr(sync, "ingest_document", lambda path, kb_root: ingest_calls.append(path))
    monkeypatch.setattr(sys, "argv", [
        "usp_release_kb_sync.py", "--kb-root", str(tmp_path),
        "--state", str(tmp_path / "state.json"), "--ingest",
    ])


def test_main_skips_empty_release_and_keeps_existing_file(tmp_path, monkeypatch, capsys):
    history = tmp_path / "team" / "USP" / "release_notes" / "版本历史"
    history.mkdir(parents=True)
    target = history / "2026-09-18 v2.8.3 功能与问题.md"
    good = "## v2.8.3（2026-09-18）\n\nv2.8.3 版本新增 10 项功能、修复 33 个问题。\n"
    target.write_text(good, encoding="utf-8")
    ingest_calls = []
    _patch_common(monkeypatch, tmp_path, [{
        "id": "1", "version": "2.8.3", "date": "2026-09-23",
        "added": "", "fixed": "", "remark": "",
        "notes": [{"title": "业务分配", "relative": "v1.3", "note": "限流同时看当前任务与任务栈"}],
    }], ingest_calls)

    assert sync.main() == 0
    assert target.read_text(encoding="utf-8") == good
    assert ingest_calls == []
    assert not (tmp_path / "state.json").exists()
    assert "[SKIP] v2.8.3" in capsys.readouterr().out


def test_main_updates_when_release_has_items(tmp_path, monkeypatch):
    history = tmp_path / "team" / "USP" / "release_notes" / "版本历史"
    history.mkdir(parents=True)
    ingest_calls = []
    _patch_common(monkeypatch, tmp_path, [{
        "id": "1", "version": "2.11.1", "date": "2026-12-04",
        "added": "新增与优化功能（1）\n- 网格功能", "fixed": "", "remark": "", "notes": [{"title": "x", "relative": "", "note": "y"}],
    }], ingest_calls)

    assert sync.main() == 0
    target = history / "2026-12-04 v2.11.1 功能与问题.md"
    assert target.is_file()
    assert "网格功能" in target.read_text(encoding="utf-8")
    assert ingest_calls == [target]
    assert "2.11.1" in (tmp_path / "state.json").read_text(encoding="utf-8")


def test_read_portal_conf_permission_error_returns_empty(tmp_path, monkeypatch, capsys):
    conf = tmp_path / "kb.conf"
    conf.write_text('DATABASE_URL="x"\n', encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError("denied")))
    assert sync._read_portal_conf(str(conf)) == {}
    assert "无法读取门户配置" in capsys.readouterr().out

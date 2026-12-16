import importlib.util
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

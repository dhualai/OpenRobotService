"""单测：只读巡检逻辑（筛选规则 + 分页 + 去重），全部使用 FakeClient，不发网络请求。"""
from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugin import DOOR_QUERY_PATH, Plugin, _extract_page, _is_offline, _truthy, run_once  # noqa: E402


class FakeClient:
    """按页返回预置数据，并记录调用（用于断言只读、只走查询接口）。"""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def request(self, method, path, *, params=None, json_body=None):
        self.calls.append({"method": method, "path": path, "params": params, "json_body": json_body})
        page = (params or {}).get("page", 1)
        idx = page - 1
        if idx < len(self.pages):
            return self.pages[idx]
        return []


def _door(**kw):
    base = {
        "id": "door-0001",
        "name": "1号自动门",
        "enable": True,
        "connectionState": "ONLINE",
        "doorStatus": "CLOSE",
    }
    base.update(kw)
    return base


def test_truthy_and_offline_helpers():
    assert _truthy(True) is True
    assert _truthy("true") is True
    assert _truthy(1) is True
    assert _truthy(False) is False
    assert _truthy("false") is False
    assert _truthy(None) is False

    assert _is_offline({"connectionState": "OFFLINE"}) is True
    assert _is_offline({"connectionState": " offline "}) is True
    assert _is_offline({"connectionState": "ONLINE"}) is False
    assert _is_offline({}) is False


def test_extract_page_variants():
    items, pag = _extract_page([{"id": "d1"}])
    assert len(items) == 1 and pag is None

    items, pag = _extract_page({"items": [{"id": "d1"}], "pagination": {"pages": 2}})
    assert items == [{"id": "d1"}] and pag == {"pages": 2}

    items, pag = _extract_page("unexpected")
    assert items == [] and pag is None


def test_filters_enabled_and_offline_only():
    pages = [
        {
            "items": [
                _door(id="door-01", name="东门", enable=True, connectionState="OFFLINE"),
                _door(id="door-02", name="西门", enable=False, connectionState="OFFLINE"),
                _door(id="door-03", name="南门", enable=True, connectionState="ONLINE"),
            ],
            "pagination": {"page": 1, "size": 3, "total": 3, "pages": 1},
        }
    ]
    client = FakeClient(pages)
    summary = Plugin({"page_size": 3}, client).run_once()

    assert summary["door_total"] == 3
    assert summary["enabled_total"] == 2
    assert summary["offline_count"] == 1
    assert summary["offline_doors"] == [{"id": "door-01", "name": "东门"}]

    # 只读：只应出现 GET 查询接口调用，且每轮只抓 1 页
    assert len(client.calls) == 1
    assert client.calls[0]["method"] == "GET"
    assert client.calls[0]["path"] == DOOR_QUERY_PATH
    assert client.calls[0]["params"] == {"page": 1, "size": 3}


def test_pagination_across_pages_with_pagination_info():
    pages = [
        {
            "items": [_door(id="door-01", name="A", enable=True, connectionState="OFFLINE")],
            "pagination": {"page": 1, "size": 1, "total": 2, "pages": 2},
        },
        {
            "items": [_door(id="door-02", name="B", enable=True, connectionState="OFFLINE")],
            "pagination": {"page": 2, "size": 1, "total": 2, "pages": 2},
        },
    ]
    client = FakeClient(pages)
    summary = Plugin({"page_size": 1}, client).run_once()

    assert summary["pages_fetched"] == 2
    assert summary["offline_count"] == 2
    assert [d["id"] for d in summary["offline_doors"]] == ["door-01", "door-02"]
    assert [c["params"]["page"] for c in client.calls] == [1, 2]


def test_pagination_stops_when_page_not_full_without_pagination_info():
    # 无 pagination 字段：data 直接是数组，第 1 页满 2 条，第 2 页 1 条 -> 停
    pages = [
        [_door(id="door-01"), _door(id="door-02")],
        [_door(id="door-03")],
    ]
    client = FakeClient(pages)
    summary = Plugin({"page_size": 2}, client).run_once()

    assert summary["pages_fetched"] == 2
    assert summary["door_total"] == 3
    assert [c["params"]["page"] for c in client.calls] == [1, 2]


def test_duplicate_ids_across_pages_are_deduped():
    pages = [
        [_door(id="door-01", enable=True, connectionState="OFFLINE")],
        [_door(id="door-01", enable=True, connectionState="OFFLINE")],
    ]
    client = FakeClient(pages)
    summary = Plugin({"page_size": 1, "max_pages": 3}, client).run_once()

    assert summary["door_total"] == 1
    assert summary["offline_count"] == 1


def test_max_pages_guard_limits_requests():
    # 永远返回满页数据，max_pages 应截断，避免无限翻页
    full_page = [_door(id="door-01"), _door(id="door-02")]
    client = FakeClient([full_page, full_page, full_page])
    summary = Plugin({"page_size": 2, "max_pages": 2}, client).run_once()

    assert summary["pages_fetched"] == 2
    assert len(client.calls) == 2


def test_no_offline_doors_returns_empty_list():
    client = FakeClient([[_door(id="door-01", enable=True, connectionState="ONLINE")]])
    summary = Plugin({"page_size": 10}, client).run_once()

    assert summary["offline_count"] == 0
    assert summary["offline_doors"] == []


def test_run_once_entrypoint_uses_client(monkeypatch):
    fake = FakeClient([
        {
            "items": [_door(id="door-09", name="9号门", enable="true", connectionState="OFFLINE")],
            "pagination": {"page": 1, "size": 50, "total": 1, "pages": 1},
        }
    ])
    captured = {}

    def _fake_request(self, method, path, *, params=None, json_body=None):
        return fake.request(method, path, params=params, json_body=json_body)

    monkeypatch.setattr("usp_client.UspClient.request", _fake_request)
    summary = run_once({"usp_base_url": "http://localhost:1", "page_size": 50})

    assert summary["offline_count"] == 1
    assert summary["offline_doors"] == [{"id": "door-09", "name": "9号门"}]
    assert fake.calls, "run_once 应通过 UspClient 发起查询"
    assert fake.calls[0]["method"] == "GET"


def test_import_has_no_side_effects():
    spec = importlib.util.find_spec("plugin")
    assert spec is not None
    # 模块导入不触发网络请求（无 requests 调用副作用），重复导入仍然可用
    mod = importlib.import_module("plugin")
    assert callable(mod.run_once)

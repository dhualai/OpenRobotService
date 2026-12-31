from __future__ import annotations

import csv
import json
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from plugin_agent.agent.catalog import Catalog
from plugin_agent.agent.catalog_store import (
    import_interface_files,
    import_legacy_catalog,
    snapshot_path,
)
from plugin_agent.agent.config import CATALOG_PATH, CATALOG_VERSIONS_DIR
from plugin_agent.agent.mock_usp import MockUspServer
from plugin_agent.agent.smoke import resolve_scenario, run_smoke
from plugin_agent.agent.validator import validate_plugin

HEADERS = [
    "接口ID", "接口名称", "所属模块", "接口负责人", "方法", "路径",
    "危险接口（是/否）", "入参（一行一个字段）", "出参（一行一个字段）",
    "请求示例", "响应示例", "首次引入版本", "状态（正常/废弃/删除）",
    "备注（已知坑/文档不一致）", "本版本变化（第一版留空）",
]


def _write_csv(path: Path, rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADERS)
        for row in rows:
            writer.writerow(row)
    return path


def _write_xlsx(path: Path, rows: list[list[str]]) -> Path:
    def col_letter(idx: int) -> str:
        out = ""
        idx += 1
        while idx:
            idx, rem = divmod(idx - 1, 26)
            out = chr(ord("A") + rem) + out
        return out

    sheet_rows = []
    for r_idx, row in enumerate([HEADERS] + rows, start=1):
        cells = []
        for c_idx, value in enumerate(row):
            ref = f"{col_letter(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="填写说明" sheetId="1" r:id="rId1"/>'
        '<sheet name="接口清单" sheetId="2" r:id="rId2"/></sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="worksheet" Target="worksheets/sheet2.xml"/>'
        '</Relationships>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", "<worksheet/>")
        zf.writestr("xl/worksheets/sheet2.xml", sheet_xml)
    return path


WIDGET_LIST_ROW = [
    "widget.list", "查询控件", "控件管理", "张三", "GET", "/device/widgets", "否",
    "page int 选填: 分页，默认1\nname string 选填: 名称过滤",
    "items[] jsonArray: 控件列表\nitems[].id string: 控件ID\nitems[].name string: 名称",
    "GET /device/widgets?page=1",
    '{"code":"0","data":{"items":[{"id":"w1","name":"A"}]},"message":"操作成功"}',
    "", "正常", "", "",
]


def test_default_catalog_is_versioned_module_sample():
    cat = Catalog(version="2.11.2")
    assert cat.usp_version == "2.11.2"
    assert cat.catalog_version == "3.0"
    assert cat.by_id["task.create"]["module"] == "任务调度"
    assert cat.by_id["flow.task.create"]["module"] == "任务调度"
    assert cat.by_id["storage.query"]["module"] == "库位"
    assert cat.by_id["storage.query"]["since_version"] == "2.11.2"
    assert cat.by_id["storage.query"]["status"] == "active"
    modules = {m["name"]: m["interfaces"] for m in cat.modules}
    assert modules["任务调度"] == 19
    assert modules["机器人"] == 13
    assert cat.search("库位 空满 状态", 1, module="库位")[0]["id"] in ("storage.query", "flow.storage.query")
    robot_hits = cat.search("库位 空满 状态", 5, module="机器人")
    assert all(r["module"] == "机器人" for r in robot_hits)
    assert "storage.query" not in {r["id"] for r in robot_hits}

    task_cat = Catalog(version="2.11.2", module="任务调度")
    assert len(task_cat.interfaces) == 19
    assert all(it["module"] == "任务调度" for it in task_cat.interfaces)
    with pytest.raises(FileNotFoundError):
        Catalog(version="9.9.9")
    with pytest.raises(ValueError):
        Catalog(version="2.11.2", module="不存在模块")


def test_csv_and_xlsx_import_baseline_then_incremental_diff(tmp_path):
    versions = tmp_path / "versions"
    csv_base = _write_csv(tmp_path / "widgets.csv", [WIDGET_LIST_ROW])
    r1 = import_interface_files([csv_base], "2.12.0", versions_dir=versions)
    assert r1["ok"], r1["errors"]
    assert r1["baseline"] is True and r1["summary"]["added"] == 1
    snap1 = json.loads(snapshot_path(versions, "2.12.0").read_text(encoding="utf-8"))
    assert snap1["modules"] == [{"name": "控件管理", "interfaces": 1}]
    item = snap1["interfaces"][0]
    assert item["module"] == "控件管理" and item["owner"] == "张三"
    assert item["since_version"] == "2.12.0" and item["status"] == "active"
    assert item["params"][0] == {
        "name": "page", "in": "query", "type": "int", "required": False,
        "description": "分页，默认1",
    }
    assert item["response_fields"][0]["name"] == "items[]"
    assert item["changes_from_previous"] is None
    diff1 = json.loads((versions / "2.12.0" / "diff.json").read_text(encoding="utf-8"))
    assert diff1["baseline"] is True and diff1["changes"][0]["type"] == "added"

    # 同版本再次导入默认拒绝覆盖
    again = import_interface_files([csv_base], "2.12.0", versions_dir=versions)
    assert again["ok"] is False and "已存在" in again["errors"][0]

    # 增量：新增 widget.create + 修改 widget.list（since_version 保留 2.12.0）
    xlsx = _write_xlsx(tmp_path / "widgets-2.13.0.xlsx", [
        [
            "widget.list", "查询控件", "控件管理", "张三", "GET", "/device/widgets", "否",
            "page int 选填: 分页，默认1\nname string 选填: 名称过滤\nid string 选填: 控件ID过滤",
            "items[] jsonArray: 控件列表\nitems[].id string: 控件ID",
            "GET /device/widgets?name=A", '{"code":"0","data":{"items":[]}}',
            "", "正常", "", "修改：新增 id 过滤参数",
        ],
        [
            "widget.create", "创建控件", "控件管理", "张三", "POST", "/device/widgets", "是",
            "name string 必填: 控件名称",
            "id string: 新控件ID",
            '{"name":"A"}', '{"code":"0","data":{"id":"w1"}}',
            "", "正常", "危险操作需确认", "新增：创建控件接口",
        ],
    ])
    r2 = import_interface_files([xlsx], "2.13.0", versions_dir=versions)
    assert r2["ok"], r2["errors"]
    assert r2["base_version"] == "2.12.0"
    assert r2["summary"] == {"added": 1, "modified": 1, "deprecated": 0, "removed": 0, "unchanged": 0}
    snap2 = json.loads(snapshot_path(versions, "2.13.0").read_text(encoding="utf-8"))
    by_id = {it["id"]: it for it in snap2["interfaces"]}
    assert by_id["widget.list"]["since_version"] == "2.12.0"
    assert by_id["widget.list"]["changes_from_previous"]["type"] == "modified"
    assert by_id["widget.create"]["since_version"] == "2.13.0"
    assert by_id["widget.create"]["danger"] is True
    assert by_id["widget.create"]["params"][0]["required"] is True
    diff2 = json.loads((versions / "2.13.0" / "diff.json").read_text(encoding="utf-8"))
    assert diff2["base_version"] == "2.12.0"
    assert {c["id"]: c["type"] for c in diff2["changes"]} == {"widget.list": "modified", "widget.create": "added"}

    # 增量：废弃 widget.list（未提及的 widget.create 沿用），另一个模块新增并移除
    csv3 = _write_csv(tmp_path / "widgets-2.14.0.csv", [
        [
            "widget.list", "", "", "", "", "", "", "", "", "", "", "",
            "废弃", "", "废弃：改用 widget.list_v2",
        ],
        [
            "widget.list_v2", "查询控件V2", "控件管理", "张三", "GET", "/device/widgets/v2", "否",
            "", "", "", "", "", "正常", "", "新增：新查询接口",
        ],
    ])
    r3 = import_interface_files([csv3], "2.14.0", versions_dir=versions)
    assert r3["ok"], r3["errors"]
    cat3 = Catalog(version="2.14.0", root=versions)
    assert cat3.by_id["widget.list"]["status"] == "deprecated"
    assert "widget.list_v2" in cat3.by_id and "widget.create" in cat3.by_id
    assert cat3.usp_version == "2.14.0"

    # 状态=删除的接口不进入检索，进入 removed_by_id
    csv4 = _write_csv(tmp_path / "widgets-2.15.0.csv", [
        ["widget.list_v2", "", "", "", "", "", "", "", "", "", "", "", "删除", "", "删除：下线"],
    ])
    r4 = import_interface_files([csv4], "2.15.0", versions_dir=versions)
    assert r4["ok"], r4["errors"]
    cat4 = Catalog(version="2.15.0", root=versions)
    assert "widget.list_v2" not in cat4.by_id
    assert "widget.list_v2" in cat4.removed_by_id
    assert cat4.get("widget.list_v2") is None
    assert cat4.by_id["widget.list"]["status"] == "deprecated"


def test_import_validation_errors(tmp_path):
    versions = tmp_path / "versions"
    bad = _write_csv(tmp_path / "bad.csv", [
        ["dup", "A", "控件管理", "张三", "GET", "/device/a", "否", "", "", "", "", "", "正常", "", ""],
        ["dup", "B", "控件管理", "张三", "GET", "/device/b", "否", "", "", "", "", "", "正常", "", ""],
    ])
    res = import_interface_files([bad], "2.12.0", versions_dir=versions)
    assert res["ok"] is False and any("重复接口ID" in e for e in res["errors"])
    assert not snapshot_path(versions, "2.12.0").exists()

    # since_version 跨版本不应修改
    base = _write_csv(tmp_path / "base.csv", [WIDGET_LIST_ROW])
    assert import_interface_files([base], "2.12.0", versions_dir=versions)["ok"]
    changed_since = _write_csv(tmp_path / "since.csv", [
        ["widget.list", "查询控件", "控件管理", "张三", "GET", "/device/widgets", "否", "", "", "", "", "9.0.0", "正常", "", "修改：x"],
    ])
    res2 = import_interface_files([changed_since], "2.13.0", versions_dir=versions)
    assert res2["ok"] is False and any("since_version" in e for e in res2["errors"])


def test_generic_mock_uses_response_example_and_auto_scenario(tmp_path):
    versions = tmp_path / "versions"
    csv_base = _write_csv(tmp_path / "widgets.csv", [WIDGET_LIST_ROW])
    assert import_interface_files([csv_base], "2.12.0", versions_dir=versions)["ok"]
    cat = Catalog(version="2.12.0", root=versions)
    assert resolve_scenario(cat, "auto") == "basic"
    assert resolve_scenario(Catalog(), "auto") == "full_empty_trigger"

    import httpx

    with MockUspServer(scenario="full_empty_trigger", catalog=cat) as mock:
        resp = httpx.get(f"{mock.base_url}/device/widgets", params={"page": 1})
        body = resp.json()
        assert resp.status_code == 200
        assert body["code"] == "0"
        assert body["data"]["items"][0]["id"] == "w1"
        bad = httpx.post(f"{mock.base_url}/device/widgets", json={})
        assert bad.status_code == 405
        unknown = httpx.get(f"{mock.base_url}/device/unknown")
        assert unknown.status_code == 404


def test_validator_uses_module_catalog_dynamic_prefix_and_compat(tmp_path, make_plugin):
    versions = tmp_path / "versions"
    csv_base = _write_csv(tmp_path / "widgets.csv", [WIDGET_LIST_ROW])
    assert import_interface_files([csv_base], "2.12.0", versions_dir=versions)["ok"]
    cat = Catalog(version="2.12.0", root=versions)

    code = 'PATH = "/device/widgets"\ndef run_once(config):\n    return {}\n'
    compat = {"usp_version": "2.12.0", "min_usp_version": "2.12.0", "catalog_version": "3.0"}
    root = make_plugin(plugin_id="widget-plugin", plugin_code=code, manifest_override={
        "interfaces": [{"id": "widget.list", "method": "GET", "path": "/device/widgets", "usage": "查询"}],
        "usp_compat": compat,
    })
    report = validate_plugin(root, catalog=cat, run_tests=False)
    assert report["ok"] is True, report["errors"]

    bad_root = make_plugin(plugin_id="widget-bad", plugin_code='PATH = "/device/nope"\ndef run_once(config):\n    return {}\n',
                           manifest_override={"interfaces": [{"id": "widget.list"}], "usp_compat": compat})
    bad = validate_plugin(bad_root, catalog=cat, run_tests=False)
    assert any("不存在的路径" in e for e in bad["errors"])


def test_import_legacy_sample_snapshot_is_regenerable(tmp_path):
    res = import_legacy_catalog(CATALOG_PATH, "2.11.2", versions_dir=tmp_path / "versions")
    assert res["ok"], res["errors"]
    cat = Catalog(version="2.11.2", root=tmp_path / "versions")
    assert len(cat.interfaces) == 47
    assert cat.stats()["verified_against_pdf"] is True

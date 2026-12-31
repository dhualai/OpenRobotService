"""USP 模块接口目录的版本快照存储与 Excel/CSV/JSON 导入。"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import json
import re
import zipfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from xml.etree import ElementTree as ET

CATALOG_SCHEMA_VERSION = "3.0"
FALLBACK_MODULE = "未分类"

_STATUS_MAP = {
    "正常": "active",
    "启用": "active",
    "有效": "active",
    "active": "active",
    "废弃": "deprecated",
    "已废弃": "deprecated",
    "deprecated": "deprecated",
    "删除": "removed",
    "已删除": "removed",
    "下线": "removed",
    "removed": "removed",
}

_CHANGE_WORD_MAP = {
    "新增": "added",
    "添加": "added",
    "added": "added",
    "修改": "modified",
    "变更": "modified",
    "调整": "modified",
    "modified": "modified",
    "更新": "modified",
    "废弃": "deprecated",
    "deprecated": "deprecated",
    "删除": "removed",
    "移除": "removed",
    "removed": "removed",
}

_HEADER_ALIASES = {
    "接口id": "id",
    "接口编号": "id",
    "id": "id",
    "接口名称": "name",
    "名称": "name",
    "name": "name",
    "所属模块": "module",
    "模块": "module",
    "module": "module",
    "接口负责人": "owner",
    "负责人": "owner",
    "owner": "owner",
    "模块/负责人": "module_owner",
    "方法": "method",
    "请求方法": "method",
    "method": "method",
    "路径": "path",
    "path": "path",
    "危险接口": "danger",
    "是否危险接口": "danger",
    "是否危险": "danger",
    "danger": "danger",
    "入参": "params",
    "请求参数": "params",
    "params": "params",
    "出参": "response_fields",
    "响应字段": "response_fields",
    "response_fields": "response_fields",
    "请求示例": "request_example",
    "request_example": "request_example",
    "响应示例": "response_example",
    "response_example": "response_example",
    "首次引入版本": "since_version",
    "since_version": "since_version",
    "状态": "status",
    "status": "status",
    "备注": "notes",
    "notes": "notes",
    "本版本变化": "changes_from_previous",
    "changes_from_previous": "changes_from_previous",
}

_VERSION_RE = re.compile(r"^(\d+(?:\.\d+)*)")
_PARAM_LINE_RE = re.compile(
    r"^(?P<name>[^\s:：]+)\s+(?P<type>[^\s:：]+)"
    r"(?:\s+(?P<req>必填|选填|可选|required|optional))?\s*[:：]\s*(?P<desc>.*)$",
    re.IGNORECASE,
)
_PARAM_SIMPLE_RE = re.compile(r"^(?P<name>[^\s:：]+)\s*[:：]\s*(?P<desc>.*)$")


# ======================================================================
# 版本号
# ======================================================================


def parse_version(version: str) -> Tuple[int, ...]:
    raw = (version or "").strip()
    match = _VERSION_RE.match(raw)
    if not match:
        raise ValueError(f"非法版本号: {raw!r}（期望形如 2.11.2）")
    return tuple(int(part) for part in match.group(1).split("."))


def compare_versions(left: str, right: str) -> int:
    a, b = parse_version(left), parse_version(right)
    width = max(len(a), len(b))
    a_pad = a + (0,) * (width - len(a))
    b_pad = b + (0,) * (width - len(b))
    return (a_pad > b_pad) - (a_pad < b_pad)


def version_key(version: str) -> Tuple[int, ...]:
    return parse_version(version)


def snapshot_path(versions_dir: Path, version: str) -> Path:
    return Path(versions_dir) / version / "catalog.json"


def diff_path(versions_dir: Path, version: str) -> Path:
    return Path(versions_dir) / version / "diff.json"


def list_versions(versions_dir: Path) -> List[str]:
    root = Path(versions_dir)
    if not root.is_dir():
        return []
    versions = [
        p.name for p in root.iterdir()
        if p.is_dir() and (p / "catalog.json").is_file()
    ]
    try:
        return sorted(versions, key=version_key)
    except ValueError:
        return sorted(versions)


def latest_version(versions_dir: Path) -> Optional[str]:
    versions = list_versions(versions_dir)
    if not versions:
        return None
    try:
        return max(versions, key=version_key)
    except ValueError:
        return versions[-1]


def load_snapshot(versions_dir: Path, version: str) -> Dict[str, Any]:
    path = snapshot_path(versions_dir, version)
    if not path.is_file():
        raise FileNotFoundError(f"目录快照不存在: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


# ======================================================================
# 文件读取：xlsx（标准库解析）/ csv / json
# ======================================================================


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _cell_col_index(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - ord("A") + 1)
    return max(0, index - 1)


def _read_xlsx_rows(path: Path) -> List[List[str]]:
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if _local(si.tag) != "si":
                    continue
                parts = [node.text or "" for node in si.iter() if _local(node.tag) == "t"]
                shared_strings.append("".join(parts))

        sheet_path = "xl/worksheets/sheet1.xml"
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rel_target = {}
            for rel in rels_root:
                if _local(rel.tag) == "Relationship":
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "").lstrip("/")
                    if target.startswith("xl/"):
                        rel_target[rid] = target
                    else:
                        rel_target[rid] = f"xl/{target}"
            sheets = [node for node in wb.iter() if _local(node.tag) == "sheet"]
            preferred = None
            for sheet in sheets:
                if sheet.attrib.get("name") == "接口清单":
                    preferred = sheet
                    break
            chosen = preferred if preferred is not None else (sheets[0] if sheets else None)
            if chosen is not None:
                rid = next((v for k, v in chosen.attrib.items() if k.endswith("}id") or k == "r:id"), "")
                target = rel_target.get(rid)
                if target and target in names:
                    sheet_path = target

        if sheet_path not in names:
            candidates = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
            if not candidates:
                raise ValueError(f"xlsx 中没有工作表: {path}")
            sheet_path = candidates[0]

        root = ET.fromstring(zf.read(sheet_path))
        rows: List[List[str]] = []
        for row in (n for n in root.iter() if _local(n.tag) == "row"):
            values: Dict[int, str] = {}
            next_col = 0
            for cell in (n for n in row if _local(n.tag) == "c"):
                ref = cell.attrib.get("r", "")
                col = _cell_col_index(ref) if ref else next_col
                next_col = col + 1
                ctype = cell.attrib.get("t", "")
                text = ""
                if ctype == "s":
                    v = next((n for n in cell if _local(n.tag) == "v"), None)
                    if v is not None and (v.text or "").strip().isdigit():
                        idx = int(v.text.strip())
                        text = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                elif ctype == "inlineStr":
                    text = "".join(n.text or "" for n in cell.iter() if _local(n.tag) == "t")
                else:
                    v = next((n for n in cell if _local(n.tag) == "v"), None)
                    text = (v.text or "") if v is not None else ""
                values[col] = text
            if values:
                width = max(values) + 1
                rows.append([values.get(i, "") for i in range(width)])
            else:
                rows.append([])
        return rows


def _read_csv_rows(path: Path) -> List[List[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return [list(row) for row in csv.reader(f)]


def _canonical_header(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "")).lower()
    text = re.sub(r"[（(].*?[)）]", "", text)
    text = text.replace("：", ":").strip(":")
    return _HEADER_ALIASES.get(text, "")


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip()


def _rows_from_tabular(rows: List[List[str]], source: str) -> List[Dict[str, Any]]:
    header_idx = None
    columns: Dict[int, str] = {}
    for idx, row in enumerate(rows):
        mapped = {i: _canonical_header(cell) for i, cell in enumerate(row) if _canonical_header(cell)}
        if "id" in mapped.values():
            header_idx = idx
            columns = mapped
            break
    if header_idx is None:
        raise ValueError(f"{source}: 找不到表头（需要包含「接口ID」等列；请使用接口清单模板）")
    out: List[Dict[str, Any]] = []
    for offset, row in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        if not any(_cell_text(cell) for cell in row):
            continue
        record: Dict[str, Any] = {"_source": source, "_row": offset}
        for col, key in columns.items():
            record[key] = row[col] if col < len(row) else ""
        out.append(record)
    return out


def _rows_from_json(path: Path, source: str) -> List[Dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("interfaces"), list):
        items = data["interfaces"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError(f"{source}: JSON 需为接口数组或 {{\"interfaces\": [...]}}")
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{source} 第 {idx} 项不是对象")
        record = {"_source": source, "_row": idx}
        for key, value in item.items():
            canonical = _canonical_header(key) or key
            record[canonical] = value
        out.append(record)
    return out


def read_submission_files(paths: Iterable[str | Path]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    records: List[Dict[str, Any]] = []
    digests: Dict[str, str] = {}
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            raise FileNotFoundError(f"接口清单文件不存在: {path}")
        source = path.name
        digests[source] = hashlib.sha256(path.read_bytes()).hexdigest()
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            rows = _read_xlsx_rows(path)
            records.extend(_rows_from_tabular(rows, source))
        elif suffix in (".csv", ".txt"):
            rows = _read_csv_rows(path)
            records.extend(_rows_from_tabular(rows, source))
        elif suffix == ".json":
            records.extend(_rows_from_json(path, source))
        else:
            raise ValueError(f"不支持的文件类型: {path.name}（支持 .xlsx / .csv / .json）")
    return records, digests


# ======================================================================
# 字段解析
# ======================================================================


def _parse_params(value: Any, *, method: str, path: str) -> List[Dict[str, Any]]:
    if isinstance(value, list):
        out = []
        for item in value:
            if not isinstance(item, dict):
                continue
            name = _cell_text(item.get("name"))
            if not name:
                continue
            out.append({
                "name": name,
                "in": item.get("in") or ("query" if method == "GET" else "body"),
                "type": item.get("type") or "",
                "required": bool(item.get("required", False)),
                "description": item.get("description") or "",
                **({"enum": item["enum"]} if item.get("enum") else {}),
                **({"default": item["default"]} if item.get("default") not in (None, "") else {}),
            })
        return out
    text = _cell_text(value)
    if not text:
        return []
    out: List[Dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^[-*•]\s+", "", line)
        line = re.sub(r"^\d+[.)、]\s+", "", line)
        match = _PARAM_LINE_RE.match(line)
        if match:
            name = match.group("name").strip()
            typ = match.group("type").strip()
            req_raw = (match.group("req") or "").lower()
            required = req_raw in ("必填", "required")
            desc = match.group("desc").strip()
        else:
            simple = _PARAM_SIMPLE_RE.match(line)
            if simple:
                name, typ, required, desc = simple.group("name").strip(), "", False, simple.group("desc").strip()
            else:
                name, typ, required, desc = line, "", False, ""
        if f"{{{name}}}" in (path or ""):
            location = "path"
        elif method == "GET":
            location = "query"
        else:
            location = "body"
        out.append({
            "name": name,
            "in": location,
            "type": typ,
            "required": required,
            "description": desc,
        })
    return out


def _parse_response_fields(value: Any) -> List[Dict[str, Any]]:
    if isinstance(value, list):
        out = []
        for item in value:
            if isinstance(item, dict) and _cell_text(item.get("name")):
                entry = {
                    "name": _cell_text(item.get("name")),
                    "type": _cell_text(item.get("type")),
                    "description": _cell_text(item.get("description")),
                }
                if item.get("enum"):
                    entry["enum"] = item["enum"]
                out.append(entry)
        return out
    text = _cell_text(value)
    if not text:
        return []
    out: List[Dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^[-*•]\s+", "", line)
        match = _PARAM_LINE_RE.match(line)
        if match:
            name = match.group("name").strip()
            typ = match.group("type").strip()
            desc = match.group("desc").strip()
        else:
            simple = _PARAM_SIMPLE_RE.match(line)
            if simple:
                name, typ, desc = simple.group("name").strip(), "", simple.group("desc").strip()
            else:
                name, typ, desc = line, "", ""
        out.append({"name": name, "type": typ, "description": desc})
    return out


def _parse_notes(value: Any) -> List[str]:
    if isinstance(value, list):
        return [_cell_text(v) for v in value if _cell_text(v)]
    text = _cell_text(value)
    if not text:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def _parse_danger(value: Any, default: bool = False) -> bool:
    text = _cell_text(value).lower()
    if not text:
        return default
    if text in ("是", "y", "yes", "true", "1", "危险"):
        return True
    if text in ("否", "n", "no", "false", "0", "普通", "安全"):
        return False
    return "是" in text or "true" in text or "危险" in text


def _parse_status(value: Any) -> Optional[str]:
    text = _cell_text(value)
    if not text:
        return None
    mapped = _STATUS_MAP.get(text.lower()) or _STATUS_MAP.get(text)
    if not mapped:
        raise ValueError(f"未知状态: {text!r}（可选：正常 / 废弃 / 删除）")
    return mapped


def _parse_change(value: Any) -> Tuple[Optional[str], str]:
    if isinstance(value, dict):
        ctype = _cell_text(value.get("type")).lower()
        ctype = _CHANGE_WORD_MAP.get(ctype, ctype) or None
        return ctype, _cell_text(value.get("description"))
    text = _cell_text(value)
    if not text:
        return None, ""
    match = re.match(
        r"^(新增|添加|修改|变更|调整|更新|废弃|删除|移除|added|modified|deprecated|removed)"
        r"\s*[:：\-—]?\s*(.*)$",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None, text
    ctype = _CHANGE_WORD_MAP.get(match.group(1).lower()) or _CHANGE_WORD_MAP.get(match.group(1))
    return ctype, match.group(2).strip()


def _split_module_owner(record: Dict[str, Any]) -> Tuple[str, str]:
    module = _cell_text(record.get("module"))
    owner = _cell_text(record.get("owner"))
    combined = _cell_text(record.get("module_owner"))
    if combined and (not module or not owner):
        parts = re.split(r"[/／]", combined, maxsplit=1)
        if not module:
            module = parts[0].strip()
        if not owner and len(parts) > 1:
            owner = parts[1].strip()
    return module, owner


def _example_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    return str(value).strip()


def _validate_core(row: Dict[str, Any], *, prev: Optional[Dict[str, Any]], target_version: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    where = f"{row.get('_source')} 第{row.get('_row')}行"
    errs: List[str] = []
    iid = _cell_text(row.get("id"))
    if not iid:
        return None, [f"{where}: 缺少接口ID"]
    name = _cell_text(row.get("name")) or (prev or {}).get("name", "")
    module, owner = _split_module_owner(row)
    if not module:
        module = (prev or {}).get("module") or FALLBACK_MODULE
    method = _cell_text(row.get("method")).upper() or (prev or {}).get("method", "")
    path = _cell_text(row.get("path")) or (prev or {}).get("path", "")
    if not name:
        errs.append(f"{where} ({iid}): 缺少接口名称")
    if not method:
        errs.append(f"{where} ({iid}): 缺少方法")
    elif not re.fullmatch(r"[A-Z]+", method):
        errs.append(f"{where} ({iid}): 方法非法: {method!r}")
    if not path:
        errs.append(f"{where} ({iid}): 缺少路径")
    if errs:
        return None, errs

    since_raw = _cell_text(row.get("since_version"))
    prev_since = (prev or {}).get("since_version")
    if prev is not None and prev_since:
        since_version = prev_since
        if since_raw and since_raw != prev_since:
            errs.append(f"{where} ({iid}): since_version 跨版本不应修改（原 {prev_since}，收到 {since_raw}）")
    else:
        since_version = since_raw or target_version
    try:
        parse_version(since_version)
        if compare_versions(since_version, target_version) > 0:
            errs.append(f"{where} ({iid}): since_version {since_version} 不能晚于目标版本 {target_version}")
    except ValueError as exc:
        errs.append(f"{where} ({iid}): {exc}")

    try:
        status_override = _parse_status(row.get("status"))
    except ValueError as exc:
        errs.append(f"{where} ({iid}): {exc}")
        status_override = None

    if isinstance(row.get("danger"), bool):
        danger = row["danger"]
    else:
        danger = _parse_danger(row.get("danger"), default=bool((prev or {}).get("danger", False)))
    notes_raw = _cell_text(row.get("notes"))
    notes = _parse_notes(row.get("notes")) if notes_raw or prev is None else list((prev or {}).get("notes") or [])
    params_raw = row.get("params")
    if isinstance(params_raw, list) or _cell_text(params_raw):
        params = _parse_params(params_raw, method=method, path=path)
    else:
        params = list((prev or {}).get("params") or [])
    response_fields_raw = row.get("response_fields")
    if isinstance(response_fields_raw, list) or _cell_text(response_fields_raw):
        response_fields = _parse_response_fields(response_fields_raw)
    else:
        response_fields = list((prev or {}).get("response_fields") or [])
    request_example = _example_text(row.get("request_example")) or (prev or {}).get("request_example", "")
    response_example = _example_text(row.get("response_example")) or (prev or {}).get("response_example", "")

    entry: Dict[str, Any] = {
        "id": iid,
        "name": name,
        "module": module,
        "owner": owner or (prev or {}).get("owner", ""),
        "method": method,
        "path": path,
        "summary": _cell_text(row.get("summary")) or (prev or {}).get("summary") or name,
        "description": _cell_text(row.get("description")) or (prev or {}).get("description") or name,
        "params": params,
        "request_example": request_example,
        "response_fields": response_fields,
        "response_example": response_example,
        "notes": notes,
        "danger": danger,
        "danger_note": (prev or {}).get("danger_note") or "",
        "since_version": since_version,
        "status": status_override or ((prev or {}).get("status") or "active"),
        "replaced_by": _cell_text(row.get("replaced_by")) or (prev or {}).get("replaced_by", ""),
        "changes_from_previous": (prev or {}).get("changes_from_previous"),
    }
    if not entry["danger_note"] and danger:
        entry["danger_note"] = "；".join(notes) if notes else "危险接口，使用前需在 manifest 设置 acknowledged_danger=true 并说明风险"
    elif not danger:
        entry["danger_note"] = ""
    # 保留旧目录已有但模板未覆盖的可选字段
    if prev:
        for key in ("source_doc", "group", "direction", "content_type", "error_codes", "tags", "service"):
            if key in prev and key not in entry:
                entry[key] = prev[key]
    if row.get("direction"):
        entry["direction"] = _cell_text(row.get("direction"))
    if row.get("service"):
        entry["service"] = _cell_text(row.get("service"))
    return entry, errs


def _core_view(entry: Dict[str, Any]) -> Dict[str, Any]:
    skip = {"changes_from_previous"}
    return {k: v for k, v in entry.items() if k not in skip}


def _changed_fields(prev: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    keys = (set(prev) | set(new)) - {"changes_from_previous"}
    return sorted(k for k in keys if prev.get(k) != new.get(k))


def _default_change_desc(ctype: str) -> str:
    return {
        "added": "新增接口",
        "modified": "修改接口定义",
        "deprecated": "接口废弃",
        "removed": "接口移除",
    }.get(ctype, ctype)


def _merge_entries(
    records: List[Dict[str, Any]],
    *,
    target_version: str,
    prev_snapshot: Optional[Dict[str, Any]],
    baseline: bool,
) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    errors: List[str] = []
    warnings: List[str] = []
    prev_interfaces = (prev_snapshot or {}).get("interfaces") or []
    prev_by_id = {it["id"]: it for it in prev_interfaces}
    seen: Dict[str, str] = {}
    imported: Dict[str, Dict[str, Any]] = {}
    new_order: List[str] = []

    for row in records:
        where = f"{row.get('_source')} 第{row.get('_row')}行"
        iid = _cell_text(row.get("id"))
        if not iid:
            errors.append(f"{where}: 缺少接口ID")
            continue
        if iid in seen:
            errors.append(f"重复接口ID {iid}: {seen[iid]} 与 {where}")
            continue
        seen[iid] = where
        prev = None if baseline else prev_by_id.get(iid)
        if baseline and iid in prev_by_id:
            pass
        entry, errs = _validate_core(row, prev=prev, target_version=target_version)
        errors.extend(errs)
        if entry is None:
            continue
        change_type_cell, change_desc = _parse_change(row.get("changes_from_previous"))
        if baseline:
            entry["changes_from_previous"] = None
            if change_type_cell:
                warnings.append(f"{where} ({iid}): 基线版本忽略「本版本变化」")
        elif prev is None:
            if entry["status"] in ("deprecated", "removed"):
                warnings.append(f"{where} ({iid}): 新增接口状态为 {entry['status']}，按新增记录")
                entry["status"] = "active" if entry["status"] == "deprecated" else entry["status"]
            if change_type_cell and change_type_cell != "added":
                warnings.append(f"{where} ({iid}): 新接口变化类型按 added 处理（收到 {change_type_cell}）")
            entry["changes_from_previous"] = {
                "type": "added",
                "description": change_desc or _default_change_desc("added"),
            }
        else:
            ctype = change_type_cell
            if entry["status"] == "removed":
                ctype = "removed"
            elif entry["status"] == "deprecated" and prev.get("status") != "deprecated":
                ctype = "deprecated"
            diff_fields = _changed_fields(prev, entry)
            if ctype is None:
                if not diff_fields:
                    warnings.append(f"{where} ({iid}): 与上一版本无变化，保留原定义")
                    entry["changes_from_previous"] = None
                    # 无变化时保持原对象，避免意外写入空默认值
                    entry = dict(prev)
                    entry["changes_from_previous"] = None
                else:
                    ctype = "modified"
            if ctype is not None:
                if ctype == "removed":
                    entry["status"] = "removed"
                elif ctype == "deprecated":
                    entry["status"] = "deprecated"
                elif entry["status"] == "removed" and ctype != "removed":
                    pass
                entry["changes_from_previous"] = {
                    "type": ctype,
                    "description": change_desc or _default_change_desc(ctype),
                }
        imported[iid] = entry
        new_order.append(iid)

    if baseline:
        final = [imported[i] for i in new_order]
        return final, errors, warnings

    # 增量：沿用上一版本未提及的接口
    final: List[Dict[str, Any]] = []
    carried: List[str] = []
    for prev in prev_interfaces:
        if prev["id"] in imported:
            continue
        copy = json.loads(json.dumps(prev, ensure_ascii=False))
        copy["changes_from_previous"] = None
        final.append(copy)
        carried.append(prev["id"])
    for iid in new_order:
        final.append(imported[iid])
    return final, errors, warnings


def _build_modules(interfaces: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    counts: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for it in interfaces:
        if it.get("status") == "removed":
            continue
        module = it.get("module") or FALLBACK_MODULE
        if module not in counts:
            counts[module] = {"name": module, "interfaces": 0}
            order.append(module)
        counts[module]["interfaces"] += 1
    return [counts[m] for m in order]


def compute_diff(prev_snapshot: Optional[Dict[str, Any]], new_snapshot: Dict[str, Any], base_version: Optional[str]) -> Dict[str, Any]:
    prev_ifaces = (prev_snapshot or {}).get("interfaces") or []
    new_ifaces = new_snapshot.get("interfaces") or []
    prev_map = {it["id"]: it for it in prev_ifaces}
    new_map = {it["id"]: it for it in new_ifaces}
    changes: List[Dict[str, Any]] = []

    if prev_snapshot is None:
        for it in new_ifaces:
            if it.get("status") == "removed":
                continue
            changes.append({
                "id": it["id"], "name": it.get("name", ""), "module": it.get("module", ""),
                "type": "added", "description": "基线版本", "fields_changed": [],
            })
        summary = {"added": len(changes), "modified": 0, "deprecated": 0, "removed": 0, "unchanged": 0}
        return {
            "usp_version": new_snapshot.get("usp_version"),
            "base_version": None,
            "baseline": True,
            "summary": summary,
            "changes": changes,
        }

    order: List[str] = [it["id"] for it in prev_ifaces]
    for it in new_ifaces:
        if it["id"] not in prev_map:
            order.append(it["id"])
    unchanged = 0
    for iid in order:
        p = prev_map.get(iid)
        n = new_map.get(iid)
        if p is None and n is not None:
            if n.get("status") == "removed":
                continue
            changes.append({
                "id": iid, "name": n.get("name", ""), "module": n.get("module", ""),
                "type": "added", "description": "新增接口", "fields_changed": [],
            })
            continue
        if p is None or n is None:
            continue
        if p.get("status") == "removed" and n.get("status") == "removed":
            unchanged += 1
            continue
        if n.get("status") == "removed" and p.get("status") != "removed":
            changes.append({
                "id": iid, "name": n.get("name", ""), "module": n.get("module", ""),
                "type": "removed", "description": "接口移除", "fields_changed": ["status"],
            })
            continue
        fields = _changed_fields(p, n)
        if n.get("status") == "deprecated" and p.get("status") != "deprecated":
            changes.append({
                "id": iid, "name": n.get("name", ""), "module": n.get("module", ""),
                "type": "deprecated", "description": "接口废弃",
                "fields_changed": sorted(set(fields) | {"status"}),
            })
            continue
        if fields:
            changes.append({
                "id": iid, "name": n.get("name", ""), "module": n.get("module", ""),
                "type": "modified", "description": "修改接口定义",
                "fields_changed": fields,
            })
        else:
            unchanged += 1

    summary = {"added": 0, "modified": 0, "deprecated": 0, "removed": 0, "unchanged": unchanged}
    for change in changes:
        summary[change["type"]] += 1
    return {
        "usp_version": new_snapshot.get("usp_version"),
        "base_version": base_version,
        "baseline": False,
        "summary": summary,
        "changes": changes,
    }


def _now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _find_base_version(versions_dir: Path, target_version: str) -> Optional[str]:
    candidates = []
    for version in list_versions(versions_dir):
        if version == target_version:
            continue
        try:
            if compare_versions(version, target_version) < 0:
                candidates.append(version)
        except ValueError:
            continue
    if not candidates:
        return None
    return max(candidates, key=version_key)


def import_interface_files(
    files: Iterable[str | Path],
    usp_version: str,
    *,
    versions_dir: Path,
    baseline: bool = False,
    base_version: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "ok": False, "usp_version": usp_version, "base_version": None,
        "baseline": False, "errors": [], "warnings": [],
        "summary": {}, "snapshot_path": None, "diff_path": None,
    }
    try:
        parse_version(usp_version)
    except ValueError as exc:
        result["errors"].append(str(exc))
        return result
    versions_dir = Path(versions_dir)
    target_path = snapshot_path(versions_dir, usp_version)
    if target_path.exists() and not force:
        result["errors"].append(
            f"版本快照已存在且不可覆盖: {target_path}（确实要重导请加 --force；已发布版本不要回改）"
        )
        return result

    prev_version = base_version or None
    prev_snapshot: Optional[Dict[str, Any]] = None
    if baseline:
        if prev_version:
            result["errors"].append("--baseline 不能与 --base-version 同时使用")
            return result
    else:
        if not prev_version:
            prev_version = _find_base_version(versions_dir, usp_version)
        if prev_version:
            try:
                prev_snapshot = load_snapshot(versions_dir, prev_version)
            except Exception as exc:  # noqa: BLE001
                result["errors"].append(f"读取基准版本失败: {exc}")
                return result
        else:
            baseline = True
            result["warnings"].append("未找到更早的版本快照，按第一版基线导入")
    result["baseline"] = baseline
    result["base_version"] = None if baseline else prev_version

    try:
        records, digests = read_submission_files(files)
    except Exception as exc:  # noqa: BLE001
        result["errors"].append(str(exc))
        return result

    interfaces, merge_errors, merge_warnings = _merge_entries(
        records, target_version=usp_version, prev_snapshot=prev_snapshot, baseline=baseline,
    )
    result["errors"].extend(merge_errors)
    result["warnings"].extend(merge_warnings)
    if result["errors"]:
        return result
    if not interfaces:
        result["errors"].append("没有解析到任何接口（请检查文件与模板列名）")
        return result

    conventions: Dict[str, Any] = {}
    if prev_snapshot and isinstance(prev_snapshot.get("conventions"), dict):
        conventions = prev_snapshot["conventions"]
    snapshot: Dict[str, Any] = {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_version": CATALOG_SCHEMA_VERSION,
        "usp_version": usp_version,
        "generated_at": _now_iso(),
        "baseline": baseline,
        "doc_title": f"USP {usp_version} 接口目录",
        "doc_version": usp_version,
        "modules": _build_modules(interfaces),
        "conventions": conventions,
        "source_files": [{"name": name, "sha256": digest} for name, digest in digests.items()],
        "interfaces": interfaces,
    }
    diff = compute_diff(prev_snapshot, snapshot, None if baseline else prev_version)
    result["summary"] = diff["summary"]
    result["modules"] = snapshot["modules"]
    result["interfaces"] = len(interfaces)
    result["snapshot_path"] = str(target_path)
    result["diff_path"] = str(diff_path(versions_dir, usp_version))
    result["diff"] = diff
    result["ok"] = True
    if dry_run:
        return result

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    diff_path(versions_dir, usp_version).write_text(
        json.dumps(diff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


# ======================================================================
# 现有两族上游接口目录 → 示例模块版本快照
# ======================================================================

_LEGACY_MODULE_MAP = {
    "任务": "任务调度",
    "编排任务": "任务调度",
    "编排放行": "任务调度",
    "机器人": "机器人",
    "编排机器人": "机器人",
    "库位": "库位",
    "编排库位": "库位",
    "地图/交通": "地图/交通",
    "编排地图/交通": "地图/交通",
    "实时数据": "实时数据",
    "编排实时数据": "实时数据",
    "回调": "回调",
    "编排回调": "回调",
}


def import_legacy_catalog(
    legacy_path: Path,
    usp_version: str,
    *,
    versions_dir: Path,
    force: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "ok": False, "usp_version": usp_version, "base_version": None,
        "baseline": True, "errors": [], "warnings": [],
        "summary": {}, "snapshot_path": None, "diff_path": None,
    }
    try:
        parse_version(usp_version)
    except ValueError as exc:
        result["errors"].append(str(exc))
        return result
    legacy_path = Path(legacy_path)
    if not legacy_path.is_file():
        result["errors"].append(f"legacy 目录不存在: {legacy_path}")
        return result
    versions_dir = Path(versions_dir)
    target_path = snapshot_path(versions_dir, usp_version)
    if target_path.exists() and not force:
        result["errors"].append(f"版本快照已存在且不可覆盖: {target_path}（加 --force 可覆盖）")
        return result

    legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
    interfaces = []
    for raw in legacy.get("interfaces") or []:
        it = json.loads(json.dumps(raw, ensure_ascii=False))
        group = it.get("group") or ""
        module = it.get("module") or _LEGACY_MODULE_MAP.get(group) or group or FALLBACK_MODULE
        it["module"] = module
        it["since_version"] = it.get("since_version") or usp_version
        it["status"] = it.get("status") or "active"
        it["changes_from_previous"] = None
        it.pop("owner", None)
        interfaces.append(it)
    snapshot = dict(legacy)
    snapshot.update({
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_version": CATALOG_SCHEMA_VERSION,
        "usp_version": usp_version,
        "generated_at": _now_iso(),
        "baseline": True,
        "note": "示例模块目录：由现有上游开放接口（产品接口 V2.5 + 编排版）转换而来，待各模块正式接口清单导入后替换。",
        "modules": _build_modules(interfaces),
        "interfaces": interfaces,
    })
    diff = compute_diff(None, snapshot, None)
    result.update({
        "ok": True,
        "summary": diff["summary"],
        "modules": snapshot["modules"],
        "interfaces": len(interfaces),
        "snapshot_path": str(target_path),
        "diff_path": str(diff_path(versions_dir, usp_version)),
        "diff": diff,
    })
    if dry_run:
        return result
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    diff_path(versions_dir, usp_version).write_text(
        json.dumps(diff, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result

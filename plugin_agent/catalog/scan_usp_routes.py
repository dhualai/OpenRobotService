"""从 USP 现有 Python 代码静态扫描 HTTP 接口清单（FastAPI 装饰器 + Flask 蓝图）。

用法：
  python plugin_agent/catalog/scan_usp_routes.py \
    --usp-root "D:/Code/USP" --out plugin_agent/catalog/submissions/USP-2.11.4-接口清单.csv

只做静态 AST 解析，不导入/启动任何服务；能从代码拿到的信息：模块、方法、路径、函数说明、来源文件；
已有示例目录（2.11.2）里同路径接口的参数/出参/示例会被自动带入，另外内置了外设平台门控 6 个接口的详细字段。
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_CATALOG_SAMPLE = Path(__file__).resolve().parent / "versions" / "2.11.2" / "catalog.json"

MODULES = [
    # (仓库目录, 模块中文名, 服务 id 前缀, 扫描子目录(相对仓库), 模块 import 根)
    ("Base", "调度基础", "base", "src", "src"),
    ("DevicePlatform", "外设平台", "devicePlatform", ".", "."),
    ("StoragePlatform", "仓储平台", "storagePlatform", ".", "."),
    ("TaskFlowPlatform", "任务编排平台", "taskFlow", ".", "."),
    ("USP-MonitorPlatform", "监控平台", "monitorPlatform", ".", "."),
    ("MapPlatform", "地图平台", "mapPlatform", "src", "src"),
    ("RobotAdapter", "机器人适配", "robotAdapter", "src", "src"),
    ("SimulatorPlatform", "仿真平台", "simulatorPlatform", ".", "."),
    ("LicensePlatform", "许可证管理", "licensePlatform", ".", "."),
]

EXCLUDE_PARTS = {".git", "__pycache__", "tests", "test", "demo", "mock_server", "docs", "node_modules", "dist", "build"}
EXCLUDE_FILES = {"qq.py", "q.py", "qqq.py", "vconn_mock_server.py", "restore_agent.py"}
FASTAPI_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "websocket", "api_route", "trace"}
FLASK_METHODS = {"route", "get", "post", "put", "delete", "patch"}

STRIP_FIRST_SEGMENT = {
    "base": {"api"},
    "devicePlatform": {"peripheralPlatform"},
    "storagePlatform": {"storagePlatform"},
    "taskFlow": {"TaskFlow"},
    "monitorPlatform": {"monitorPlatform"},
    "mapPlatform": {"mapPlatform"},
    "robotAdapter": {"robotAdapter"},
    "simulatorPlatform": {"simulatorPlatform"},
    "licensePlatform": set(),
}

# 外设平台-门控接口的详细字段（来自 DevicePlatform 代码与 docs/外设信息详情.md）
DOOR_ENRICH: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("GET", "/peripheralPlatform/door/queryDoors"): {
        "params": [
            {"name": "page", "in": "query", "type": "int", "required": False, "description": "页码，默认 1"},
            {"name": "size", "in": "query", "type": "int", "required": False, "description": "每页条数，默认 10"},
            {"name": "fuzzy_value", "in": "query", "type": "string", "required": False, "description": "模糊检索值（匹配记录内容）"},
        ],
        "response_fields": [
            {"name": "id", "type": "string", "description": "门设备编号，如 door-0001"},
            {"name": "name", "type": "string", "description": "门名称"},
            {"name": "ip", "type": "string", "description": "控制器 IP"},
            {"name": "port", "type": "int", "description": "控制器端口"},
            {"name": "doorStatus", "type": "string", "description": "门状态，如 OPEN / CLOSE / UNKNOWN"},
            {"name": "connectionState", "type": "string", "description": "连接状态：ONLINE / OFFLINE"},
            {"name": "enable", "type": "bool", "description": "是否启用"},
            {"name": "accessibleWhenDisable", "type": "bool", "description": "禁用时是否允许通行"},
            {"name": "mapIds", "type": "jsonArray", "description": "关联地图 ID 列表"},
            {"name": "mapNames", "type": "jsonArray", "description": "关联地图名称列表"},
            {"name": "deviceSnapshot", "type": "json", "description": "设备实时快照：kind/items/raw/state，排查用（零 IO）"},
            {"name": "taskInfo", "type": "json", "description": "当前进行中任务：hasTask/taskId/status/actions/progress；无任务时 hasTask=false"},
            {"name": "pagination", "type": "json", "description": "分页：page/size/total/pages"},
        ],
        "request_example": "GET /peripheralPlatform/door/queryDoors?page=1&size=10",
        "response_example": {
            "code": 0,
            "data": [
                {
                    "index": 1,
                    "id": "door-0001",
                    "name": "1号自动门",
                    "ip": "192.168.173.210",
                    "port": 9228,
                    "distance": 1.5,
                    "enable": True,
                    "accessibleWhenDisable": False,
                    "doorStatus": "CLOSE",
                    "connectionState": "ONLINE",
                    "mapIds": ["map-01"],
                    "mapNames": ["一层地图"],
                    "deviceSnapshot": {
                        "kind": "MODBUS",
                        "items": [{"label": "状态寄存器 26", "value": 8, "meaning": "CLOSE"}],
                        "state": {"doorStatus": "CLOSE", "connectionState": "ONLINE"},
                    },
                    "taskInfo": {"hasTask": False},
                }
            ],
            "pagination": {"page": 1, "size": 10, "total": 1, "pages": 1},
            "msg": "success",
        },
        "notes": [
            "代码同时声明了 GET 和 POST 两种方法，GET/POST 均可查询；分页参数 page/size，另支持 fuzzy_value 模糊检索与 sort。",
            "deviceSnapshot 只读协议池内存最近一次轮询快照，不现场读设备；设备未加载时 deviceSnapshot={}。",
        ],
    },
    ("POST", "/peripheralPlatform/door/queryDoors"): {
        "same_as": ("GET", "/peripheralPlatform/door/queryDoors"),
        "notes": ["POST 与 GET 等价，参数可放 JSON body。"],
    },
    ("POST", "/peripheralPlatform/door/addDoor"): {
        "params": [
            {"name": "id", "in": "body", "type": "string", "required": False, "description": "设备编号，不传则自动生成 door-xxxx"},
            {"name": "name", "in": "body", "type": "string", "required": False, "description": "设备名称，不传则自动生成"},
            {"name": "distance", "in": "body", "type": "number", "required": False, "description": "开门距离，默认 1.5"},
            {"name": "ip", "in": "body", "type": "string", "required": False, "description": "主机 IP，默认 192.168.0.1"},
            {"name": "port", "in": "body", "type": "int", "required": False, "description": "端口，默认 80"},
            {"name": "length", "in": "body", "type": "number", "required": False, "description": "门长度，默认 1.5"},
            {"name": "width", "in": "body", "type": "number", "required": False, "description": "门宽度，默认 1.5"},
            {"name": "height", "in": "body", "type": "number", "required": False, "description": "门高度，默认 2.5"},
            {"name": "theta", "in": "body", "type": "number", "required": False, "description": "门角度，默认 0"},
            {"name": "enable", "in": "body", "type": "bool", "required": False, "description": "是否启用，默认 false"},
            {"name": "accessibleWhenDisable", "in": "body", "type": "bool", "required": False, "description": "禁用时是否可通行，默认 false"},
            {"name": "manufacturer", "in": "body", "type": "string", "required": False, "description": "厂家，如 huichuan"},
            {"name": "template", "in": "body", "type": "string", "required": False, "description": "适配器模板 id，默认 1"},
        ],
        "response_fields": [
            {"name": "code", "type": "int", "description": "0 成功；非 0 失败（错误码如 20200 id 重复 / 20201 name 重复 / 20204 ip 端口无效）"},
            {"name": "data", "type": "null", "description": "成功时为 null"},
            {"name": "msg", "type": "string", "description": "提示信息"},
            {"name": "error", "type": "null", "description": "错误详情"},
        ],
        "request_example": {
            "name": "自动门-0002",
            "ip": "192.168.173.211",
            "port": 9228,
            "distance": 1.5,
            "length": 1.5,
            "width": 1.5,
            "height": 2.5,
            "theta": 0,
            "enable": False,
            "accessibleWhenDisable": False,
            "manufacturer": "huichuan",
            "template": "1",
        },
        "response_example": {"code": 0, "data": None, "msg": "Success", "error": None},
        "notes": ["enable=true 时会先检查 ip:port 是否在线（check_port），否则返回 20204。", "id/name 已存在分别返回 20200/20201。"],
    },
    ("DELETE", "/peripheralPlatform/door/deleteDoors"): {
        "params": [
            {"name": "deviceIndexList", "in": "body", "type": "jsonArray", "required": True, "description": "要删除的门 index 列表（整数），如 [1,2,3]"},
        ],
        "response_fields": [
            {"name": "code", "type": "int", "description": "0 成功；非 0 失败（如 20050 外设已绑定地图点位不可删除）"},
            {"name": "data", "type": "null", "description": "成功时为 null"},
            {"name": "msg", "type": "string", "description": "提示信息"},
            {"name": "error", "type": "null", "description": "错误详情"},
        ],
        "request_example": {"deviceIndexList": [1, 2]},
        "response_example": {"code": 0, "data": None, "msg": "Success", "error": None},
        "notes": ["删除无匹配记录会抛异常（返回错误）；绑定地图功能点的设备返回 20050。"],
    },
    ("POST", "/peripheralPlatform/door/enableDoors"): {
        "params": [
            {"name": "deviceIndexList", "in": "body", "type": "jsonArray", "required": True, "description": "要启用的门 index 列表（整数）"},
        ],
        "response_fields": [
            {"name": "code", "type": "int", "description": "0 成功"},
            {"name": "data", "type": "null", "description": "成功时为 null"},
            {"name": "msg", "type": "string", "description": "提示信息"},
        ],
        "request_example": {"deviceIndexList": [1, 2, 3]},
        "response_example": {"code": 0, "data": None, "msg": "Success", "error": None},
        "notes": ["代码中此接口是 POST；DevicePlatform/api.md 写的 PUT，以代码为准。", "会修改门启用状态，属写操作。"],
    },
    ("POST", "/peripheralPlatform/door/disableDoors"): {
        "params": [
            {"name": "deviceIndexList", "in": "body", "type": "jsonArray", "required": True, "description": "要禁用的门 index 列表（整数）"},
        ],
        "response_fields": [
            {"name": "code", "type": "int", "description": "0 成功"},
            {"name": "data", "type": "null", "description": "成功时为 null"},
            {"name": "msg", "type": "string", "description": "提示信息"},
        ],
        "request_example": {"deviceIndexList": [1, 2, 3]},
        "response_example": {"code": 0, "data": None, "msg": "Success", "error": None},
        "notes": ["代码中此接口是 POST；DevicePlatform/api.md 写的 PUT，以代码为准。", "会修改门启用状态，属写操作。"],
    },
    ("PUT", "/peripheralPlatform/door/modifyDoor"): {
        "params": [
            {"name": "index", "in": "body", "type": "int", "required": True, "description": "外设 index（必填）"},
            {"name": "id", "in": "body", "type": "string", "required": False, "description": "设备编号（改名时唯一性校验）"},
            {"name": "name", "in": "body", "type": "string", "required": False, "description": "设备名称（改名时唯一性校验）"},
            {"name": "distance", "in": "body", "type": "number", "required": False, "description": "开门距离"},
            {"name": "ip", "in": "body", "type": "string", "required": False, "description": "主机 IP"},
            {"name": "port", "in": "body", "type": "int", "required": False, "description": "端口"},
            {"name": "length", "in": "body", "type": "number", "required": False, "description": "门长度"},
            {"name": "width", "in": "body", "type": "number", "required": False, "description": "门宽度"},
            {"name": "height", "in": "body", "type": "number", "required": False, "description": "门高度"},
            {"name": "theta", "in": "body", "type": "number", "required": False, "description": "门角度"},
            {"name": "enable", "in": "body", "type": "bool", "required": False, "description": "是否启用"},
            {"name": "accessibleWhenDisable", "in": "body", "type": "bool", "required": False, "description": "禁用时是否可通行"},
            {"name": "manufacturer", "in": "body", "type": "string", "required": False, "description": "厂家"},
        ],
        "response_fields": [
            {"name": "code", "type": "int", "description": "0 成功；非 0 失败（20202 id 重复 / 20203 name 重复）"},
            {"name": "data", "type": "null", "description": "成功时为 null"},
            {"name": "msg", "type": "string", "description": "提示信息"},
        ],
        "request_example": {"index": 1, "name": "自动门-0001", "distance": 1.5, "enable": True},
        "response_example": {"code": 0, "data": None, "msg": "Success", "error": None},
        "notes": ["只更新请求中显式传入的字段（None 不覆盖）；index 或 id 至少给一个且需存在。"],
    },
}


def _path_part_ok(path: Path) -> bool:
    lower_parts = {p.lower() for p in path.parts}
    if lower_parts & EXCLUDE_PARTS:
        return False
    if path.name.lower() in EXCLUDE_FILES:
        return False
    if any(p.startswith("test") for p in lower_parts):
        return False
    return True


def _iter_py_files(scan_root: Path) -> Iterable[Path]:
    for p in sorted(scan_root.rglob("*.py")):
        if _path_part_ok(p):
            yield p


def _eval_str(node: Optional[ast.AST], consts: Dict[str, ast.AST], depth: int = 0) -> Optional[str]:
    if node is None or depth > 8:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        target = consts.get(node.id)
        return _eval_str(target, consts, depth + 1) if target is not None else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_str(node.left, consts, depth + 1)
        right = _eval_str(node.right, consts, depth + 1)
        if left is not None and right is not None:
            return left + right
    return None


def _collect_consts(tree: ast.AST) -> Dict[str, ast.AST]:
    consts: Dict[str, ast.AST] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    consts[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            consts[node.target.id] = node.value
    return consts


def _resolve_module_file(import_root: Path, module: str, level: int, current_file: Path) -> Optional[Path]:
    if level > 0:
        base = current_file.parent
        for _ in range(level - 1):
            base = base.parent
        target = base.joinpath(*module.split(".")) if module else base
    else:
        if not module:
            return None
        target = import_root.joinpath(*module.split("."))
    candidates = []
    if target.suffix == ".py":
        candidates.append(target)
    else:
        candidates.append(target.with_suffix(".py"))
        candidates.append(target / "__init__.py")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _call_name(call: ast.Call) -> Tuple[Optional[str], Optional[str]]:
    """返回 (对象名, 属性名)。"""
    func = call.func
    if isinstance(func, ast.Attribute):
        obj = func.value.id if isinstance(func.value, ast.Name) else None
        return obj, func.attr
    if isinstance(func, ast.Name):
        return None, func.id
    return None, None


def _kw(call: ast.Call, name: str) -> Optional[ast.AST]:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _norm_path(parts: Iterable[str]) -> str:
    joined = []
    for part in parts:
        if not part:
            continue
        p = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", part)
        p = p.strip("/")
        if p:
            joined.append(p)
    path = "/" + "/".join(joined)
    path = re.sub(r"/{2,}", "/", path)
    return path.rstrip("/") or "/"


def _normalize_catalog_path(path: str) -> str:
    p = (path or "").split("?", 1)[0].rstrip("/")
    return re.sub(r"\{[^/{}]+\}", "{}", p).lower()


def _parse_module(
    repo: Path, module_cn: str, service_slug: str, scan_sub: str, import_root_sub: str,
) -> List[Dict[str, Any]]:
    scan_root = (repo / scan_sub).resolve() if scan_sub != "." else repo.resolve()
    import_root = (repo / import_root_sub).resolve() if import_root_sub != "." else repo.resolve()
    files = list(_iter_py_files(scan_root))
    trees: Dict[Path, ast.AST] = {}
    consts: Dict[Path, Dict[str, ast.AST]] = {}
    source_texts: Dict[Path, str] = {}
    imports: Dict[Path, Dict[str, Tuple[Path, str]]] = {}
    routers: Dict[Path, Dict[str, str]] = {}
    apps: Dict[Path, set] = {}
    blueprints: Dict[Path, Dict[str, str]] = {}

    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(text, filename=str(path))
        except Exception:
            continue
        resolved = path.resolve()
        trees[resolved] = tree
        source_texts[resolved] = text
        consts[resolved] = _collect_consts(tree)
        file_imports: Dict[str, Tuple[Path, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                target = _resolve_module_file(import_root, node.module or "", node.level or 0, resolved)
                if not target:
                    continue
                for alias in node.names:
                    file_imports[alias.asname or alias.name] = (target, alias.name)
        imports[resolved] = file_imports

        file_routers: Dict[str, str] = {}
        file_apps: set = set()
        file_bps: Dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                if not isinstance(value, ast.Call):
                    continue
                _, cname = _call_name(value)
                for target in targets:
                    if not isinstance(target, ast.Name):
                        continue
                    if cname == "APIRouter":
                        prefix = _eval_str(_kw(value, "prefix"), consts[resolved]) or ""
                        file_routers[target.id] = prefix
                    elif cname == "FastAPI":
                        file_apps.add(target.id)
                    elif cname == "Blueprint":
                        prefix = _eval_str(_kw(value, "url_prefix"), consts[resolved]) or ""
                        file_bps[target.id] = prefix
        routers[resolved] = file_routers
        apps[resolved] = file_apps
        blueprints[resolved] = file_bps

    def resolve_var(cur_file: Path, name: str) -> Tuple[Path, str]:
        info = imports.get(cur_file, {}).get(name)
        return info if info else (cur_file, name)

    include_prefixes: Dict[Tuple[Path, str], List[str]] = {}
    blueprint_prefixes: Dict[Tuple[Path, str], List[str]] = {}
    for path, tree in trees.items():
        file_consts = consts[path]
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            obj, attr = _call_name(node)
            if attr == "include_router" and node.args and isinstance(node.args[0], ast.Name):
                target_file, target_var = resolve_var(path, node.args[0].id)
                prefix = _eval_str(_kw(node, "prefix"), file_consts) or ""
                include_prefixes.setdefault((target_file, target_var), []).append(prefix)
            elif attr == "register_blueprint" and node.args and isinstance(node.args[0], ast.Name):
                target_file, target_var = resolve_var(path, node.args[0].id)
                prefix = _eval_str(_kw(node, "url_prefix"), file_consts)
                if prefix is None:
                    prefix = blueprints.get(target_file, {}).get(target_var, "")
                blueprint_prefixes.setdefault((target_file, target_var), []).append(prefix or "")

    endpoints: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str]] = set()

    def add_endpoint(method: str, path_str: str, func_name: str, doc: str, source_file: Path, func_lineno: int) -> None:
        method = method.upper()
        path_str = _norm_path([path_str]) if path_str.startswith("/") else _norm_path(["/" + path_str])
        key = (method, path_str)
        if key in seen:
            return
        seen.add(key)
        try:
            rel = source_file.relative_to(repo.resolve()).as_posix()
        except Exception:
            rel = source_file.name
        summary = (doc or "").strip().splitlines()[0].strip() if doc else ""
        if not summary:
            summary = func_name.replace("_", " ")
        endpoints.append({
            "module": module_cn, "service": service_slug, "method": method, "path": path_str,
            "fn_name": func_name, "summary": summary[:200], "source": f"{rel}:{func_lineno}:{func_name}",
        })

    for path, tree in trees.items():
        file_routers = routers.get(path, {})
        file_apps = apps.get(path, set())
        file_bps = blueprints.get(path, {})
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            doc = ast.get_docstring(node) or ""
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call):
                    continue
                obj, attr = _call_name(dec)
                if not obj or not attr or not dec.args:
                    continue
                route_path = _eval_str(dec.args[0], consts[path])
                if route_path is None:
                    continue
                # FastAPI
                if obj in file_routers or obj in file_apps:
                    attr_l = attr.lower()
                    if attr_l not in FASTAPI_METHODS:
                        continue
                    if attr_l == "api_route":
                        methods_node = _kw(dec, "methods")
                        methods = []
                        if isinstance(methods_node, (ast.List, ast.Tuple)):
                            methods = [m.value.upper() for m in methods_node.elts if isinstance(m, ast.Constant) and isinstance(m.value, str)]
                        methods = methods or ["GET"]
                    elif attr_l == "websocket":
                        methods = ["WS"]
                    else:
                        methods = [attr_l.upper()]
                    if obj in file_routers:
                        router_prefix = file_routers[obj]
                        prefixes = include_prefixes.get((path, obj)) or [""]
                    else:
                        router_prefix = ""
                        prefixes = [""]
                    for inc in prefixes:
                        full = _norm_path([inc, router_prefix, route_path])
                        for method in methods:
                            add_endpoint(method, full, node.name, doc, path, node.lineno)
                    continue
                # Flask
                if obj in file_bps and attr.lower() in FLASK_METHODS:
                    methods_node = _kw(dec, "methods")
                    if attr.lower() in ("get", "post", "put", "delete", "patch"):
                        methods = [attr.upper()]
                    elif isinstance(methods_node, (ast.List, ast.Tuple)):
                        methods = [
                            m.value.upper() for m in methods_node.elts
                            if isinstance(m, ast.Constant) and isinstance(m.value, str)
                        ]
                    else:
                        methods = ["GET"]
                    methods = [m for m in methods if m not in ("HEAD", "OPTIONS")]
                    bp_prefixes = blueprint_prefixes.get((path, obj)) or [file_bps[obj]]
                    for bp_prefix in bp_prefixes:
                        full = _norm_path([bp_prefix, route_path])
                        for method in methods:
                            add_endpoint(method, full, node.name, doc, path, node.lineno)
                    continue
    return endpoints


def _make_id(service: str, method: str, path: str, used: set[str]) -> str:
    segments = [s for s in path.split("/") if s]
    strip = STRIP_FIRST_SEGMENT.get(service, set())
    if segments and segments[0] in strip:
        segments = segments[1:]
    cleaned = []
    for seg in segments:
        seg = seg.strip("{}")
        seg = re.sub(r"[^A-Za-z0-9_]+", "_", seg).strip("_")
        if seg:
            cleaned.append(seg)
    base = f"{service}." + (".".join(cleaned) if cleaned else "root")
    candidate = base
    if candidate in used:
        candidate = f"{base}.{method.lower()}"
    counter = 2
    while candidate in used:
        candidate = f"{base}.{method.lower()}_{counter}"
        counter += 1
    used.add(candidate)
    return candidate


def _danger_heuristic(method: str, path: str) -> bool:
    p = path.lower()
    if method.upper() in ("DELETE",):
        return True
    patterns = (
        "quick-rest", "quick-charge", "robot/command", "forcefinish", "fireregion",
        "trafficlock/update", "trafficlock/init", "trafficlock/delete", "restart",
        "executedoorevent", "activate", "emergency", "estop", "resetscan",
    )
    return any(k in p for k in patterns)


def _params_text_from_path(path: str) -> str:
    names = re.findall(r"\{([^/{}]+)\}", path)
    return "\n".join(f"{name} string 必填: 路径参数" for name in dict.fromkeys(names))


def scan(usp_root: Path, sample_catalog: Optional[Path] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    sample_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    sample_by_path: Dict[str, List[Dict[str, Any]]] = {}
    if sample_catalog and sample_catalog.is_file():
        try:
            raw = json.loads(sample_catalog.read_text(encoding="utf-8"))
            for it in raw.get("interfaces") or []:
                if not it.get("path"):
                    continue
                key = (str(it.get("method") or "").upper(), _normalize_catalog_path(it["path"]))
                sample_by_key[key] = it
                sample_by_path.setdefault(_normalize_catalog_path(it["path"]), []).append(it)
        except Exception:
            pass

    all_endpoints: List[Dict[str, Any]] = []
    module_stats: Dict[str, Dict[str, int]] = {}
    for repo_name, module_cn, service_slug, scan_sub, import_root_sub in MODULES:
        repo = (usp_root / repo_name).resolve()
        if not repo.is_dir():
            continue
        eps = _parse_module(repo, module_cn, service_slug, scan_sub, import_root_sub)
        module_stats[module_cn] = {"count": len(eps), "repo": repo_name}
        all_endpoints.extend(eps)

    used_ids: set[str] = set()
    rows: List[Dict[str, Any]] = []
    for ep in all_endpoints:
        method = ep["method"]
        path = ep["path"]
        key = (method, _normalize_catalog_path(path))
        # 门控详细字段优先 + 同路径示例目录（可能 method 不同，如 queryDoors GET/POST、storage GET/POST）
        detail: Dict[str, Any] = {}
        door = DOOR_ENRICH.get((method, path))
        if door:
            if "same_as" in door:
                base = DOOR_ENRICH.get(door["same_as"], {})
                detail = {k: base[k] for k in ("params", "response_fields", "request_example", "response_example") if k in base}
            else:
                detail = {k: door[k] for k in ("params", "response_fields", "request_example", "response_example") if k in door}
            detail_notes = door.get("notes") or []
        else:
            sample = sample_by_key.get(key)
            if not sample:
                candidates = sample_by_path.get(key[1]) or []
                sample = candidates[0] if candidates else None
            if sample:
                for field in ("params", "response_fields", "request_example", "response_example"):
                    if sample.get(field):
                        detail[field] = sample[field]
                detail_notes = list(sample.get("notes") or [])
                if ep["summary"] in ("", ep["fn_name"], ep["fn_name"].replace("_", " ")) and sample.get("name"):
                    ep["summary"] = sample["name"]
                if sample.get("danger"):
                    detail["danger"] = True
                    detail["danger_note"] = sample.get("danger_note") or ""
            else:
                detail_notes = []

        params = detail.get("params")
        if isinstance(params, list):
            params_text = "\n".join(
                f"{p.get('name')} {p.get('type') or 'string'} {'必填' if p.get('required') else '选填'}: {p.get('description') or ''}".rstrip()
                for p in params
            )
        elif isinstance(params, str):
            params_text = params
        else:
            params_text = _params_text_from_path(path)
        rfields = detail.get("response_fields")
        if isinstance(rfields, list):
            rfields_text = "\n".join(
                f"{p.get('name')} {p.get('type') or 'string'}: {p.get('description') or ''}".rstrip()
                for p in rfields
            )
        else:
            rfields_text = ""
        req_ex = detail.get("request_example", "")
        if not isinstance(req_ex, str):
            req_ex = json.dumps(req_ex, ensure_ascii=False)
        resp_ex = detail.get("response_example", "")
        if not isinstance(resp_ex, str):
            resp_ex = json.dumps(resp_ex, ensure_ascii=False)
        danger = bool(detail.get("danger")) or _danger_heuristic(method, path)
        notes = list(detail_notes)
        notes.append(f"来源: {ep['source']}")
        notes.append(f"函数说明: {ep['summary']}") if ep["summary"] and ep["summary"] not in notes else None
        id_ = _make_id(ep["service"], method, path, used_ids)
        rows.append({
            "接口ID": id_,
            "接口名称": ep["summary"] or ep["fn_name"],
            "模块/负责人": ep["module"],
            "方法": method,
            "路径": path,
            "危险接口（是/否）": "是" if danger else "否",
            "入参（一行一个字段）": params_text,
            "出参（一行一个字段）": rfields_text,
            "请求示例": req_ex,
            "响应示例": resp_ex,
            "首次引入版本": "",
            "状态（正常/废弃/删除）": "正常",
            "备注（已知坑/文档不一致）": "\n".join(n for n in notes if n),
            "本版本变化（第一版留空）": "",
        })
    stats = {"modules": module_stats, "total_endpoints": len(all_endpoints), "rows": len(rows)}
    return rows, stats


HEADERS = [
    "接口ID", "接口名称", "模块/负责人", "方法", "路径", "危险接口（是/否）",
    "入参（一行一个字段）", "出参（一行一个字段）", "请求示例", "响应示例",
    "首次引入版本", "状态（正常/废弃/删除）", "备注（已知坑/文档不一致）", "本版本变化（第一版留空）",
]


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="扫描 USP 现有代码生成接口清单 CSV")
    ap.add_argument("--usp-root", default="D:/Code/USP")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sample-catalog", default=str(DEFAULT_CATALOG_SAMPLE))
    args = ap.parse_args(argv)
    rows, stats = scan(Path(args.usp_root), Path(args.sample_catalog) if args.sample_catalog else None)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADERS)
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"已写入 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

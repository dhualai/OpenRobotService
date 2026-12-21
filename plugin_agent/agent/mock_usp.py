"""本地 Mock USP：按接口目录实现文档化接口，用于插件冒烟（不访问真实 USP）。"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse


def _norm_path(path: str) -> str:
    path = (path or "").split("?", 1)[0].rstrip("/")
    return re.sub(r"/\{[^/{}]+\}", "/{}", path).lower()


def _compile_known(path_methods: List[Tuple[str, str]]) -> List[Tuple[re.Pattern, set]]:
    merged: Dict[str, set] = {}
    for path, method in path_methods:
        n = _norm_path(path)
        merged.setdefault(n, set()).add((method or "POST").upper())
    out = []
    for n, methods in merged.items():
        regex = "^" + re.escape(n).replace(re.escape("/{}"), r"/[^/]+") + "$"
        out.append((re.compile(regex), methods))
    return out


def _default_storages(scenario: str) -> List[Dict[str, Any]]:
    if scenario == "full_empty_trigger":
        states = [("storage-01", "FULL"), ("storage-02", "EMPTY"), ("storage-03", "EMPTY"), ("storage-04", "EMPTY")]
    else:
        states = [("storage-01", "FULL"), ("storage-02", "EMPTY")]
    out = []
    for i, (sid, state) in enumerate(states, start=1):
        out.append({
            "id": sid,
            "mapId": "mock-map-1",
            "level": 1,
            "operateHeight": 0.15,
            "storageType": "FLAT_STORAGE",
            "occupyState": state,
            "businessId": f"mock-{i:02d}",
            "pointId": f"point-{i:02d}",
            "detectPointId": f"detect-{i:02d}",
        })
    return out


class MockState:
    def __init__(self, scenario: str = "full_empty_trigger"):
        self.scenario = scenario
        self.storages = _default_storages(scenario)
        self.storage_ids = {s["id"] for s in self.storages}
        self.tasks: List[Dict[str, Any]] = []
        self.robots: List[Dict[str, Any]] = [
            {
                "robotId": "agv-0001", "name": "模拟车1", "connectionState": "ONLINE", "workState": "IDLE",
                "operatingMode": "AUTOMATIC", "battery": 86, "speed": 0.0, "existError": False, "paused": False,
                "robotTypeId": "XCD-061", "robotClass": "CARRIER", "robotTypeName": "潜伏顶升机器人(600kg)",
                "mapId": "mock-map-1", "x": 1.2, "y": 3.4, "theta": 0.0, "degree": 0.0,
                "currentTaskId": None, "ip": "127.0.0.1", "runningState": [], "enableSchedule": True,
                "schedulable": True, "robotGroups": "g1", "isLoaded": False,
            },
        ]
        self.requests_log: List[Dict[str, Any]] = []
        self._seq = 0
        self._lock = threading.Lock()

    def next_task_id(self) -> str:
        self._seq += 1
        return f"mock-task-{self._seq:03d}"

    def create_task(self, body: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        if not isinstance(body, dict):
            return None, "请求体必须是任务对象"
        nodes = body.get("taskNodeList")
        if not isinstance(nodes, list) or not nodes:
            return None, "taskNodeList 必填且不能为空数组"
        clean_nodes = []
        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                return None, f"taskNodeList[{idx}] 必须是对象"
            sid = node.get("storageLocationId")
            if not sid:
                return None, f"taskNodeList[{idx}].storageLocationId 必填"
            if sid not in self.storage_ids:
                return None, f"库位不存在: {sid}（mock 可用: {sorted(self.storage_ids)}）"
            action = node.get("action")
            if action not in ("pick", "drop"):
                return None, f"taskNodeList[{idx}].action 只能是 pick 或 drop，收到: {action!r}"
            clean_nodes.append(dict(node))
        tid = body.get("id") or self.next_task_id()
        if any(t["id"] == str(tid) for t in self.tasks):
            return None, f"任务 id 重复: {tid}"
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        task = {
            "id": str(tid),
            "name": body.get("name"),
            "robotId": body.get("robotId"),
            "priority": body.get("priority", 0),
            "source": "API_CALL",
            "type": "BUSINESS",
            "status": "SCHEDULING",
            "createdTime": now,
            "updatedTime": now,
            "startTime": None,
            "endTime": None,
            "taskNodeList": [
                {
                    "id": str(n.get("id") or f"{tid}-{i + 1}"),
                    "storageLocationId": n.get("storageLocationId"),
                    "action": n.get("action"),
                    "status": "SCHEDULING",
                    "precondition": bool(n.get("precondition", False)),
                    "postcondition": bool(n.get("postcondition", False)),
                }
                for i, n in enumerate(clean_nodes)
            ],
        }
        self.tasks.append(task)
        return task, None


def _make_handler(state: MockState, known_patterns: List[Tuple[re.Pattern, set]]):
    def match_known(norm: str) -> Optional[set]:
        for regex, methods in known_patterns:
            if regex.match(norm):
                return methods
        return None

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # noqa: N802
            return

        # ---------- io ----------
        def _send(self, status: int, payload: Any):
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Any:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return None
            raw = self.rfile.read(length)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return "__INVALID_JSON__"

        def _record(self, method: str, raw_path: str, body: Any, status: int, code: Any):
            with state._lock:
                state.requests_log.append({
                    "method": method, "path": raw_path, "body": body,
                    "status": status, "code": code,
                })

        # ---------- dispatch ----------
        def do_GET(self):  # noqa: N802
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self):  # noqa: N802
            self._dispatch("PUT")

        def do_DELETE(self):  # noqa: N802
            self._dispatch("DELETE")

        def _dispatch(self, method: str):
            parsed = urlparse(self.path)
            raw_path = parsed.path
            norm = _norm_path(raw_path)
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            body = self._read_json() if method in ("POST", "PUT", "DELETE") else None
            if body == "__INVALID_JSON__":
                payload = {"code": "400", "data": None, "message": "请求体不是合法 JSON", "pagination": {}}
                self._send(400, payload)
                self._record(method, raw_path, None, 400, "400")
                return
            try:
                status, payload = self._handle(method, norm, raw_path, query, body)
            except Exception as exc:  # pragma: no cover
                status, payload = 500, {"code": "500", "data": None, "message": f"mock error: {exc}", "pagination": {}}
            self._send(status, payload)
            self._record(method, raw_path, body, status, payload.get("code") if isinstance(payload, dict) else None)

        def _handle(self, method: str, norm: str, raw_path: str, query: dict, body: Any) -> Tuple[int, dict]:
            def ok(data, pagination=None):
                return 200, {"code": "0", "data": data, "message": "操作成功", "pagination": pagination or {}}

            def err(message, code="1", status=200):
                return status, {"code": code, "data": None, "message": message, "pagination": {}}

            # ---------- 真实实现的文档接口 ----------
            if method == "POST" and norm == "/storageplatform/storage/querystorage":
                if body is None:
                    body = {}
                if not isinstance(body, dict):
                    return err("请求体必须是对象")
                try:
                    page = int(body.get("page") or 1)
                    size = int(body.get("size") or 10)
                except (TypeError, ValueError):
                    return err("page/size 必须是整数")
                items = list(state.storages)
                filters = body.get("filters")
                if filters:
                    if not isinstance(filters, dict):
                        return err("filters 必须是对象")
                    if "field" in filters:
                        field = filters.get("field")
                    elif isinstance(filters.get("occupyState"), str):
                        field = "occupyState"
                    else:
                        return err('filters 缺少 field（示例: {"field":"occupyState","op":"eq","value":"FULL"}）')
                    op = filters.get("op", "eq")
                    if op != "eq":
                        return err(f"不支持的过滤操作符: {op}（mock 仅支持 eq）")
                    value = filters.get("value")
                    if field not in items[0]:
                        return err(f"不支持的过滤字段: {field}")
                    items = [it for it in items if str(it.get(field)) == str(value)]
                total = len(items)
                start = max(0, (page - 1) * size)
                sliced = items[start:start + size]
                pages = (total + size - 1) // size if size > 0 else 0
                return ok(sliced, {"page": page, "pages": pages, "size": size, "total": total})

            if method == "POST" and norm == "/api/wcs/task":
                task, error = state.create_task(body)
                if error:
                    return err(error)
                return ok(task)

            if method == "POST" and norm == "/api/wcs/tasks":
                if not isinstance(body, list):
                    return err("请求体必须是任务对象数组")
                created = []
                for idx, item in enumerate(body):
                    task, error = state.create_task(item)
                    if error:
                        return err(f"第 {idx + 1} 个任务失败: {error}")
                    created.append(task)
                return ok(created)

            if method == "GET" and norm == "/api/tasks":
                try:
                    page = int(query.get("page") or 1)
                    size = int(query.get("size") or 10)
                except ValueError:
                    return err("page/size 必须是整数")
                items = list(state.tasks)
                for key in ("taskId", "status", "name", "robotId"):
                    val = query.get(key)
                    if val:
                        field = "id" if key == "taskId" else key
                        items = [t for t in items if str(t.get(field)) == val]
                total = len(items)
                start = max(0, (page - 1) * size)
                sliced = items[start:start + size]
                pages = (total + size - 1) // size if size > 0 else 0
                return ok(sliced, {"page": page, "pages": pages, "size": size, "total": total})

            if method == "POST" and norm == "/api/querytaskbatch":
                ids = body.get("taskIds") if isinstance(body, dict) else None
                if not isinstance(ids, list):
                    return err("taskIds 必须是数组")
                wanted = {str(x) for x in ids}
                return ok([t for t in state.tasks if t["id"] in wanted])

            if method == "GET" and norm == "/api/robots":
                items = list(state.robots)
                for key in ("robotId", "connectionState", "workState", "robotTypeId"):
                    val = query.get(key)
                    if val:
                        items = [r for r in items if str(r.get(key)) == val]
                return ok(items)

            if method == "POST" and norm == "/api/roboterrors":
                return ok(
                    [{
                        "index": 1, "robotId": "agv-0001", "errorCode": "MOCK_WARNING",
                        "level": "WARNING", "status": "ONGOING", "description": "mock robot warning",
                        "errorHash": "123456789", "taskId": None, "taskNodeId": None,
                    }],
                    {"page": 1, "size": 20, "total": 1, "pages": 1},
                )

            if method == "POST" and norm == "/api/robotanalysis":
                return ok(
                    [{
                        "index": 1, "robotId": "agv-0001", "robotName": "模拟车1",
                        "code": "MOCK_DIAG", "source": ["ROBOT"], "level": "WARNING", "priority": 5,
                        "detail": "mock diagnosis", "solution": ["CHECK_ROBOT"], "state": "RESOLVED",
                    }],
                    {"page": 1, "size": 20, "total": 1, "pages": 1},
                )

            # ---------- 其余已登记的文档接口：统一返回成功并记录 ----------
            methods = match_known(norm)
            if methods is not None:
                if method in methods:
                    return ok(True)
                return err(f"method 不允许: {method}（文档方法: {sorted(methods)}）", code="405", status=405)

            return 404, {"code": "404", "data": None, "message": f"未登记的接口: {raw_path}", "pagination": {}}

    return Handler


class MockUspServer:
    """线程内运行的 Mock USP，上下文管理器或 start()/stop() 使用。"""

    def __init__(self, scenario: str = "full_empty_trigger", catalog=None):
        self.scenario = scenario
        self.state = MockState(scenario)
        if catalog is None:
            from .catalog import Catalog
            catalog = Catalog()
        path_methods = [
            (it["path"], it.get("method", "POST"))
            for it in catalog.interfaces
            if it.get("path")
        ]
        self._known_patterns = _compile_known(path_methods)
        handler = _make_handler(self.state, self._known_patterns)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.daemon_threads = True
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests_log(self) -> List[Dict[str, Any]]:
        return self.state.requests_log

    @property
    def tasks(self) -> List[Dict[str, Any]]:
        return self.state.tasks

    def start(self) -> "MockUspServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self) -> "MockUspServer":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

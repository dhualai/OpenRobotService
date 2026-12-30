"""本地 Mock USP：按当前 USP 版本目录实现接口路由（含常用任务/库位有状态 mock + 目录示例响应兜底）。"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

ACTIVE_FLOW_STATUSES = {"CREATED", "SCHEDULING"}
TERMINAL_FLOW_STATUSES = {"FINISHED", "FAILED", "CANCELLED"}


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
            "businessId": sid,
            "pointId": f"point-{i:02d}",
            "detectPointId": f"detect-{i:02d}",
        })
    return out


def _now_iso_z() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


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
        self._flow_seq = 10000
        self._node_seq = 1000
        self._lock = threading.Lock()

    # ---------- task creation (V2.5 /api/wcs/task) ----------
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
        now = _now_iso_z()
        task = {
            "id": str(tid),
            "sourceTaskId": None,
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
                    "actionParameters": n.get("actionParameters"),
                    "notificationUrl": n.get("notificationUrl") or "",
                }
                for i, n in enumerate(clean_nodes)
            ],
            "releasePoints": [],
        }
        self.tasks.append(task)
        return task, None

    # ---------- task creation (编排版 /TaskFlow/usp/task) ----------
    def next_flow_task_id(self) -> str:
        self._flow_seq += 1
        return str(self._flow_seq)

    def next_node_id(self) -> int:
        self._node_seq += 1
        return self._node_seq

    def create_flow_task(self, body: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str], bool]:
        """返回 (task, error, is_existing)。"""
        if not isinstance(body, dict):
            return None, "请求体必须是对象", False
        nodes = body.get("taskNodeList")
        if not isinstance(nodes, list) or not nodes:
            return None, "taskNodeList 必填且不能为空数组", False
        clean_nodes = []
        for idx, node in enumerate(nodes):
            if not isinstance(node, dict):
                return None, f"taskNodeList[{idx}] 必须是对象", False
            sid = node.get("storageLocationId")
            if not sid:
                if node.get("areaId"):
                    return None, f"taskNodeList[{idx}] mock 仅支持 storageLocationId（areaId 自动选库需真实环境）", False
                return None, f"taskNodeList[{idx}] 需要 storageLocationId", False
            if sid not in self.storage_ids:
                return None, f"库位不存在: {sid}（mock 可用: {sorted(self.storage_ids)}）", False
            action = node.get("action")
            if action not in ("pick", "drop", "move"):
                return None, f"taskNodeList[{idx}].action 只能是 pick / drop / move，收到: {action!r}", False
            clean_nodes.append(dict(node))

        biz_id = body.get("id")
        if biz_id is not None and str(biz_id).strip() != "":
            for t in self.tasks:
                if t.get("sourceTaskId") == str(biz_id) and t.get("status") not in TERMINAL_FLOW_STATUSES:
                    return t, None, True

        tid = self.next_flow_task_id()
        now = _now_iso_z()
        task_nodes = []
        release_points = []
        for n in clean_nodes:
            nid = self.next_node_id()
            node = {
                "id": nid,
                "storageLocationId": n.get("storageLocationId"),
                "action": n.get("action"),
                "status": "RUNNING",
                "precondition": bool(n.get("precondition", False)),
                "postcondition": bool(n.get("postcondition", False)),
                "actionParameters": n.get("actionParameters"),
                "notificationUrl": n.get("notificationUrl") or "",
                "createdTime": now,
                "updatedTime": now,
                "startTime": None,
                "endTime": None,
            }
            task_nodes.append(node)
            if node["precondition"]:
                release_points.append({
                    "id": str(nid), "kind": "precondition", "nodeSubType": node.get("action") or "move",
                    "name": f"{node.get('action')} precondition", "latched": False, "canRelease": True,
                })
            if node["postcondition"]:
                release_points.append({
                    "id": str(nid), "kind": "postcondition", "nodeSubType": node.get("action") or "move",
                    "name": f"{node.get('action')} postcondition", "latched": False, "canRelease": True,
                })
        task = {
            "id": tid,
            "sourceTaskId": str(biz_id) if biz_id is not None and str(biz_id).strip() != "" else None,
            "name": body.get("name"),
            "robotId": body.get("robotId"),
            "priority": body.get("priority", 0),
            "source": body.get("source") or "SCHEDULER",
            "type": "FLOW_TASK",
            "status": "SCHEDULING",
            "createdTime": now,
            "updatedTime": now,
            "startTime": None,
            "endTime": None,
            "taskNodeList": task_nodes,
            "releasePoints": release_points,
            "extra": {"selectionMode": "auto"},
        }
        self.tasks.append(task)
        return task, None, False


def _generic_payload(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    raw = entry.get("response_example")
    if raw is None or raw == "":
        return None
    data: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except Exception:
            return None
    if isinstance(data, dict) and "code" in data:
        return data
    return {"code": "0", "data": data, "message": "操作成功", "pagination": {}}


def _make_handler(state: MockState, known_patterns: List[Tuple[re.Pattern, set]],
                  generic_patterns: Optional[List[Tuple[re.Pattern, Dict[str, Dict[str, Any]]]]] = None):
    generic_patterns = generic_patterns or []

    def match_known(norm: str) -> Optional[set]:
        for regex, methods in known_patterns:
            if regex.match(norm):
                return methods
        return None

    def find_generic(norm: str, method: str) -> Optional[Dict[str, Any]]:
        for regex, by_method in generic_patterns:
            if regex.match(norm):
                return by_method.get(method.upper())
        return None

    def flow_task_view(t: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": t["id"],
            "sourceTaskId": t.get("sourceTaskId"),
            "name": t.get("name"),
            "robotId": t.get("robotId"),
            "priority": 0 if t.get("type") == "FLOW_TASK" else t.get("priority", 0),
            "createdTime": t.get("createdTime"),
            "updatedTime": t.get("updatedTime"),
            "startTime": None,
            "endTime": None,
            "source": t.get("source"),
            "type": "FLOW_TASK",
            "status": t.get("status"),
            "taskNodeList": [
                {
                    "id": n.get("id"), "storageLocationId": n.get("storageLocationId"),
                    "action": n.get("action"), "precondition": n.get("precondition", False),
                    "postcondition": n.get("postcondition", False),
                    "actionParameters": n.get("actionParameters"),
                    "notificationUrl": n.get("notificationUrl") or "",
                    "status": n.get("status"), "createdTime": t.get("createdTime"),
                    "updatedTime": t.get("updatedTime"), "startTime": None, "endTime": None,
                }
                for n in (t.get("taskNodeList") or [])
            ],
            "releasePoints": t.get("releasePoints") or [],
            "extra": t.get("extra") or {},
        }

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

            def okf(data, msg="操作成功", pagination=None):
                return 200, {"code": 0, "data": data, "msg": msg, "error": None, "pagination": pagination or {}}

            def errf(message, code=110400, key="WCS_REQUEST_FAILED", data=None, pagination=None):
                return 200, {
                    "code": code, "data": data, "msg": message,
                    "error": {"key": key, "params": {"message": message}},
                    "pagination": pagination or {},
                }

            def parse_page_size(src: dict, default_size: int) -> Tuple[int, int]:
                try:
                    page = int(src.get("page") or 1)
                    size = int(src.get("size") or default_size)
                except (TypeError, ValueError):
                    raise ValueError("page/size 必须是整数")
                return max(1, page), max(1, size)

            # ================= 编排版 TaskFlow 接口 =================
            if norm == "/taskflow/usp/task" and method == "POST":
                task, error, existing = state.create_flow_task(body)
                if error:
                    return errf(error, code=110400, key="WCS_TASK_CREATE_FAILED")
                return okf(task)

            if norm == "/taskflow/usp/tasks" and method == "GET":
                try:
                    page, size = parse_page_size(query, 20)
                except ValueError as exc:
                    return errf(str(exc), code=110901, key="INVALID_REQUEST")
                items = [t for t in state.tasks if t.get("type") == "FLOW_TASK"]
                task_id = query.get("taskId")
                task_ids = query.get("taskIds")
                source_task_id = query.get("sourceTaskId")
                name = query.get("name")
                status_q = query.get("status")
                if task_id:
                    items = [t for t in items if t["id"] == task_id]
                elif task_ids:
                    wanted = {x.strip() for x in task_ids.split(",") if x.strip()}
                    items = [t for t in items if t["id"] in wanted]
                elif name:
                    items = [t for t in items if name.lower() in str(t.get("name") or "").lower()]
                if source_task_id:
                    items = [t for t in items if str(t.get("sourceTaskId")) == source_task_id]
                if status_q:
                    items = [t for t in items if str(t.get("status")) == status_q]
                total = len(items)
                start = max(0, (page - 1) * size)
                sliced = items[start:start + size]
                pages = (total + size - 1) // size if size > 0 else 0
                return okf([flow_task_view(t) for t in sliced],
                           pagination={"page": page, "pages": pages, "size": len(sliced), "total": total})

            if norm == "/taskflow/usp/task/cancel/batch" and method == "POST":
                if not isinstance(body, list):
                    return errf("请求体必须为字符串数组", code=110402, key="WCS_TASK_CANCEL_FAILED", data=False)
                ids = [str(x) for x in body]
                if any(not x.isdigit() for x in ids):
                    return errf("任务 ID 不是数字", code=110402, key="WCS_TASK_CANCEL_FAILED", data=False)
                wanted = set(ids)
                now = _now_iso_z()
                for t in state.tasks:
                    if t["id"] in wanted and t.get("status") not in ("FINISHED", "FAILED", "CANCELLED"):
                        t["status"] = "CANCELLED"
                        t["updatedTime"] = now
                return okf(True)

            if norm in ("/taskflow/usp/task/precondition", "/taskflow/usp/task/postcondition") and method == "POST":
                label = "前置" if norm.endswith("precondition") else "后置"
                if not isinstance(body, dict):
                    return errf("请求体必须是对象", code=110901, key="INVALID_REQUEST")
                tid = str(body.get("taskId") or "")
                nid = str(body.get("taskNodeId") or "")
                if not tid.isdigit() or not nid.isdigit():
                    return errf("taskId / taskNodeId 不是数字", code=110901, key="INVALID_REQUEST")
                task = next((t for t in state.tasks if t["id"] == tid and t.get("type") == "FLOW_TASK"), None)
                if not task:
                    return errf("任务不存在", code=110401, key="TASK_NOT_FOUND")
                node = next((n for n in (task.get("taskNodeList") or []) if str(n.get("id")) == nid), None)
                if not node:
                    return errf("节点不存在或不属于该任务", code=110401, key="TASK_NODE_NOT_FOUND")
                flag = "precondition" if norm.endswith("precondition") else "postcondition"
                if not node.get(flag):
                    return errf(f"未启用{label}等待", code=110407, key="CONDITION_NOT_ENABLED")
                return okf(True, msg=f"触发{label}条件成功")

            if norm == "/taskflow/usp/task/release" and method == "POST":
                if not isinstance(body, dict):
                    return errf("请求体必须是对象", code=110901, key="INVALID_REQUEST")
                tid = str(body.get("taskId") or "")
                rpid = str(body.get("releasePointId") or "")
                kind = body.get("kind")
                if not tid.isdigit() or not rpid.isdigit():
                    return errf("taskId / releasePointId 不是数字", code=110901, key="INVALID_REQUEST")
                if kind not in ("precondition", "postcondition", "manual_wait"):
                    return errf(f"非法 kind: {kind}", code=110412, key="RELEASE_KIND_INVALID")
                task = next((t for t in state.tasks if t["id"] == tid and t.get("type") == "FLOW_TASK"), None)
                if not task:
                    return errf("任务不存在", code=110401, key="TASK_NOT_FOUND")
                points = task.get("releasePoints") or []
                match = next((p for p in points if str(p.get("id")) == rpid and p.get("kind") == kind), None)
                if not match:
                    if any(str(p.get("id")) == rpid for p in points):
                        return errf("kind 与节点类型不匹配", code=110413, key="RELEASE_KIND_MISMATCH")
                    return errf("节点不存在或不属于该任务", code=110401, key="TASK_NODE_NOT_FOUND")
                return okf({
                    "ok": True, "mode": "immediate", "kind": kind,
                    "flowInstanceId": int(tid), "releasePointId": int(rpid),
                }, msg="放行成功")

            if norm == "/taskflow/areatemplatebindings/resetscan" and method == "POST":
                if not isinstance(body, dict) or not body.get("areaId"):
                    return errf("areaId 为空或库区不存在", code=110218, key="FLOW_INVALID_AREA")
                return okf({"areaId": str(body["areaId"]), "updatedCount": 0})

            if norm == "/taskflow/usp/robots" and method == "GET":
                try:
                    page, size = parse_page_size(query, 10)
                except ValueError as exc:
                    return errf(str(exc), code=110901, key="INVALID_REQUEST")
                items = []
                for r in state.robots:
                    item = {
                        "robotId": r.get("robotId"), "robotTypeId": r.get("robotTypeId"),
                        "connectionState": r.get("connectionState"), "workState": r.get("workState"),
                        "paused": "true" if r.get("paused") else "false",
                        "mapId": r.get("mapId"), "operatingMode": r.get("operatingMode"),
                        "existError": "true" if r.get("existError") else "false",
                    }
                    if all(str(item.get(k)) == str(v) for k, v in query.items()
                           if k in ("robotId", "robotTypeId", "connectionState", "workState", "paused", "mapId", "operatingMode", "existError")):
                        items.append(item)
                total = len(items)
                start = max(0, (page - 1) * size)
                sliced = items[start:start + size]
                pages = (total + size - 1) // size if size > 0 else 0
                return okf(sliced, pagination={"page": page, "pages": pages, "size": len(sliced), "total": total})

            # ================= 产品接口 V2.5 =================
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
                items = [t for t in state.tasks if t.get("type") != "FLOW_TASK"]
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
                return ok([t for t in state.tasks if t["id"] in wanted and t.get("type") != "FLOW_TASK"])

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

            # ---------- 其余已登记的文档接口：按目录示例响应返回，没有示例则统一返回成功 ----------
            methods = match_known(norm)
            if methods is not None:
                if method in methods:
                    generic_entry = find_generic(norm, method)
                    if generic_entry is not None:
                        payload = _generic_payload(generic_entry)
                        if payload is not None:
                            return 200, payload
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
            if it.get("path") and it.get("method") != "WS"
        ]
        self._known_patterns = _compile_known(path_methods)
        generic_map: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for it in catalog.interfaces:
            if not it.get("path") or it.get("method") == "WS":
                continue
            norm = _norm_path(it["path"])
            generic_map.setdefault(norm, {}).setdefault(str(it.get("method") or "POST").upper(), it)
        generic_patterns = []
        for norm, by_method in generic_map.items():
            regex = "^" + re.escape(norm).replace(re.escape("/{}"), r"/[^/]+") + "$"
            generic_patterns.append((re.compile(regex), by_method))
        handler = _make_handler(self.state, self._known_patterns, generic_patterns)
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

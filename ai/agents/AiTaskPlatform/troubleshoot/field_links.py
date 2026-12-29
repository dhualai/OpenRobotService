"""把目录里的业务证据源解析为现场日志，提取仅供继续检索的带类型编号。"""
import json
import re

from ..server_pull.redact import redact_text

_ALIASES = {"TM": "algo:TASK-MANAGER", "TMS": "algo:TMS-MAP", "DM": "algo:DYNAMIC_MAP"}
_LOGS = {"base.task", "base.robot", "base.mqtt", "base.web", "base.socket",
         "taskflow", "device", "robot_adapter", "storage"}


def log_sources(steps, step, observed):
    """只扩到直接交接两侧，诊断参考边、PLC、用户界面等不能当成可读日志。"""
    target = steps.get(step, {})
    previous = steps.get(observed, {})
    boundary = (observed in target.get("_producers", {}) or step in previous.get("_producers", {}))
    keys = list(target.get("_source_keys", ()))
    if boundary:
        keys.extend(previous.get("_source_keys", ()))
    return list(dict.fromkeys(_ALIASES.get(k, k) for k in keys if k in _LOGS or k in _ALIASES))


# 解析协议字段，不从自然语言、时间戳或任意同值数字推断关联。
_FIELD = re.compile(r"""(?<![\w])([A-Za-z_]+)["']?\s*[:=]\s*["']?([A-Za-z0-9][A-Za-z0-9._-]{0,39})(?![\w.-])""")
_COMMON = {"usptaskid": "调度任务", "usptasknodeid": "调度节点", "usptaskflowid": "流程",
           "schedulertaskid": "调度任务", "eventid": "事件", "devicetaskid": "外设任务",
           "flowinstanceid": "流程", "atomicid": "编排原子任务", "devicedispatchid": "外设索引"}
_NEXT = {"流程": "taskflow", "编排原子任务": "taskflow", "调度任务": "base.task",
         "调度节点": "base.robot", "事件": "device", "外设任务": "device", "外设索引": "taskflow",
         "车辆订单": "base.mqtt"}
ID_FIELDS = {"flowInstanceId": "流程", "uspTaskFlowId": "流程", "atomicId": "编排原子任务",
             "uspTaskId": "调度任务", "schedulerTaskId": "调度任务", "uspTaskNodeId": "调度节点",
             "taskNodeId": "调度节点", "deviceTaskId": "外设任务", "deviceDispatchId": "外设索引",
             "eventId": "事件", "orderId": "车辆订单"}


def _outbox_records(line):
    """TaskFlow worker 的 data[].taskNodeList[] 按节点逐个回写，拒绝截断回执。"""
    try:
        reply = json.loads(line.partition("response=")[2])
    except (ValueError, RecursionError):
        return
    if not isinstance(reply, dict) or not isinstance(reply.get("data"), list):
        return
    for task in reply["data"]:
        if not isinstance(task, dict) or not isinstance(task.get("taskNodeList"), list):
            continue
        for node in task["taskNodeList"]:
            if not isinstance(node, dict) or not isinstance(node.get("notificationData"), dict):
                continue
            record = {"编排原子任务": str(node["notificationData"].get("atomicId")),
                      "调度任务": str(task.get("id")), "调度节点": str(node.get("id"))}
            if all(re.fullmatch(r"[0-9]{1,20}", v) and not redact_text(v)[1] for v in record.values()):
                yield record


def _pairs(source, line, *, single=False):
    fields = _COMMON.copy()
    if source.startswith(("algo:", "base.")) or source in ("algo", "mod:base", "robot_adapter", "mod:robotAdapter"):
        fields.update(taskid="调度任务", tasknodeid="调度节点", orderid="车辆订单")
    elif source in ("device", "mod:devicePlatform"):
        fields.update(taskid="外设任务", taskindex="外设索引", index="外设索引")
    elif source in ("taskflow", "mod:taskFlowPlatform"):
        if "response=" in line and "taskNodeList" in line:
            yield from _outbox_records(line)
            return
    else:
        return
    # 同一日志可能包含整车队或批量任务。不同对象、换行、重复的同类字段均不拼接。
    for fragment in re.split(r"[{}\[\]\r\n]", line):
        ids = {}
        for key, value in _FIELD.findall(fragment):
            kind = fields.get(key.lower().replace("_", ""))
            if not kind or value.lower() in ("none", "null", "true", "false") or redact_text(value)[1]:
                continue
            if kind in ids and ids[kind] != value:
                break
            ids[kind] = value
        else:
            # TaskFlow 的 deviceDispatchId 本身有类型；外设日志中泛化的 index 必须与任务成对。
            if "外设索引" in ids and "外设任务" not in ids and source in ("device", "mod:devicePlatform"):
                continue
            if ids and (single or len(ids) > 1):
                yield ids


def locate_handoffs(res, links):
    """仅记录另一来源实际出现的同类型编号。不能据此断言执行成功。"""
    for link in links:
        dest = link["next_source"]
        if dest == link["source"]:
            continue
        group = (res.get("sources") or {}).get(dest) or {}
        for i, line in enumerate(group.get("entries") or (), 1):
            if any(row.get(link["kind"]) == link["id"] and row.get(link["origin"], link["seed"]) == link["seed"]
                   for row in _pairs(dest, line, single=True)):
                link["next_entry"] = i
                break


def related_ids(res, task_ids, cap=4, *, typed=None):
    seeds = {v for v in task_ids if not redact_text(v)[1]}
    links = []
    if not seeds:
        return links
    for source, group in (res.get("sources") or {}).items():
        for num, line in enumerate(group.get("entries") or [], 1):
            for record in _pairs(source, line):
                anchors = [k for k, v in record.items() if v in seeds]
                if len(anchors) != 1:
                    continue
                anchor = anchors[0]
                if typed and record[anchor] in typed and typed[record[anchor]] != {anchor}:
                    continue
                for kind, value in record.items():
                    if value in seeds or any(link["kind"] == kind and link["id"] == value for link in links):
                        continue
                    stamp = re.search(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d", line[:60])
                    links.append(dict(origin=anchor, seed=record[anchor], kind=kind, id=value,
                                      source=source, entry=num, at=stamp[0] if stamp else "", next_source=_NEXT[kind]))
                    if len(links) >= cap:
                        return links
    return links

"""韩国TOS输送线空满触发搬运插件（编排版）（tos-full-empty-trigger-orch）

需求（韩国 TOS 项目，编排版上游对接）：
现场有两个输送线接任务的起点与两个输送线搬运的终点，起点/终点均装 PLC 光电检测空满。
任一起点库位有货（occupyState == FULL）且至少有一个终点库位有空位（occupyState == EMPTY）时，
调用编排版创建任务接口 POST /TaskFlow/usp/task 创建一条 pick(有货起点) -> drop(有空位终点) 的搬运任务。

幂等规则（同一搬运需求不重复下单）：
1. 上游业务单号（请求体 id，响应/回调里为 sourceTaskId）确定性生成：
   "<order_id_prefix>-<起点库位业务编号>-<终点库位业务编号>"；编排版对未终态的同 id 幂等返回已有任务。
2. 下单前先用 GET /TaskFlow/usp/tasks 查在途任务（CREATED / SCHEDULING）：
   - 起点被在途任务 pick 占用，或某候选业务单号已存在于在途 sourceTaskId -> 跳过该起点；
   - 终点被在途任务 drop 占用 -> 本轮不选该终点。
3. 区分上游业务单号（sourceTaskId，字符串）与 USP 任务 ID（响应 data.id，数字）：
   本插件只把 data.id 记录到摘要，不会把 sourceTaskId 当作 taskId 使用。

只调用接口目录中登记的三个接口（编排版 flow.*）：
- flow.storage.query  POST /storagePlatform/storage/queryStorage
- flow.task.query     GET  /TaskFlow/usp/tasks
- flow.task.create    POST /TaskFlow/usp/task

契约：run_once(config) 完成一个轮询周期并返回摘要 dict；导入模块时不发起网络请求。
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path
from typing import Any, Optional

import rules
from usp_client import ApiError, UspClient

logger = logging.getLogger("plugin")

# 接口目录中登记的路径
PATH_STORAGE_QUERY = "/storagePlatform/storage/queryStorage"
PATH_TASK_QUERY = "/TaskFlow/usp/tasks"
PATH_TASK_CREATE = "/TaskFlow/usp/task"


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return rules.text(value).lower() in {"1", "true", "yes", "y", "on"}


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Plugin:
    def __init__(self, config: dict, client: Any):
        self.config = config
        self.client = client

    # ------------------------------------------------------------------ 请求构造
    def build_create_body(self, order_id: str, source: str, target: str) -> dict:
        """构造 POST /TaskFlow/usp/task 请求体（字段见接口目录 flow.task.create）。"""
        precondition = _as_bool(self.config.get("precondition"), False)
        postcondition = _as_bool(self.config.get("postcondition"), False)
        body: dict = {
            "id": order_id,
            "name": rules.text(self.config.get("task_name")) or "tos_conveyor_transfer",
            "taskNodeList": [
                {
                    "storageLocationId": source,
                    "action": "pick",
                    "precondition": precondition,
                    "postcondition": postcondition,
                },
                {
                    "storageLocationId": target,
                    "action": "drop",
                    "precondition": precondition,
                    "postcondition": postcondition,
                },
            ],
        }
        source_tag = rules.text(self.config.get("source_tag"))
        if source_tag:
            body["source"] = source_tag
        priority = _as_int(self.config.get("priority", 0), 0)
        if priority:
            body["priority"] = priority
        load_type = rules.text(self.config.get("load_type"))
        if load_type:
            body["loadType"] = load_type
        notification_url = rules.text(self.config.get("notification_url"))
        if notification_url:
            body["notificationUrl"] = notification_url
            body["needNotification"] = True
        else:
            # 未配置回调地址时显式关闭回调
            body["needNotification"] = False
        return body

    # ---------------------------------------------------------------------- 查询
    def query_storage_states(self) -> dict:
        """POST /storagePlatform/storage/queryStorage -> {库位业务编号: occupyState}。"""
        states: dict = {}
        page_size = max(1, _as_int(self.config.get("storage_query_page_size", 200), 200))
        max_pages = max(1, _as_int(self.config.get("storage_query_max_pages", 5), 5))
        page = 1
        while page <= max_pages:
            data = self.client.request(
                "POST", PATH_STORAGE_QUERY, json_body={"page": page, "size": page_size}
            )
            rows = rules.as_rows(data)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                biz_id = rules.text(
                    row.get("businessId") or row.get("storageLocationId") or row.get("id")
                )
                if biz_id:
                    states[biz_id] = rules.text(
                        row.get("occupyState") or row.get("state")
                    ).upper()
            if len(rows) < page_size:
                break
            page += 1
        return states

    def query_in_flight_tasks(self) -> list:
        """GET /TaskFlow/usp/tasks -> 在途（CREATED/SCHEDULING）任务列表。"""
        tasks: list = []
        page_size = max(1, _as_int(self.config.get("in_flight_page_size", 100), 100))
        max_pages = max(1, _as_int(self.config.get("in_flight_max_pages", 3), 3))
        page = 1
        while page <= max_pages:
            data = self.client.request(
                "GET", PATH_TASK_QUERY, params={"page": page, "size": page_size}
            )
            rows = rules.as_rows(data)
            tasks.extend(row for row in rows if isinstance(row, dict))
            if len(rows) < page_size:
                break
            page += 1
        return [
            t for t in tasks
            if rules.text(t.get("status")).upper() in rules.IN_FLIGHT_STATUSES
        ]

    # -------------------------------------------------------------------- 主流程
    def run_once(self) -> dict:
        summary: dict = {
            "created": 0,
            "created_tasks": [],
            "full_sources": [],
            "empty_targets": [],
            "in_flight_tasks": 0,
            "skipped_sources": [],
            "errors": [],
        }
        start_ids = rules.storage_ids(self.config, "start_storages")
        end_ids = rules.storage_ids(self.config, "end_storages")
        if not start_ids or not end_ids:
            message = "配置缺少 start_storages 或 end_storages，无法判断空满触发条件"
            logger.warning(message)
            summary["errors"].append(message)
            return summary

        states = self.query_storage_states()
        full_sources = [s for s in start_ids if states.get(s) == "FULL"]
        empty_targets = [t for t in end_ids if states.get(t) == "EMPTY"]
        summary["full_sources"] = full_sources
        summary["empty_targets"] = empty_targets
        if not full_sources or not empty_targets:
            logger.info(
                "本轮不满足触发条件 full_sources=%s empty_targets=%s", full_sources, empty_targets
            )
            return summary

        in_flight = self.query_in_flight_tasks()
        summary["in_flight_tasks"] = len(in_flight)
        pick_used, drop_used, source_task_ids = rules.analyse_in_flight(in_flight)
        order_id_factory = lambda s, t: rules.build_order_id(self.config, s, t)

        max_tasks = max(1, _as_int(self.config.get("max_tasks_per_cycle", 1), 1))
        while summary["created"] < max_tasks:
            source, target = rules.select_pair(
                full_sources, empty_targets, pick_used, drop_used, source_task_ids,
                order_id_factory,
            )
            if source is None or target is None:
                break
            order_id = order_id_factory(source, target)
            body = self.build_create_body(order_id, source, target)
            try:
                data = self.client.request("POST", PATH_TASK_CREATE, json_body=body)
            except ApiError as exc:
                logger.warning("创建任务失败 order_id=%s: %s", order_id, exc)
                summary["errors"].append(f"{order_id}: {exc.message}")
                summary["skipped_sources"].append(source)
                pick_used.add(source)
                continue
            data = data if isinstance(data, dict) else {}
            usp_task_id = rules.text(data.get("id"))
            summary["created_tasks"].append(
                {
                    "order_id": order_id,
                    "source_task_id": rules.text(data.get("sourceTaskId")) or order_id,
                    "usp_task_id": usp_task_id,
                    "pick_storage": source,
                    "drop_storage": target,
                }
            )
            summary["created"] += 1
            pick_used.add(source)
            drop_used.add(target)
            source_task_ids.add(order_id)
            logger.info(
                "已创建搬运任务 order_id=%s usp_task_id=%s %s -> %s",
                order_id, usp_task_id, source, target,
            )
        return summary


def run_once(config: dict) -> dict:
    client = UspClient(
        config["usp_base_url"],
        token=(config.get("usp_token") or None),
        timeout=float(config.get("http_timeout_seconds", 10)),
    )
    return Plugin(config, client).run_once()


def _load_config(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(description="韩国TOS输送线空满触发搬运插件（编排版）")
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.json")),
                    help="配置文件路径（可从 config.example.json 复制）")
    ap.add_argument("--once", action="store_true", help="只运行一轮后退出")
    ap.add_argument("--cycles", type=int, default=0, help="最多运行 N 轮（0 表示常驻循环）")
    args = ap.parse_args()
    config = _load_config(args.config)
    interval = float(config.get("poll_interval_seconds", 5))
    limit = 1 if args.once else args.cycles
    count = 0
    while True:
        summary = run_once(config)
        logger.info("run_once summary=%s", summary)
        count += 1
        if limit and count >= limit:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()

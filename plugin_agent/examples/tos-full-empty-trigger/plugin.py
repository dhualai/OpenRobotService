"""TOS 空满触发搬运插件（tos-full-empty-trigger）

需求（韩国 TOS 项目）：
    现场有 2 条接任务的输送线（起点）与 2 条承接搬运的目标输送线（终点），起点/终点均装有 PLC 光电
    检测空满状态。要求：**任一起点有货（库位状态 FULL）且至少有一个终点有空位（库位状态 EMPTY）** 时，
    自动触发一条搬运任务：从有货的起点 pick，搬运到有空位的终点 drop；同一搬运需求不重复下单。

实现规则（每轮 run_once）：
    1. 调 `storage.query` 分别查 occupyState=FULL / EMPTY 的库位，与配置中的起点/终点库位列表求交集；
    2. 若没有 FULL 起点或没有 EMPTY 终点 → 本轮不下单；
    3. 调 `task.query`（按在途状态 CREATED/SCHEDULING/PROCESSING/PAUSED 逐个查询）取在途任务，
       解析每个任务节点的 (pick 库位, drop 库位)：
         - 在途任务已占用（pick）的起点库位 → 本轮跳过该起点（幂等，避免重复下单）；
         - 在途任务已占用（drop）的终点库位 → 视为已被预定，本轮不再作为目标终点；
    4. 按配置顺序，把“未占用的 FULL 起点”与“未被预定的 EMPTY 终点”配对，调 `task.create`
       下发 pick → drop 任务（每轮最多 max_tasks_per_cycle 条，默认 1 条）。

契约：`run_once(config) -> dict` 完成一个轮询周期并返回可 JSON 序列化摘要；导入模块时不发起任何网络请求。
接口用法全部来自《USP 产品接口文档》V2.5 接口目录（storage.query / task.query / task.create）。
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from usp_client import ApiError, UspClient

logger = logging.getLogger("plugin")

# ---- 接口路径（均来自 USP 接口目录 V2.5，已在 manifest.interfaces 登记）----
PATH_STORAGE_QUERY = "/storagePlatform/storage/queryStorage"  # storage.query 1.12
PATH_TASK_QUERY = "/api/tasks"  # task.query 1.3
PATH_TASK_CREATE = "/api/wcs/task"  # task.create 1.1

# 库位空满状态枚举（storage.query）
OCCUPY_FULL = "FULL"
OCCUPY_EMPTY = "EMPTY"

# 在途任务状态（task.query）：处于这些状态的任务视为“占用了其 pick/drop 库位”
DEFAULT_ACTIVE_TASK_STATUSES = ("CREATED", "SCHEDULING", "PROCESSING", "PAUSED")

_LIST_KEYS = ("list", "records", "content", "items", "data", "storageList", "taskList")


def _as_list(data: Any) -> list:
    """把响应 data 规整成数组（文档里 data 为数组，这里对 dict 包装做容错）。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in _LIST_KEYS:
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _to_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "y"):
            return True
        if low in ("false", "0", "no", "n"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


class Plugin:
    """空满触发搬运业务逻辑。"""

    def __init__(self, config: dict, client: UspClient):
        self.config = config
        self.client = client

        # 起点/终点库位列表（保持配置顺序去重）
        self.source_ids: list[str] = self._uniq(config.get("source_storage_ids") or [])
        self.destination_ids: list[str] = self._uniq(config.get("destination_storage_ids") or [])

        self.max_tasks_per_cycle = max(1, int(config.get("max_tasks_per_cycle", 1) or 1))
        self.task_priority = int(config.get("task_priority", 0) or 0)
        self.task_name_prefix = str(config.get("task_name_prefix") or "TOS-TRANSFER")
        self.storage_query_page_size = int(config.get("storage_query_page_size", 100) or 100)
        self.active_task_page_size = int(config.get("active_task_page_size", 100) or 100)
        self.active_task_statuses = tuple(
            str(s) for s in (config.get("active_task_statuses") or DEFAULT_ACTIVE_TASK_STATUSES)
        )
        self.notification_url = str(config.get("notification_url") or "").strip()
        # 是否允许“同一终点被多条在途任务占用”（默认不允许，避免终点堆积）
        self.allow_multiple_tasks_per_destination = _to_bool(
            config.get("allow_multiple_tasks_per_destination"), False
        )

    # ------------------------------------------------------------------ 工具
    @staticmethod
    def _uniq(items: Iterable[Any]) -> list[str]:
        out: list[str] = []
        for item in items:
            text = str(item).strip()
            if text and text not in out:
                out.append(text)
        return out

    # ------------------------------------------------- 接口调用：库位状态查询
    def _query_storage_ids(self, occupy_state: str) -> list[str]:
        """调 storage.query 查询指定空满状态的库位 id 列表。"""
        body = {
            "page": 1,
            "size": self.storage_query_page_size,
            # 按接口目录 notes：filters 用请求示例结构（带 field）
            "filters": {"field": "occupyState", "op": "eq", "value": occupy_state},
        }
        data = self.client.request("POST", PATH_STORAGE_QUERY, json_body=body)
        ids: list[str] = []
        for item in _as_list(data):
            if not isinstance(item, dict):
                continue
            state = item.get("occupyState")
            # 防御：若服务端未按 filters 过滤，这里再按状态二次过滤
            if state is not None and str(state).strip().upper() != occupy_state:
                continue
            storage_id = item.get("id") or item.get("storageLocationId") or item.get("businessId")
            if storage_id:
                text = str(storage_id).strip()
                if text and text not in ids:
                    ids.append(text)
        return ids

    # --------------------------------------------------- 接口调用：在途任务查询
    def _query_active_tasks(self) -> list[dict]:
        """按在途状态逐个查询任务（task.query 的 status 只支持单值）。"""
        tasks: list[dict] = []
        seen: set[str] = set()
        for status in self.active_task_statuses:
            params = {"page": 1, "size": self.active_task_page_size, "status": status}
            try:
                data = self.client.request("GET", PATH_TASK_QUERY, params=params)
            except ApiError as exc:
                logger.warning("查询在途任务失败 status=%s: %s", status, exc)
                continue
            for task in _as_list(data):
                if not isinstance(task, dict):
                    continue
                task_id = str(task.get("id") or "").strip()
                if task_id and task_id in seen:
                    continue
                if task_id:
                    seen.add(task_id)
                tasks.append(task)
        return tasks

    @staticmethod
    def _task_endpoints(task: dict) -> tuple[Optional[str], Optional[str]]:
        """从任务节点列表解析 (pick 库位, drop 库位)。"""
        pick_id: Optional[str] = None
        drop_id: Optional[str] = None
        for node in task.get("taskNodeList") or []:
            if not isinstance(node, dict):
                continue
            action = str(node.get("action") or "").strip().lower()
            storage_id = node.get("storageLocationId")
            if not storage_id:
                continue
            storage_id = str(storage_id).strip()
            if action == "pick" and pick_id is None:
                pick_id = storage_id
            elif action == "drop" and drop_id is None:
                drop_id = storage_id
        return pick_id, drop_id

    def _busy_storage_ids(self) -> tuple[set[str], set[str]]:
        """返回 (被在途任务占用的起点库位集合, 被在途任务预定的终点库位集合)。"""
        busy_sources: set[str] = set()
        busy_destinations: set[str] = set()
        for task in self._query_active_tasks():
            pick_id, drop_id = self._task_endpoints(task)
            if pick_id:
                busy_sources.add(pick_id)
            if drop_id:
                busy_destinations.add(drop_id)
        return busy_sources, busy_destinations

    # ------------------------------------------------------------ 接口调用：下单
    def _build_task_payload(self, source_id: str, destination_id: str) -> dict:
        payload: dict[str, Any] = {
            "name": f"{self.task_name_prefix}-{source_id}-{destination_id}",
            "priority": self.task_priority,
            "taskNodeList": [
                {
                    "id": "1",
                    "action": "pick",
                    "storageLocationId": source_id,
                    "precondition": False,
                    "postcondition": False,
                },
                {
                    "id": "2",
                    "action": "drop",
                    "storageLocationId": destination_id,
                    "precondition": False,
                    "postcondition": False,
                },
            ],
            "extra": {
                "from": "tos-full-empty-trigger",
                "sourceStorageId": source_id,
                "destinationStorageId": destination_id,
            },
        }
        if self.notification_url:
            payload["notificationUrl"] = self.notification_url
        return payload

    def _create_transfer_task(self, source_id: str, destination_id: str) -> Optional[str]:
        data = self.client.request(
            "POST", PATH_TASK_CREATE, json_body=self._build_task_payload(source_id, destination_id)
        )
        if isinstance(data, dict):
            task_id = data.get("id")
            return str(task_id) if task_id else None
        return None

    # ------------------------------------------------------------------ 主流程
    def run_once(self) -> dict:
        summary: dict[str, Any] = {
            "created": 0,
            "task_ids": [],
            "pairs": [],
            "full_sources": [],
            "empty_destinations": [],
            "busy_sources": [],
            "busy_destinations": [],
            "skipped": [],
        }

        if not self.source_ids or not self.destination_ids:
            summary["skipped"].append("未配置起点/终点库位（source_storage_ids / destination_storage_ids）")
            logger.warning("配置缺少起点或终点库位列表，本轮跳过")
            return summary

        try:
            full_ids = self._query_storage_ids(OCCUPY_FULL)
            empty_ids = self._query_storage_ids(OCCUPY_EMPTY)
        except ApiError as exc:
            summary["error"] = str(exc)
            logger.error("查询库位空满状态失败：%s", exc)
            return summary

        full_sources = [sid for sid in self.source_ids if sid in set(full_ids)]
        empty_destinations = [sid for sid in self.destination_ids if sid in set(empty_ids)]
        summary["full_sources"] = full_sources
        summary["empty_destinations"] = empty_destinations
        logger.info("FULL 起点=%s，EMPTY 终点=%s", full_sources, empty_destinations)

        if not full_sources or not empty_destinations:
            summary["skipped"].append("无 FULL 起点或无 EMPTY 终点，无需搬运")
            return summary

        try:
            busy_sources, busy_destinations = self._busy_storage_ids()
        except ApiError as exc:
            # 查不到在途任务时宁可不做，避免重复下单
            summary["error"] = str(exc)
            logger.error("查询在途任务失败，本轮不下单：%s", exc)
            return summary

        summary["busy_sources"] = sorted(busy_sources)
        summary["busy_destinations"] = sorted(busy_destinations)

        available_sources = [sid for sid in full_sources if sid not in busy_sources]
        for sid in full_sources:
            if sid in busy_sources:
                summary["skipped"].append(f"起点 {sid} 已有在途搬运任务，跳过")

        available_destinations = [
            sid
            for sid in empty_destinations
            if self.allow_multiple_tasks_per_destination or sid not in busy_destinations
        ]

        if not available_sources:
            summary["skipped"].append("所有 FULL 起点都已有在途任务")
            return summary
        if not available_destinations:
            summary["skipped"].append("所有 EMPTY 终点都已被在途任务预定")
            return summary

        created_count = 0
        for source_id in available_sources:
            if created_count >= self.max_tasks_per_cycle:
                break
            if not available_destinations:
                break
            destination_id = available_destinations.pop(0)
            try:
                task_id = self._create_transfer_task(source_id, destination_id)
            except ApiError as exc:
                logger.error("创建搬运任务失败 %s -> %s：%s", source_id, destination_id, exc)
                summary.setdefault("errors", []).append(str(exc))
                continue
            created_count += 1
            summary["created"] = created_count
            summary["pairs"].append({"from": source_id, "to": destination_id, "task_id": task_id})
            if task_id:
                summary["task_ids"].append(task_id)
            logger.info("已创建搬运任务 pick(%s) -> drop(%s)，task_id=%s", source_id, destination_id, task_id)
            # 本轮内不再复用同一库位
            busy_sources.add(source_id)
            busy_destinations.add(destination_id)

        return summary


def run_once(config: dict) -> dict:
    """插件入口：完成一个轮询周期并返回摘要 dict。"""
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
    ap = argparse.ArgumentParser(description="TOS 空满触发搬运插件")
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

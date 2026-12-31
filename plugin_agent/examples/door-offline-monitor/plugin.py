"""自动门离线巡检插件（door-offline-monitor）

需求：定时分页查询 USP 外设门列表，筛出「已启用（enable=true）但连接状态
connectionState=OFFLINE」的门，返回离线门数量与门 id/名称列表。
本插件为**只读**巡检：只调用查询接口，不修改任何门配置。

契约：run_once(config) 完成一个轮询周期并返回摘要 dict；导入模块时不发起网络请求。
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from usp_client import ApiError, UspClient

logger = logging.getLogger("plugin")

# 接口目录登记：外设平台 / 查询外设门（GET，since_version 2.11.4，status=active）
DOOR_QUERY_PATH = "/peripheralPlatform/door/queryDoors"
HTTP_METHOD = "GET"

OFFLINE_STATE = "OFFLINE"

_TRUE_STRINGS = {"true", "1", "yes", "y", "on", "enable", "enabled"}


def _truthy(value: Any) -> bool:
    """把 enable 字段（bool / 数字 / 字符串）统一成布尔值。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_STRINGS
    return False


def _to_int(value: Any) -> Optional[int]:
    """尽力把分页字段转成 int；失败返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        try:
            return int(value.strip())
        except ValueError:  # pragma: no cover - 兜底
            return None
    return None


def _extract_page(payload: Any) -> tuple[list[dict], Optional[dict]]:
    """从接口响应 data 中解出（门列表, 分页信息）。

    兼容三种形态：
    1) data 直接是门数组（分页信息在响应信封层，拆包后拿不到）；
    2) data = {items/list/data/records/doors: [...], pagination: {...}}；
    3) 其他/异常形态 -> 空列表。
    """
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)], None
    if isinstance(payload, dict):
        pagination = payload.get("pagination")
        if not isinstance(pagination, dict):
            pagination = None
        for key in ("list", "items", "data", "records", "doors", "rows"):
            value = payload.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)], pagination
        return [], pagination
    return [], None


def _is_offline(door: dict) -> bool:
    """连接状态判定：connectionState == OFFLINE（大小写/空白不敏感）。"""
    return str(door.get("connectionState") or "").strip().upper() == OFFLINE_STATE


def _door_brief(door: dict) -> dict:
    """离线门摘要：只输出 id 与 name。"""
    return {
        "id": str(door.get("id") or "").strip(),
        "name": str(door.get("name") or "").strip(),
    }


class Plugin:
    """只读巡检插件：分页拉取外设门 -> 筛选启用且离线的门 -> 输出摘要。"""

    def __init__(self, config: dict, client: UspClient):
        self.config = config or {}
        self.client = client

    # ---------- 配置 ----------
    def _page_size(self) -> int:
        size = _to_int(self.config.get("page_size")) or 50
        return max(1, min(size, 500))

    def _max_pages(self) -> int:
        pages = _to_int(self.config.get("max_pages")) or 50
        return max(1, pages)

    # ---------- 抓取 ----------
    def _fetch_page(self, page: int, size: int) -> Any:
        """调用「查询外设门」接口拉取一页数据（只读 GET）。"""
        return self.client.request(
            HTTP_METHOD, DOOR_QUERY_PATH, params={"page": page, "size": size}
        )

    def _iter_doors(self) -> tuple[list[dict], int]:
        """分页拉取全部门，返回（去重后的门列表, 实际拉取页数）。

        终止条件优先级：接口返回的 pagination.pages/total -> 本页条数不足一页 -> max_pages 上限。
        """
        size = self._page_size()
        max_pages = self._max_pages()
        doors: list[dict] = []
        seen: set[str] = set()
        pages_fetched = 0
        total_pages: Optional[int] = None
        page = 1

        while page <= max_pages:
            payload = self._fetch_page(page, size)
            items, pagination = _extract_page(payload)
            pages_fetched += 1

            for door in items:
                door_id = str(door.get("id") or "").strip()
                if door_id:
                    if door_id in seen:
                        continue  # 翻页期间数据变动导致重复出现，按 id 去重
                    seen.add(door_id)
                doors.append(door)

            # 解析分页信息（响应信封里可能提供 pagination.pages / total）
            if pagination:
                pages = _to_int(pagination.get("pages")) or _to_int(
                    pagination.get("totalPages")
                )
                total = _to_int(pagination.get("total"))
                if pages:
                    total_pages = pages
                elif total is not None and size > 0:
                    total_pages = max(1, -(-total // size))

            if total_pages is not None:
                if page >= total_pages:
                    break
            elif not items or len(items) < size:
                # 没有分页信息时，用「本页不足一页」判断结束
                break
            page += 1

        if page > max_pages:
            logger.warning(
                "分页拉取达到 max_pages=%s 上限，可能存在未巡检的门", max_pages
            )
        return doors, pages_fetched

    # ---------- 主流程 ----------
    def run_once(self) -> dict:
        doors, pages_fetched = self._iter_doors()

        enabled_doors = [d for d in doors if _truthy(d.get("enable"))]
        offline_doors = [d for d in enabled_doors if _is_offline(d)]
        offline_briefs = sorted(
            (_door_brief(d) for d in offline_doors), key=lambda x: (x["id"], x["name"])
        )

        if offline_briefs:
            logger.warning(
                "发现 %d 个已启用但离线（connectionState=OFFLINE）的自动门: %s",
                len(offline_briefs),
                ", ".join(
                    f"{b['id']}({b['name']})" if b["name"] else b["id"]
                    for b in offline_briefs
                ),
            )
        else:
            logger.info(
                "巡检完成：共 %d 个门，其中启用 %d 个，无离线门",
                len(doors),
                len(enabled_doors),
            )

        return {
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "pages_fetched": pages_fetched,
            "door_total": len(doors),
            "enabled_total": len(enabled_doors),
            "offline_count": len(offline_briefs),
            "offline_doors": offline_briefs,
        }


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
    ap = argparse.ArgumentParser(description="自动门离线巡检插件")
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.json")),
                    help="配置文件路径（可从 config.example.json 复制）")
    ap.add_argument("--once", action="store_true", help="只运行一轮后退出")
    ap.add_argument("--cycles", type=int, default=0, help="最多运行 N 轮（0 表示常驻循环）")
    args = ap.parse_args()
    config = _load_config(args.config)
    interval = float(config.get("poll_interval_seconds", 60))
    limit = 1 if args.once else args.cycles
    count = 0
    while True:
        try:
            summary = run_once(config)
            logger.info("run_once summary=%s", summary)
        except ApiError as exc:  # 单轮失败不退出常驻循环
            logger.error("巡检失败: %s", exc)
        count += 1
        if limit and count >= limit:
            break
        time.sleep(interval)


if __name__ == "__main__":
    main()

"""__PLUGIN_NAME__（__PLUGIN_ID__）

需求：__PLUGIN_DESCRIPTION__

契约：run_once(config) 完成一个轮询周期并返回摘要 dict；导入模块时不得发起网络请求。
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

from usp_client import ApiError, UspClient

logger = logging.getLogger("plugin")


class Plugin:
    def __init__(self, config: dict, client: UspClient):
        self.config = config
        self.client = client

    def run_once(self) -> dict:
        # TODO: 按需求实现业务逻辑；只调用接口目录中登记过的接口。
        return {"created": 0}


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
    ap = argparse.ArgumentParser(description="__PLUGIN_NAME__")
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

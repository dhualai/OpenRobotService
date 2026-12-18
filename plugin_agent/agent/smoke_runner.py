"""子进程冒烟执行器：加载插件并调用 run_once(config) 指定轮数。

由 smoke.py 以子进程方式启动（隔离插件状态与超时控制）：
  python smoke_runner.py --plugin-dir <dir> --config <json> --cycles 2 --out <result.json>
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--plugin-dir", required=True)
    ap.add_argument("--config", required=True)
    ap.add_argument("--cycles", type=int, default=2)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    plugin_dir = str(Path(args.plugin_dir).resolve())
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)

    result = {"ok": False, "cycles": [], "error": None, "traceback": None}
    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        import plugin  # noqa: WPS433  (插件目录下的 plugin.py)

        run_once = getattr(plugin, "run_once", None)
        if not callable(run_once):
            raise RuntimeError("plugin.py 未暴露可调用的 run_once(config)")
        for i in range(max(1, args.cycles)):
            summary = run_once(config)
            if not isinstance(summary, dict):
                summary = {"value": summary}
            result["cycles"].append({"cycle": i + 1, "summary": summary})
        result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["traceback"] = traceback.format_exc()[-4000:]

    Path(args.out).write_text(json.dumps(result, ensure_ascii=False, default=str), encoding="utf-8")
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

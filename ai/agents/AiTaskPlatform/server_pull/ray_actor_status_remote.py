#!/usr/bin/env python3
"""Ray actor 存活查询（在目标机算法环境执行，需 ray 可导入；全程只读）。

必须用算法环境的 Python 执行，例如 /opt/conda-envs/usp-algorithm/bin/python。
不依赖 Dashboard（8265）：
  - 命名 actor 与 namespace：ray.util.list_named_actors(all_namespaces=True)，走 GCS
  - 每个命名 actor 的判活：ray.get_actor(name, namespace) + __ray_ready__.remote()，超时即判失败
  - 全量 actor 状态（含未命名 actor、死亡原因）：ray._private.state.actors()（私有接口，失败不影响其它结果）
  - 节点：ray.nodes()

不 kill、不重启、不修改任何 actor。输出单行 JSON 到 stdout。
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter


def _err(e: Exception) -> str:
    return f"{type(e).__name__}: {str(e)[:300]}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ray actor 存活查询（只读，不依赖 Dashboard）")
    ap.add_argument("--address", default="auto", help="ray 集群地址，默认 auto")
    ap.add_argument("--name", action="append", default=[],
                    help="只看名字包含该子串的命名 actor，可重复；不传则看全部命名 actor")
    ap.add_argument("--timeout", type=float, default=10.0, help="单个 actor 判活超时秒数")
    a = ap.parse_args(argv)

    out = {"ok": False, "address": a.address}
    try:
        import ray  # import-audit: allow 仅在目标机执行，使用算法环境的 Ray

        ray.init(address=a.address, ignore_reinit_error=True, logging_level="ERROR")
    except Exception as e:  # noqa: BLE001
        out["error"] = "ray_init: " + _err(e)
        print(json.dumps(out, ensure_ascii=False))
        return 1
    out["ray_version"] = ray.__version__

    try:
        out["nodes"] = [
            {"ip": n.get("NodeManagerAddress"), "alive": bool(n.get("Alive")),
             "cpu": (n.get("Resources") or {}).get("CPU")}
            for n in ray.nodes()
        ]
    except Exception as e:  # noqa: BLE001
        out["nodes_error"] = _err(e)

    # 全量 GCS actor 表：按名字归组，未命名 actor 归入 "" 组
    gcs_by_name = {}
    try:
        from ray._private import state as rstate  # import-audit: allow 目标机 Ray

        rows = []
        for aid, rec in rstate.actors().items():
            death = rec.get("DeathCause")
            row = {
                "name": rec.get("Name") or "",
                "state": rec.get("State"),
                "class": rec.get("ActorClassName"),
                "pid": rec.get("Pid"),
                "node_ip": (rec.get("Address") or {}).get("ip_address"),
                "death": str(death)[:300] if death else None,
            }
            rows.append(row)
            gcs_by_name.setdefault(row["name"], []).append(row["state"])
        out["gcs_state_count"] = dict(Counter(r["state"] for r in rows))
        out["gcs_dead"] = [r for r in rows if r["state"] != "ALIVE"][:30]
    except Exception as e:  # noqa: BLE001
        out["gcs_error"] = _err(e)

    try:
        from ray.util import list_named_actors  # import-audit: allow 目标机 Ray

        named = list_named_actors(all_namespaces=True)
    except Exception as e:  # noqa: BLE001
        out["error"] = "list_named_actors: " + _err(e)
        print(json.dumps(out, ensure_ascii=False, default=str))
        return 1

    items = []
    for x in named:
        name = x.get("name") or ""
        ns = x.get("namespace")
        if a.name and not any(f in name for f in a.name):
            continue
        row = {"name": name, "namespace": ns, "ping": None, "ping_error": None,
               "gcs_states": sorted(set(gcs_by_name.get(name, [])))}
        try:
            h = ray.get_actor(name, namespace=ns)
            ray.get(h.__ray_ready__.remote(), timeout=a.timeout)
            row["ping"] = "ok"
        except Exception as e:  # noqa: BLE001
            row["ping"] = "fail"
            row["ping_error"] = _err(e)
        items.append(row)

    out["named_actors"] = items
    out["ok"] = True
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

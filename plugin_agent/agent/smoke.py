"""插件冒烟测试：Mock USP + 子进程调用 run_once 多轮 + 断言。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .catalog import Catalog
from .mock_usp import MockUspServer

ACTIVE_STATUSES = {"CREATED", "SCHEDULING", "PROCESSING", "PAUSED"}
DEFAULT_SCENARIOS = ("auto", "full_empty_trigger", "basic")


def _plugin_interface_paths(catalog: Catalog, plugin_dir: Path) -> set[str]:
    manifest_path = plugin_dir / "manifest.json"
    if not manifest_path.is_file():
        return set()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception:
        return set()
    paths: set[str] = set()
    for item in manifest.get("interfaces") or []:
        if not isinstance(item, dict):
            continue
        entry = catalog.by_id.get(item.get("id"))
        if entry and entry.get("path"):
            paths.add(str(entry["path"]).lower().rstrip("/"))
        elif item.get("path"):
            paths.add(str(item["path"]).lower().rstrip("/"))
    return paths


def _paths_need_transfer_scenario(paths: set[str]) -> bool:
    has_storage = any(p.endswith("/storage/querystorage") for p in paths)
    has_task = bool(paths & {"/api/wcs/task", "/taskflow/usp/task"})
    return has_storage and has_task


def resolve_scenario(catalog: Catalog, scenario: str, plugin_dir: Optional[Path] = None) -> str:
    """auto：按插件声明的接口判断——同时涉及库位查询 + 创建任务才跑搬运场景，否则 basic。"""
    if scenario and scenario != "auto":
        return scenario
    if plugin_dir is not None:
        declared = _plugin_interface_paths(catalog, Path(plugin_dir))
        if declared:
            return "full_empty_trigger" if _paths_need_transfer_scenario(declared) else "basic"
    ids = set(catalog.by_id)
    paths = {str(it.get("path") or "").lower().rstrip("/") for it in catalog.interfaces}
    has_storage = bool(ids & {"storage.query", "flow.storage.query"}) or any(
        p.endswith("/storage/querystorage") for p in paths
    )
    has_task = bool(ids & {"task.create", "flow.task.create"}) or bool(
        paths & {"/api/wcs/task", "/taskflow/usp/task"}
    )
    return "full_empty_trigger" if has_storage and has_task else "basic"


def _extract_transfer(task: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pick = None
    drop = None
    for node in task.get("taskNodeList") or []:
        action = node.get("action")
        if action == "pick" and pick is None:
            pick = node.get("storageLocationId")
        elif action == "drop" and drop is None:
            drop = node.get("storageLocationId")
    if pick and drop:
        return {"pick": pick, "drop": drop}
    return None


def run_smoke(
    plugin_dir: str | Path,
    *,
    cycles: int = 2,
    scenario: str = "auto",
    config_overrides: Optional[Dict[str, Any]] = None,
    timeout: float = 60.0,
    catalog: Optional[Catalog] = None,
) -> Dict[str, Any]:
    plugin_dir = Path(plugin_dir).resolve()
    catalog = catalog or Catalog()
    requested_scenario = scenario
    scenario = resolve_scenario(catalog, scenario, plugin_dir=plugin_dir)
    checks: List[Dict[str, Any]] = []

    def add_check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    report: Dict[str, Any] = {
        "ok": False,
        "scenario": scenario,
        "scenario_requested": requested_scenario,
        "cycles_requested": cycles,
        "checks": checks,
        "requests": [],
        "requests_summary": [],
        "tasks_created": [],
        "errors": [],
        "plugin_stdout": "",
        "plugin_stderr": "",
    }

    cfg_path = plugin_dir / "config.example.json"
    if not cfg_path.exists():
        add_check("config_example_exists", False, "缺少 config.example.json")
        report["errors"].append("缺少 config.example.json")
        return report
    try:
        config = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise ValueError("config.example.json 必须是 JSON 对象")
    except Exception as exc:  # noqa: BLE001
        add_check("config_example_valid", False, str(exc))
        report["errors"].append(f"config.example.json 解析失败: {exc}")
        return report

    if config_overrides:
        config.update(config_overrides)

    with MockUspServer(scenario=scenario, catalog=catalog) as mock:
        config["usp_base_url"] = mock.base_url
        tmp_dir = Path(tempfile.mkdtemp(prefix="plugin_smoke_"))
        tmp_cfg = tmp_dir / "config.json"
        tmp_out = tmp_dir / "result.json"
        tmp_cfg.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        runner = Path(__file__).with_name("smoke_runner.py")
        try:
            proc = subprocess.run(
                [sys.executable, str(runner), "--plugin-dir", str(plugin_dir),
                 "--config", str(tmp_cfg), "--cycles", str(cycles), "--out", str(tmp_out)],
                cwd=str(plugin_dir), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
            report["plugin_stdout"] = (proc.stdout or "")[-3000:]
            report["plugin_stderr"] = (proc.stderr or "")[-3000:]
            child = json.loads(tmp_out.read_text(encoding="utf-8")) if tmp_out.exists() else None
        except subprocess.TimeoutExpired:
            child = None
            report["errors"].append(f"插件执行超时（>{timeout}s）")
            add_check("plugin_runs", False, f"执行超时（>{timeout}s）")
        except Exception as exc:  # noqa: BLE001
            child = None
            report["errors"].append(f"冒烟执行器异常: {exc}")
            add_check("plugin_runs", False, str(exc))
        finally:
            try:
                for p in (tmp_cfg, tmp_out):
                    p.unlink(missing_ok=True)
                tmp_dir.rmdir()
            except Exception:  # noqa: BLE001
                pass

        requests_log = list(mock.requests_log)
        tasks = [json.loads(json.dumps(t, ensure_ascii=False, default=str)) for t in mock.tasks]
        storage_full = {s["id"] for s in mock.state.storages if s.get("occupyState") == "FULL"}
        storage_empty = {s["id"] for s in mock.state.storages if s.get("occupyState") == "EMPTY"}

    report["requests"] = requests_log
    report["requests_summary"] = [
        f"{r['method']} {r['path']} -> HTTP {r['status']} code={r['code']}" for r in requests_log
    ]
    report["tasks_created"] = [
        {"id": t["id"], "status": t["status"], "name": t.get("name"),
         "nodes": [{"storageLocationId": n.get("storageLocationId"), "action": n.get("action")} for n in t.get("taskNodeList") or []]}
        for t in tasks
    ]

    # --- checks ---
    if child is None:
        add_check("plugin_runs", False, "子进程未产出结果")
        report["ok"] = False
        return report

    if not child.get("ok"):
        add_check("plugin_runs", False, child.get("error") or "run_once 抛出异常")
        report["errors"].append(child.get("error") or "run_once 抛出异常")
        if child.get("traceback"):
            report["plugin_stderr"] = (report["plugin_stderr"] + "\n" + child["traceback"])[-4000:]
    else:
        add_check("plugin_runs", True, f"{len(child.get('cycles', []))} 轮 run_once 正常返回")
        report["cycle_summaries"] = [c.get("summary") for c in child.get("cycles", [])]

    bad_status = [r for r in requests_log if int(r.get("status") or 0) != 200]
    bad_code = [r for r in requests_log if str(r.get("code")) != "0"]
    add_check("documented_endpoints_only", not bad_status,
              "存在未登记接口或方法错误: " + ", ".join(f"{r['method']} {r['path']} ({r['status']})" for r in bad_status[:5])
              if bad_status else "全部请求都命中接口目录")
    add_check("usp_calls_succeeded", not bad_code,
              "存在失败调用: " + ", ".join(f"{r['method']} {r['path']} code={r['code']}" for r in bad_code[:5])
              if bad_code else "USP 返回码均为 0")

    # 重复在途任务：同一 (pick, drop) 组合出现多次
    pairs: Dict[tuple, List[str]] = {}
    for t in tasks:
        if str(t.get("status")) in ACTIVE_STATUSES:
            tr = _extract_transfer(t)
            if tr:
                pairs.setdefault((tr["pick"], tr["drop"]), []).append(str(t["id"]))
    dup = {f"{k[0]}->{k[1]}": v for k, v in pairs.items() if len(v) > 1}
    add_check("no_duplicate_active_tasks", not dup,
              f"重复在途搬运任务: {dup}" if dup else "无重复在途搬运任务")

    if scenario == "full_empty_trigger":
        add_check("exactly_one_task_created", len(tasks) == 1,
                  f"连续 {cycles} 轮（库位状态不变）期望恰好创建 1 条任务，实际 {len(tasks)} 条"
                  + (f"（{report['tasks_created']}）" if len(tasks) != 1 else ""))
        valid = True
        detail = ""
        if len(tasks) == 1:
            tr = _extract_transfer(tasks[0])
            if not tr:
                valid, detail = False, "任务缺少 pick/drop 节点"
            elif tr["pick"] not in storage_full or tr["drop"] not in storage_empty:
                valid, detail = False, f"任务需从 FULL 库位 pick、到 EMPTY 库位 drop；实际 {tr}"
            else:
                detail = f"pick={tr['pick']}(FULL) -> drop={tr['drop']}(EMPTY)"
        else:
            valid, detail = False, "任务数量不为 1，无法判定搬运合法性"
        add_check("valid_transfer_task", valid, detail)

    report["ok"] = all(c["ok"] for c in checks)
    if not report["ok"]:
        report["errors"].extend(c["detail"] for c in checks if not c["ok"] and c["detail"])
    return report

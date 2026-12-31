"""插件打包：zip + delivery_report.json。"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .workspace import Workspace


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def package_plugin(
    workspace: Workspace,
    *,
    requirement: str,
    skill_version: str,
    model: str,
    validation: Dict[str, Any],
    smoke: Dict[str, Any],
    verification: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    manifest = json.loads((workspace.root / "manifest.json").read_text(encoding="utf-8"))
    plugin_id = manifest["id"]
    version = manifest["version"]
    dist_dir = workspace.root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / f"{plugin_id}-{version}.zip"

    rel_files = workspace.list_files()
    file_infos: List[Dict[str, Any]] = []
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in rel_files:
            full = workspace.root / rel
            zf.write(full, arcname=f"{plugin_id}/{rel}")
            file_infos.append({"path": rel, "bytes": full.stat().st_size, "sha256": _sha256_file(full)})

    report: Dict[str, Any] = {
        "plugin_id": plugin_id,
        "name": manifest.get("name"),
        "version": version,
        "type": manifest.get("type"),
        "description": manifest.get("description"),
        "requirement": requirement,
        "skill_version": skill_version,
        "usp_version": manifest.get("usp_compat", {}).get("usp_version"),
        "min_usp_version": manifest.get("usp_compat", {}).get("min_usp_version"),
        "catalog_version": manifest.get("usp_compat", {}).get("catalog_version"),
        "model": model,
        "interfaces": manifest.get("interfaces", []),
        "files": file_infos,
        "validation": {
            "ok": bool(validation.get("ok")),
            "checks": validation.get("checks", []),
            "errors": validation.get("errors", []),
            "warnings": validation.get("warnings", []),
        },
        "smoke": {
            "ok": bool(smoke.get("ok")),
            "scenario": smoke.get("scenario"),
            "cycles_requested": smoke.get("cycles_requested"),
            "checks": smoke.get("checks", []),
            "tasks_created": smoke.get("tasks_created", []),
            "requests_summary": smoke.get("requests_summary", []),
        },
        "verification_env": verification or {},
        "package": {
            "path": str(zip_path.relative_to(workspace.root)).replace("\\", "/"),
            "filename": zip_path.name,
            "bytes": zip_path.stat().st_size,
            "sha256": _sha256_file(zip_path),
        },
        "generated_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }
    report_path = dist_dir / "delivery_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report["delivery_report_path"] = str(report_path.relative_to(workspace.root)).replace("\\", "/")
    return report

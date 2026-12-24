"""USP 业务关系共用入口。默认只探测本地导出文件，允许单独指定旧版输入。"""
import os
from pathlib import Path


def knowledge_path(legacy_env: str) -> Path | None:
    configured = os.getenv("USP_KNOWLEDGE_FILE") or os.getenv(legacy_env)
    if configured:
        return Path(configured)
    folder = Path(__file__).resolve().parents[2] / ".local/usp-relations"
    catalog = folder / "catalog.json"
    if catalog.is_file():
        return catalog
    if legacy_env == "USP_INVESTIGATION_FILE":
        return folder / "investigation.json"
    return None

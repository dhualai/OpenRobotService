"""代码工具调用/输出拦截的内部审计日志（JSONL，落 CODE_INTEL cache 目录）。"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict

from ai.core.logging import get_logger

from .settings import audit_log_path

logger = get_logger("CODE_INTEL")
_AUDIT_LOCK = threading.Lock()


def query_digest(query: str) -> str:
    return hashlib.sha256(str(query or "").encode("utf-8")).hexdigest()[:16]


def write_audit(entry: Dict[str, Any]) -> None:
    """追加一条审计记录；失败静默（审计不能影响主链路）。"""
    try:
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            **{k: v for k, v in (entry or {}).items() if v is not None},
        }
        line = json.dumps(rec, ensure_ascii=False, default=str)
        path = audit_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with _AUDIT_LOCK:
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as exc:  # noqa: BLE001
        try:
            logger.warning(f"[code_intel] 审计日志写入失败: {exc}")
        except Exception:  # noqa: BLE001
            pass

"""代码智识模块配置（环境变量 + 路径约定）。

路径约定（服务器）：
  CODE_INTEL_HOME 默认 /data/apps/openrobot-code-mirror（存在时使用）；
  下面分 repos/（git 镜像）、manifest/release_manifest.json、index/facts_index.json、
  cache/、cache/audit.jsonl。
测试/本地通过 CODE_INTEL_HOME / CODE_INTEL_MANIFEST / CODE_INTEL_REPOS_DIR 覆盖。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def _env_float(key: str, default: float, lo: float, hi: float) -> float:
    raw = os.getenv(key, "")
    if not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        return default
    return max(lo, min(hi, val))


def _env_int(key: str, default: int, lo: int, hi: int) -> int:
    raw = os.getenv(key, "")
    if not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(lo, min(hi, val))


def code_intel_enabled() -> bool:
    """代码工具总开关（默认开；是否实际暴露还取决于 manifest/镜像是否就绪）。"""
    return os.getenv("AI_CODE_INTEL_ENABLED", "1").strip().lower() in (
        "1", "true", "yes", "on",
    )


def code_intel_home() -> Path:
    raw = os.getenv("CODE_INTEL_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    default_server = Path("/data/apps/openrobot-code-mirror")
    if default_server.exists():
        return default_server
    # 本地/其他环境回退：用户主目录隐藏目录（不污染仓库；正式环境请用 CODE_INTEL_HOME）
    return Path.home() / ".openrobot-code-intel"


def repos_dir() -> Path:
    raw = os.getenv("CODE_INTEL_REPOS_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    home = code_intel_home()
    sub = home / "repos"
    return sub if sub.is_dir() else home


def manifest_path() -> Path:
    raw = os.getenv("CODE_INTEL_MANIFEST", "").strip()
    if raw:
        return Path(raw).expanduser()
    home = code_intel_home()
    candidates = [
        home / "manifest" / "release_manifest.json",
        home / "release_manifest.json",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def report_path() -> Path:
    raw = os.getenv("CODE_INTEL_REPORT", "").strip()
    if raw:
        return Path(raw).expanduser()
    return code_intel_home() / "manifest" / "release_report.json"


def facts_index_path() -> Path:
    raw = os.getenv("CODE_INTEL_FACTS_INDEX", "").strip()
    if raw:
        return Path(raw).expanduser()
    return code_intel_home() / "index" / "facts_index.json"


def cache_dir() -> Path:
    raw = os.getenv("CODE_INTEL_CACHE_DIR", "").strip()
    if raw:
        return Path(raw).expanduser()
    return code_intel_home() / "cache"


def audit_log_path() -> Path:
    raw = os.getenv("CODE_INTEL_AUDIT_LOG", "").strip()
    if raw:
        return Path(raw).expanduser()
    return cache_dir() / "audit.jsonl"


def tool_timeout_s() -> float:
    return _env_float("CODE_INTEL_TOOL_TIMEOUT_S", 4.0, 0.5, 15.0)


def budget_seconds() -> float:
    return _env_float("CODE_INTEL_BUDGET_SECONDS", 9.0, 2.0, 30.0)


def max_code_calls() -> int:
    return _env_int("CODE_INTEL_MAX_CODE_CALLS", 2, 1, 8)


def max_fact_calls() -> int:
    return _env_int("CODE_INTEL_MAX_FACT_CALLS", 4, 1, 12)


def max_diff_calls() -> int:
    return _env_int("CODE_INTEL_MAX_DIFF_CALLS", 1, 1, 4)


def cache_ttl_s() -> float:
    return _env_float("CODE_INTEL_CACHE_TTL_S", 300.0, 1.0, 86400.0)


def max_search_results() -> int:
    return _env_int("CODE_INTEL_MAX_SEARCH_RESULTS", 5, 1, 10)


def max_fact_results() -> int:
    return _env_int("CODE_INTEL_MAX_FACT_RESULTS", 12, 1, 30)


def max_diff_results() -> int:
    return _env_int("CODE_INTEL_MAX_DIFF_RESULTS", 6, 1, 12)

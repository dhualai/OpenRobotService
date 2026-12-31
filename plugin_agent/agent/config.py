"""路径与 LLM 配置（从仓库 ai/.env 或环境变量读取，不打印密钥）。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

AGENT_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = AGENT_ROOT.parent
AI_ENV_PATH = (REPO_ROOT if __package__ == "ai.plugin_agent.agent" else REPO_ROOT / "ai") / ".env"
SKILL_DIR = AGENT_ROOT / "skill"
TEMPLATE_DIR = AGENT_ROOT / "templates" / "PluginTemplate"
CATALOG_DIR = AGENT_ROOT / "catalog"
CATALOG_PATH = CATALOG_DIR / "usp_interface_catalog.json"
CATALOG_VERSIONS_DIR = CATALOG_DIR / "versions"
EXAMPLES_DIR = AGENT_ROOT / "examples"
RUNS_DIR = AGENT_ROOT / "runs"


def default_usp_version() -> str:
    """默认 USP 版本：环境变量 PLUGIN_AGENT_USP_VERSION 优先，否则取 catalog/versions 下最新快照。"""
    env = (os.getenv("PLUGIN_AGENT_USP_VERSION") or "").strip()
    if env:
        return env
    from .catalog_store import latest_version
    return latest_version(CATALOG_VERSIONS_DIR) or ""


def skill_version() -> str:
    return (SKILL_DIR / "VERSION").read_text(encoding="utf-8").strip()


def _read_env_file(path: Path) -> Dict[str, str]:
    env: Dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


@dataclass
class LLMSettings:
    api_key: str
    base_url: str
    model: str
    timeout: float = 120.0
    max_tokens: int = 8000
    temperature: float = 0.2

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)


def load_llm_settings() -> LLMSettings:
    """优先级：进程环境变量 > 仓库 ai/.env > 默认。"""
    file_env = _read_env_file(AI_ENV_PATH)

    def get(key: str, default: str = "") -> str:
        return os.environ.get(key) or file_env.get(key) or default

    api_key = get("PLUGIN_AGENT_LLM_API_KEY") or get("DEEPSEEK_API_KEY")
    base_url = (get("PLUGIN_AGENT_LLM_BASE_URL") or get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = get("PLUGIN_AGENT_LLM_MODEL") or get("DEEPSEEK_MODEL") or "deepseek-chat"
    try:
        timeout = float(get("PLUGIN_AGENT_LLM_TIMEOUT", "120"))
    except ValueError:
        timeout = 120.0
    return LLMSettings(api_key=api_key, base_url=base_url, model=model, timeout=timeout)

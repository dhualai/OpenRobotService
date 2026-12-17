"""配置加载器：统一加载 assigner/config/config.yaml 下的派单配置

配置项与消费方对应关系（与 config.yaml 头部注释保持一致）：
- history_recall       → dual_tree 历史相似工单召回
- vague_strong_signals → Step 模糊强信号（命中直接走 Step7）
- archive_reviewers    → archive_review/（提交归档报告时的审核人名单）
- dual_tree            → dual_tree/adapter.py（双树派单主链）
"""

from pathlib import Path
from typing import Any, Dict

try:
    import yaml
    def _load_yaml(path):
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
except ImportError:
    raise RuntimeError("PyYAML 是必要依赖，请安装: pip install pyyaml")


# 双树第三路：历史相似工单。
#   enabled：总开关
#   min_score：相似工单聚到人之后的分数门槛，低于它的人不进候选池
#   top_n：最多把几个「树没命中、只有历史命中」的人补进候选池
#   show_hits：给裁决 LLM 看几条相似旧单（标题 + 当时谁处理）
DUAL_TREE_HISTORY_DEFAULTS: Dict[str, Any] = {
    "enabled": True,
    "min_score": 0.5,
    "top_n": 3,
    "show_hits": 3,
}

# 双树性能参数：
#   llm_cache：temperature=0 的 LLM 调用按提示词全文缓存
#   llm_cache_ttl_seconds / llm_cache_max_entries：缓存时效与容量
#   parallel_domains：多个领域、以及同一领域内「叶子权重」与「选部门」并行调用 LLM
DUAL_TREE_PERF_DEFAULTS: Dict[str, Any] = {
    "llm_cache": True,
    "llm_cache_ttl_seconds": 3600,
    "llm_cache_max_entries": 512,
    "parallel_domains": True,
    "merge_judge_weigh": True,
}

_OVERRIDE_FILE = Path(__file__).parent / "config" / "runtime_overrides.yaml"
_CONFIG_YAML = Path(__file__).parent / "config" / "config.yaml"

# 归档审核人配置已迁到 archive_review.store；此处 re-export 保持旧 import 兼容
from ai.agents.AiDiagnosisPlatform.assigner.archive_review.store import (  # noqa: E402
    effective_archive_reviewers,
    invalidate_archive_reviewers_cache,
    normalize_archive_reviewers,
    save_archive_reviewers_overrides,
)


def load_runtime_overrides() -> dict:
    if not _OVERRIDE_FILE.exists():
        return {}
    try:
        data = _load_yaml(_OVERRIDE_FILE) or {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


class AssignerConfig:
    """派单配置对象：从 config/config.yaml 一次性加载全部派单参数。"""

    _CONFIG_DIR = Path(__file__).parent / "config"

    def __init__(self):
        self.preferred_assignee_enabled: bool = True
        self.preferred_assignee_force_keep: bool = True
        self.project_manager_id: str = ""
        self.project_manager_name: str = ""
        self.history_recall: Dict[str, Any] = {}
        self.vague_strong_signals: Dict[str, Any] = {"enabled": True}
        self.archive_reviewers: Dict[str, Any] = {"domains": {}, "on_empty": "fail"}
        self.dual_tree_history: Dict[str, Any] = dict(DUAL_TREE_HISTORY_DEFAULTS)
        self.dual_tree_perf: Dict[str, Any] = dict(DUAL_TREE_PERF_DEFAULTS)
        self._load_all()

    def _load_all(self):
        config = _load_yaml(self._CONFIG_DIR / "config.yaml") or {}
        self.preferred_assignee_enabled = bool(config.get("preferred_assignee_enabled", True))
        self.preferred_assignee_force_keep = bool(config.get("preferred_assignee_force_keep", True))
        self.project_manager_id = (config.get("project_manager_id") or "").strip()
        self.project_manager_name = (config.get("project_manager_name") or "").strip()
        self.history_recall = config.get("history_recall", {}) or {}
        self._merge_runtime_overrides()
        raw_vague = config.get("vague_strong_signals") or {}
        self.vague_strong_signals = {
            "enabled": bool(raw_vague.get("enabled", True)),
        }
        raw_ar = config.get("archive_reviewers") or {}
        if isinstance(raw_ar, dict):
            self.archive_reviewers = raw_ar
        else:
            self.archive_reviewers = {"domains": {}, "on_empty": "fail"}
        raw_dt = config.get("dual_tree") or {}
        history_cfg = dict(DUAL_TREE_HISTORY_DEFAULTS)
        raw_hist = raw_dt.get("history") if isinstance(raw_dt, dict) else None
        if isinstance(raw_hist, dict):
            history_cfg.update({k: v for k, v in raw_hist.items() if k in DUAL_TREE_HISTORY_DEFAULTS})
        self.dual_tree_history = history_cfg
        perf_cfg = dict(DUAL_TREE_PERF_DEFAULTS)
        raw_perf = raw_dt.get("perf") if isinstance(raw_dt, dict) else None
        if isinstance(raw_perf, dict):
            perf_cfg.update({k: v for k, v in raw_perf.items() if k in DUAL_TREE_PERF_DEFAULTS})
        self.dual_tree_perf = perf_cfg

    def _merge_runtime_overrides(self):
        """开发者模式改过的归档审核人盖在 yaml 默认值上。"""
        extra = load_runtime_overrides()
        if not isinstance(extra, dict):
            return
        ar = extra.get("archive_reviewers")
        if isinstance(ar, dict) and ar:
            self.archive_reviewers = {
                "domains": dict(ar.get("domains") or {}),
                "on_empty": str(ar.get("on_empty") or "fail"),
            }

    def reload(self):
        """重新加载配置（配置热更新入口，配合派单缓存失效使用）。"""
        self._load_all()

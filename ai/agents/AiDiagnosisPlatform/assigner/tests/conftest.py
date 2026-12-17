"""把仓库根和 backend 加入 sys.path，便于直接跑 assigner 分步单测。"""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_root = Path(__file__).resolve().parents[5]
_backend = _root / "backend"
for p in (str(_root), str(_backend)):
    if p not in sys.path:
        sys.path.insert(0, p)

# backend 的 app.core.database 在导入期就执行 Base.metadata.create_all(bind=engine)，
# 无 MySQL 的环境会直接抛 OperationalError，导致整个目录在收集阶段中断。
# 分步单测的数据访问均已在用例内 patch，不依赖真实库，故在隔离窗口内完成该模块导入。
import sqlalchemy.schema  # noqa: E402

# 桩打在 MetaData 层：app 包初始化链里任何一处 create_all 都会被拦下
with patch.object(sqlalchemy.schema.MetaData, "create_all"):
    import app.core.database  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _dual_tree_history_off_by_default(monkeypatch):
    """双树第三路（历史相似工单）会调向量检索，单测默认关掉，避免连外部服务。

    需要历史召回的用例在用例内再 monkeypatch `adapter._recall_history` 覆盖即可。
    """
    async def _empty(ticket, config=None):
        return {}, []

    monkeypatch.setattr(
        "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter._recall_history", _empty
    )


@pytest.fixture(autouse=True)
def _clear_dual_tree_llm_cache():
    """LLM 调用缓存是进程级的，用例之间不能互相串结果。"""
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.llm_cache import LLM_CACHE

    LLM_CACHE.clear()
    LLM_CACHE.configure(enabled=True, ttl_seconds=3600, max_entries=512)
    yield
    LLM_CACHE.clear()

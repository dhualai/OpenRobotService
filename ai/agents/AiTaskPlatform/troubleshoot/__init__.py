"""排查框架（第一版：调度领域）。

对外只暴露两件事：
  - build_investigation_context：按工单性质、问题领域、项目基线和证据条件组装前置块；
  - KIND_FEATURE / KIND_FAULT 等常量，供入口按性质裁剪能力。

设计见 需求方案/TaskAgent排查框架与评价机制.md。
"""

from ai.agents.AiTaskPlatform.troubleshoot.context import (
    InvestigationContext,
    build_investigation_context,
    build_investigation_for_context,
)
from ai.agents.AiTaskPlatform.troubleshoot.resolver import (
    KIND_FAULT,
    KIND_FEATURE,
    KIND_QUESTION,
    KIND_UNKNOWN,
)

__all__ = [
    "InvestigationContext",
    "build_investigation_context",
    "build_investigation_for_context",
    "KIND_FAULT",
    "KIND_FEATURE",
    "KIND_QUESTION",
    "KIND_UNKNOWN",
]

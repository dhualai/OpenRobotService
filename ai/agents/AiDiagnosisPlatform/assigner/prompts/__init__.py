"""派单 Prompt 唯一出口。审视清单见同目录 README.md。"""

from ai.agents.AiDiagnosisPlatform.assigner.prompts.shared import (
    engineer_brief_lines,
    ticket_fields_block,
)
from ai.agents.AiDiagnosisPlatform.assigner.prompts.step0 import (
    build_collision,
    build_weak,
)

__all__ = [
    "ticket_fields_block",
    "engineer_brief_lines",
    "build_weak",
    "build_collision",
]

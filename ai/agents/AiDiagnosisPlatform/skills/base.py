"""摇人吧诊断 Agent 的本地 Skill 基础协议。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class SkillError(Exception):
    """可向用户直接展示的 Skill 执行错误。"""


@dataclass
class SkillContext:
    session_id: str
    username: str
    query: str
    attachments: list[dict[str, Any]] = field(default_factory=list)
    # 规划器调用时传入的工具参数（如版本查询的 query/version/kind）。
    # 显式选择器与无参技能为空 dict。
    tool_args: dict[str, Any] = field(default_factory=dict)


@dataclass
class Artifact:
    id: str
    name: str
    content_type: str
    size: int
    sha256: str
    skill: str
    source_sha256: str = ""
    object_path: str = field(default="", repr=False)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_public(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "content_type": self.content_type,
            "size": self.size,
            "sha256": self.sha256,
            "skill": self.skill,
        }
        if self.source_sha256:
            data["source_sha256"] = self.source_sha256
        data.update(self.metadata)
        return data


@dataclass
class SkillResult:
    message: str
    artifacts: list[Artifact] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


class Skill:
    name: str = ""
    description: str = ""
    priority: int = 100
    # 执行期间前端过程提示文案（规划器选中后由 pipeline 以 SSE status 下发）
    status_label: str = "调用工具中…"

    def available(self, context: SkillContext) -> bool:
        """当前上下文是否具备调用前置条件（如已上传可转换的附件）。

        只判断"能不能用"，不判断"该不该用"——意图由 LLM 规划器决定。
        """
        return True

    def planner_tool_schema(self) -> dict[str, Any] | None:
        """给 LLM 规划器的工具说明书；返回 None 表示不暴露给规划器。"""
        return None

    async def run(self, context: SkillContext) -> SkillResult:
        raise NotImplementedError

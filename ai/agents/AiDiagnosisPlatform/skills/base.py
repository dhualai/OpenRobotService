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

    def matches(self, context: SkillContext) -> bool:
        return False

    async def run(self, context: SkillContext) -> SkillResult:
        raise NotImplementedError

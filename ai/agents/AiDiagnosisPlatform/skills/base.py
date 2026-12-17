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
    # 显式 Skill 调用（选择器）传入；自然语言/规划器触发保持为空。
    skill_id: str = ""
    # 用户明确要使用的附件路径；必须仍能在服务端保存的 attachments 中找到。
    attachment_object_path: str = ""
    # selector=前端能力选择器；planner=LLM 规划器触发。用于调用来源统计。
    invocation_source: str = "planner"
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


@dataclass(frozen=True)
class SkillManifest:
    """前端 Skill 选择器可展示/调用的公开能力描述。"""

    id: str
    title: str
    description: str
    scene: str
    icon: str
    enabled: bool
    requires_attachment: bool
    accepted_extensions: tuple[str, ...]
    max_file_size: int
    prompt_example: str
    version: str = "1"

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "scene": self.scene,
            "icon": self.icon,
            "enabled": self.enabled,
            "requires_attachment": self.requires_attachment,
            "accepted_extensions": list(self.accepted_extensions),
            "max_file_size": self.max_file_size,
            "prompt_example": self.prompt_example,
            "version": self.version,
        }


class Skill:
    name: str = ""
    title: str = ""
    description: str = ""
    priority: int = 100
    # 执行期间前端过程提示文案（规划器选中后由 pipeline 以 SSE status 下发）
    status_label: str = "调用工具中…"
    # Skill 选择器展示字段；具体能力在子类中覆盖。
    scene: str = "call"
    icon: str = "sparkles"
    enabled: bool = True
    requires_attachment: bool = False
    accepted_extensions: tuple[str, ...] = ()
    max_file_size: int = 10 * 1024 * 1024
    prompt_example: str = ""
    version: str = "1"
    # True = 查询型技能：结果作为资料交给主回复 LLM，不直接短路成最终回答；
    # False = 转换型技能：直接返回技能结果/产物（如地图转换）。
    augment_only: bool = False

    def available(self, context: SkillContext) -> bool:
        """当前上下文是否具备调用前置条件（如已上传可转换的附件）。

        只判断"能不能用"，不判断"该不该用"——自然语言意图由 LLM 规划器决定。
        """
        return True

    def planner_tool_schema(self) -> dict[str, Any] | None:
        """给 LLM 规划器的工具说明书；返回 None 表示不暴露给规划器。"""
        return None

    def manifest(self) -> SkillManifest:
        return SkillManifest(
            id=self.name,
            title=self.title or self.name,
            description=self.description,
            scene=self.scene,
            icon=self.icon,
            enabled=self.enabled,
            requires_attachment=self.requires_attachment,
            accepted_extensions=self.accepted_extensions,
            max_file_size=self.max_file_size,
            prompt_example=self.prompt_example,
            version=self.version,
        )

    def is_available(self, context: SkillContext) -> bool:
        """显式调用时仍然必须满足前置条件；预留给按用户/场景限流的子类。"""
        return self.enabled and self.available(context)

    async def run(self, context: SkillContext) -> SkillResult:
        raise NotImplementedError

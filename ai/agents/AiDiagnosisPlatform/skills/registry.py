"""摇人吧诊断 Agent 的轻量 Skill 注册与分发器。"""
from __future__ import annotations

from .base import Skill, SkillContext, SkillError, SkillResult


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: list[Skill] = []

    def register(self, skill: Skill) -> None:
        if not skill.name:
            raise ValueError("Skill name is required")
        if any(item.name == skill.name for item in self._skills):
            raise ValueError(f"Skill already registered: {skill.name}")
        self._skills.append(skill)
        self._skills.sort(key=lambda item: item.priority)

    def get(self, name: str) -> Skill | None:
        return next((item for item in self._skills if item.name == name), None)

    def list_public(self) -> list[dict[str, str]]:
        return [
            {"name": item.name, "description": item.description}
            for item in self._skills
        ]

    def list_manifests(self, scene: str = "", enabled_only: bool = True) -> list[dict]:
        """输出前端能力列表；只暴露展示/调用引导所需字段。"""
        manifests = []
        for skill in self._skills:
            manifest = skill.manifest()
            if scene and manifest.scene != scene:
                continue
            if enabled_only and not manifest.enabled:
                continue
            manifests.append(manifest.to_public())
        return manifests

    async def dispatch(self, context: SkillContext) -> SkillResult | None:
        for skill in self._skills:
            if skill.matches(context):
                return await skill.run(context)
        return None

    async def dispatch_explicit(self, context: SkillContext) -> SkillResult:
        """按前端选择器传入的 skill_id 显式调度，不依赖关键词匹配。"""
        skill_id = (context.skill_id or "").strip()
        if not skill_id:
            raise SkillError("未选择 Skill")
        skill = self.get(skill_id)
        if not skill:
            raise SkillError("Skill 不存在或已下线")
        if not skill.is_available(context):
            raise SkillError("该 Skill 当前不可用")
        return await skill.run(context)

"""摇人吧诊断 Agent 的轻量 Skill 注册与分发器。"""
from __future__ import annotations

from .base import Skill, SkillContext, SkillResult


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

    async def dispatch(self, context: SkillContext) -> SkillResult | None:
        for skill in self._skills:
            if skill.matches(context):
                return await skill.run(context)
        return None

"""摇人吧诊断 Agent 的轻量 Skill 注册表。

1204 起触发方式改为「LLM 规划器决定」：注册表只按当前上下文导出可用技能的
工具说明书（planner_tools），由 pipeline 的 plan-execute 规划器选择调用；
不再做关键词/规则匹配（项目原则：判断全交大模型）。
"""
from __future__ import annotations

from typing import Any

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

    def names(self) -> set[str]:
        return {item.name for item in self._skills}

    def list_public(self) -> list[dict[str, str]]:
        return [
            {"name": item.name, "description": item.description}
            for item in self._skills
        ]

    def planner_tools(self, context: SkillContext) -> list[dict[str, Any]]:
        """导出当前上下文可用的技能工具说明书（给 LLM 规划器）。

        只有 available(context) 为真（前置条件满足）的技能才会暴露，
        减少无关工具对规划器的干扰与 token 消耗。
        """
        tools: list[dict[str, Any]] = []
        for skill in self._skills:
            if not skill.available(context):
                continue
            schema = skill.planner_tool_schema()
            if schema:
                tools.append(schema)
        return tools

    async def run(self, name: str, context: SkillContext) -> SkillResult | None:
        skill = self.get(name)
        if skill is None:
            return None
        return await skill.run(context)

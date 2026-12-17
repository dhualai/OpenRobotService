"""摇人吧诊断 Agent 的轻量 Skill 注册表。

1204 起自然语言触发改为「LLM 规划器决定」：注册表只按当前上下文导出可用技能的
工具说明书（planner_tools），由 pipeline 的 plan-execute 规划器选择调用。
1323 补充前端 Skill 选择器：显式 skill_id 可直接调度，但仍必须满足 available 前置条件。
"""
from __future__ import annotations

from typing import Any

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

    def names(self) -> set[str]:
        return {item.name for item in self._skills}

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

    async def dispatch_explicit(self, context: SkillContext) -> SkillResult:
        """按前端选择器传入的 skill_id 显式调度，不依赖 LLM/关键词匹配。"""
        skill_id = (context.skill_id or "").strip()
        if not skill_id:
            raise SkillError("未选择 Skill")
        skill = self.get(skill_id)
        if not skill:
            raise SkillError("Skill 不存在或已下线")
        if not skill.is_available(context):
            raise SkillError("该 Skill 当前不可用，请先满足其前置条件")
        return await skill.run(context)

    async def run(self, name: str, context: SkillContext) -> SkillResult | None:
        """规划器选中技能后由 pipeline 调用；不改变自然语言触发架构。"""
        skill = self.get(name)
        if skill is None:
            return None
        return await skill.run(context)

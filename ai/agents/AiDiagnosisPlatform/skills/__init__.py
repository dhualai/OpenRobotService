"""摇人吧诊断 Agent 本地 Skills。"""
from .base import Artifact, Skill, SkillContext, SkillError, SkillResult
from .registry import SkillRegistry
from .usp_to_keti_landmark import UspToKetiLandmarkSkill

skill_registry = SkillRegistry()
skill_registry.register(UspToKetiLandmarkSkill())

__all__ = [
    "Artifact",
    "Skill",
    "SkillContext",
    "SkillError",
    "SkillResult",
    "SkillRegistry",
    "UspToKetiLandmarkSkill",
    "skill_registry",
]

"""摇人吧诊断 Agent 本地 Skills。"""
from .base import Artifact, Skill, SkillContext, SkillError, SkillResult
from .registry import SkillRegistry
from .usp_to_keti_landmark import UspToKetiLandmarkSkill
from .usp_version_lookup import UspVersionLookupSkill

skill_registry = SkillRegistry()
skill_registry.register(UspToKetiLandmarkSkill())
skill_registry.register(UspVersionLookupSkill())

__all__ = [
    "Artifact",
    "Skill",
    "SkillContext",
    "SkillError",
    "SkillResult",
    "SkillRegistry",
    "UspToKetiLandmarkSkill",
    "UspVersionLookupSkill",
    "skill_registry",
]

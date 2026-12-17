"""三路打分：技能、组织、历史相似。分差大则直接定人，接近则交给 Agent 二选一。"""
from __future__ import annotations

from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import PersonHit

HISTORY_ONLY_CAP = 0.55
CLEAR_MARGIN = 0.12


def fuse_score(person: PersonHit) -> float:
    skill = 1.0 if "技能" in person.sides else 0.0
    org = 1.0 if "组织" in person.sides else 0.0
    history = max(0.0, min(1.0, float(person.history_score or 0.0)))
    if not skill and not org:
        return min(HISTORY_ONLY_CAP, history)
    score = 0.5 * skill + 0.3 * org + 0.2 * history
    if skill and org:
        score = min(1.0, score + 0.1)
    return round(score, 4)


def rank_people(people: list[PersonHit]) -> list[tuple[PersonHit, float]]:
    ranked = [(person, fuse_score(person)) for person in people]
    ranked.sort(key=lambda item: item[1], reverse=True)
    return ranked


def needs_tie_break(ranked: list[tuple[PersonHit, float]]) -> bool:
    if len(ranked) < 2:
        return False
    return ranked[0][1] - ranked[1][1] < CLEAR_MARGIN

"""技能反哺与三路打分。"""

from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import PersonHit
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import Catalog, SkillLeaf
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.fusion import fuse_score, needs_tie_break, rank_people
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.skill_learning import (
    SkillGapStore,
    SkillProposal,
    apply_skill_proposals,
    nearest_leaf,
    parse_skill_proposals,
)


def _leaf(name="科钛适配", keywords=None):
    return SkillLeaf(
        id="s1",
        product="调度",
        iface="适配层",
        name=name,
        keywords=list(keywords or ["科钛"]),
        anchor="",
        engineer_ids=["u1"],
        domain="调度系统",
    )


def test_alias_merges_into_existing_leaf(tmp_path):
    leaf = _leaf()
    catalog = Catalog(leaves=[leaf])
    outcome = apply_skill_proposals(
        [SkillProposal(name="科泰车适配", domain="调度系统", evidence="科泰车取货报错")],
        catalog,
        SkillGapStore(tmp_path / "gaps.json"),
        ticket_id="t1",
        assignee_id="u1",
    )
    assert nearest_leaf("科泰车适配", [leaf]) is leaf
    assert "科泰车适配" in leaf.keywords
    assert outcome.aliases == ["科钛适配"]
    assert outcome.opened == []


def test_new_skill_stays_gap_until_repeated(tmp_path):
    catalog = Catalog(leaves=[_leaf()])
    store = SkillGapStore(tmp_path / "gaps.json")
    proposal = SkillProposal(name="充电桩对接", domain="调度系统", evidence="对不上充电桩")
    first = apply_skill_proposals([proposal], catalog, store, ticket_id="t1", assignee_id="u1", promote_at=3)
    assert first.opened == ["充电桩对接"]
    assert first.promoted == []
    assert not any(leaf.name == "充电桩对接" for leaf in catalog.leaves)
    apply_skill_proposals([proposal], catalog, store, ticket_id="t2", assignee_id="u1", promote_at=3)
    third = apply_skill_proposals([proposal], catalog, store, ticket_id="t3", assignee_id="u1", promote_at=3)
    assert third.promoted
    assert third.promoted[0].engineer_ids == []
    assert any(leaf.name == "充电桩对接" and leaf.node_kind == "draft" for leaf in catalog.leaves)


def test_parse_ignores_non_json():
    assert parse_skill_proposals("没有", "调度系统") == []
    got = parse_skill_proposals(
        '{"skills":[{"name":"充电桩对接","evidence":"对不上","nearest":"忙时充电"}]}',
        "调度系统",
    )
    assert got[0].name == "充电桩对接"
    assert got[0].domain == "调度系统"


def test_fusion_prefers_both_sides_and_caps_history_only():
    both = PersonHit("u1", "甲", ["技能", "组织"], ["叶子"], history_score=0.2)
    history_only = PersonHit("u2", "乙", [], [], history_score=0.95)
    assert fuse_score(both) > fuse_score(history_only)
    assert fuse_score(history_only) <= 0.55
    ranked = rank_people([history_only, both])
    assert ranked[0][0].user_id == "u1"
    close_a = PersonHit("a", "甲", ["技能"], ["叶子"])
    close_b = PersonHit("b", "乙", ["技能"], ["叶子"])
    assert needs_tie_break(rank_people([close_a, close_b]))

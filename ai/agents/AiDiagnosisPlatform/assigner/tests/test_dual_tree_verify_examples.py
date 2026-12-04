"""双树验证例子：开发者模式模拟提单用。"""
from ai.agents.AiDiagnosisPlatform.assigner.debug_scenarios import (
    build_dual_tree_verify_examples,
)


def test_dual_tree_verify_examples_shape():
    examples = build_dual_tree_verify_examples()
    assert len(examples) >= 6
    ids = {e["id"] for e in examples}
    assert "dual-usp-cotek" in ids
    assert "dual-yaoren" in ids
    assert "dual-hw-elec" in ids
    for ex in examples:
        assert ex.get("label")
        assert ex.get("title")
        assert ex.get("desc")
        assert ex.get("expect_domain")
        assert ex.get("expect_skill")


def test_build_branches_returns_dual_tree_examples():
    from ai.api.assigner import _build_branches_with_status

    branches, passed, failed, dual = _build_branches_with_status(set(), set(), set())
    assert isinstance(branches, list) and branches
    assert isinstance(passed, set)
    assert isinstance(failed, set)
    assert len(dual) >= 6
    assert dual[0]["id"].startswith("dual-")

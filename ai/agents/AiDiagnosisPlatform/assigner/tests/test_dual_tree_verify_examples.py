"""开发者模式的双树模拟提单示例。"""


def test_build_branches_returns_dual_tree_examples():
    from ai.api.assigner import _build_branches_with_status

    branches, passed, failed, dual = _build_branches_with_status(set(), set(), set())
    assert isinstance(branches, list) and branches
    assert isinstance(passed, set)
    assert isinstance(failed, set)
    assert dual
    for example in dual:
        assert example["id"].startswith("dual-")
        assert all(
            example.get(field) for field in ("label", "title", "desc", "expect_domain", "expect_skill")
        )

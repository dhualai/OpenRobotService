"""离线技能树校准的回归测试。"""

from __future__ import annotations

from ai.agents.AiDiagnosisPlatform.assigner.eval.suggest_tree_calibration import (
    build_suggestions,
    render_markdown,
)


def _row(truth, *leaves):
    return {
        "truth": truth,
        "lit_leaves": [{"id": lid, "name": f"叶{lid}", "parent": "模块"} for lid in leaves],
    }


class TestBuildSuggestions:
    def test_suggests_unowned_person_with_enough_support_and_share(self):
        rows = [_row("夏", "1"), _row("夏", "1"), _row("夏", "1"), _row("徐", "1")]
        res = build_suggestions(rows, {"1": {"徐"}})
        add = res["add"]
        assert [(a["person"], a["leaf_id"], a["count"]) for a in add] == [("夏", "1", 3)]
        assert add[0]["leaf_total"] == 4 and add[0]["share"] == 0.75

    def test_owned_or_low_support_or_low_share_not_suggested(self):
        rows = [
            _row("夏", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("徐", "1"),
            _row("夏", "1"),
        ]
        # 夏 2/9 = 22% 且已有 2 条支持 -> 达标；若已挂载则不建议
        assert [a["person"] for a in build_suggestions(rows, {"1": {"徐"}})["add"]] == ["夏"]
        assert build_suggestions(rows, {"1": {"徐", "夏"}})["add"] == []
        # 支持数不足
        assert build_suggestions([_row("夏", "1"), _row("徐", "1")], {"1": {"徐"}})["add"] == []

    def test_idle_owners_flagged_when_hot_leaf_never_handled_by_owners(self):
        rows = [_row("夏", "1"), _row("夏", "1"), _row("夏", "1")]
        res = build_suggestions(rows, {"1": {"徐"}})
        assert res["idle_owners"][0]["owners"] == ["徐"]
        assert res["idle_owners"][0]["leaf_total"] == 3

    def test_same_leaf_counted_once_per_ticket(self):
        rows = [
            {
                "truth": "夏",
                "lit_leaves": [
                    {"id": "1", "name": "叶1", "parent": "模块"},
                    {"id": "1", "name": "叶1", "parent": "模块"},
                ],
            }
        ]
        res = build_suggestions(rows, {}, min_support=1, min_share=0.0)
        assert res["add"][0]["count"] == 1

    def test_rows_without_truth_or_leaves_are_ignored(self):
        res = build_suggestions([{"truth": None, "lit_leaves": [{"id": "1"}]}, {"truth": "夏"}], {})
        assert res["add"] == [] and res["by_person"] == {}


class TestRenderMarkdown:
    def test_markdown_lists_person_view_and_checkbox_suggestions(self):
        rows = [_row("夏", "1")] * 5 + [_row("徐", "1")]
        md = render_markdown(build_suggestions(rows, {"1": {"徐"}}))
        assert "### 夏（处理 5 条）" in md
        assert "**未挂载**" in md
        assert "- [ ] 夏 → 模块 / 叶1" in md

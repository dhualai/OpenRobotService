"""离线历史评测的回归测试，覆盖指标、文本清洗和最近邻基线。"""

from __future__ import annotations

from ai.agents.AiDiagnosisPlatform.assigner.eval.run_dual_tree_history_eval import (
    clean_text,
    compute_metrics,
    format_report,
    knn_baseline,
)


def _row(truth, pred, conf=0.8, cands=None):
    return {"truth": truth, "pred": pred, "conf": conf, "cands": cands or []}


class TestComputeMetrics:
    def test_top1_recall_and_high_conf_wrong(self):
        rows = [
            _row("甲", "甲", 0.9, ["甲", "乙"]),
            _row("乙", "甲", 0.9, ["甲", "乙"]),  # 高置信但错，但真人在候选内
            _row("丙", "甲", 0.6, ["甲", "乙"]),  # 真人不在候选
            _row("甲", None),  # 无结果
        ]
        m = compute_metrics(rows)
        assert m["n"] == 4 and m["answered"] == 3 and m["no_result"] == 1
        assert m["top1"] == 1
        assert m["candidate_recall"] == 2  # 第 1、2 条
        assert m["high_conf_wrong"] == 1
        assert m["top1_rate"] == 0.25

    def test_pred_never_truth_flags_accounts_that_never_handle_tickets(self):
        rows = [_row("甲", "甲"), _row("乙", "DAS"), _row("甲", "DAS")]
        m = compute_metrics(rows)
        assert m["pred_never_truth"] == 2  # DAS 从没出现在真实处理人里

    def test_per_person_hit_counts(self):
        rows = [_row("甲", "甲"), _row("甲", "乙"), _row("乙", "乙")]
        pp = compute_metrics(rows)["per_person"]
        assert pp["甲"] == (1, 2)
        assert pp["乙"] == (1, 1)

    def test_empty_rows_do_not_divide_by_zero(self):
        m = compute_metrics([])
        assert m["n"] == 0 and m["top1_rate"] == 0.0 and m["candidate_recall_rate"] == 0.0


class TestCleanTextAndReport:
    def test_clean_text_strips_html_and_whitespace(self):
        assert clean_text("<p>车辆  不动</p><img src='x'>\n  重启") == "车辆 不动 重启"
        assert clean_text(None) == ""

    def test_format_report_shows_delta_against_baseline(self):
        base = compute_metrics([_row("甲", "乙"), _row("乙", "乙")])
        cur = compute_metrics([_row("甲", "甲"), _row("乙", "乙")])
        text = format_report(cur, baseline=base)
        assert "Top1 命中" in text
        assert "+50.0%" in text


class TestKnnBaseline:
    def test_nearest_neighbor_recovers_obvious_topic_owner(self):
        data = []
        for i in range(4):
            data.append(
                {"title": f"库位载具参数生成报错{i}", "description": "库位页面", "assignee_name": "甲"}
            )
            data.append({"title": f"路径规划卡住绕路{i}", "description": "规划中", "assignee_name": "乙"})
        res = knn_baseline(data, k=3)
        assert res["n"] == 8
        assert res["top1_rate"] >= 0.75

    def test_too_few_rows_returns_zero(self):
        assert knn_baseline([{"title": "x", "assignee_name": "甲"}])["top1_rate"] == 0.0


class TestDatasetHistoryRetriever:
    """评测用离线历史库：排除工单自己（leave-one-out），返回结构和线上检索一致。"""

    def _rows(self):
        return [
            {
                "ticket_id": 1,
                "title": "路径规划卡住",
                "description": "规划中",
                "assigned_to": "u1",
                "metadata_info": {},
            },
            {
                "ticket_id": 2,
                "title": "库位参数报错",
                "description": "载具",
                "assigned_to": "u2",
                "metadata_info": {},
            },
            {
                "ticket_id": 3,
                "title": "路径规划绕路",
                "description": "规划",
                "assigned_to": "u1",
                "metadata_info": {},
            },
        ]

    def _retriever(self):
        import asyncio

        import numpy as np

        from ai.agents.AiDiagnosisPlatform.assigner.eval.run_dual_tree_history_eval import (
            DatasetHistoryRetriever,
        )

        async def fake_embed(text):
            # 含「路径」的文本指向 x 轴，含「库位」的指向 y 轴
            return np.array([1.0 if "路径" in text else 0.0, 1.0 if "库位" in text else 0.0, 0.1])

        r = DatasetHistoryRetriever(self._rows(), fake_embed)
        asyncio.run(r.build())
        return r

    def test_excludes_current_ticket_and_ranks_by_similarity(self):
        import asyncio

        from ai.agents.AiDiagnosisPlatform.assigner.eval.run_dual_tree_history_eval import (
            _CURRENT_EVAL_TICKET,
        )

        r = self._retriever()
        tok = _CURRENT_EVAL_TICKET.set("1")
        try:
            hits = asyncio.run(r.retrieve_dispatch_history("路径规划", top_k=5))
        finally:
            _CURRENT_EVAL_TICKET.reset(tok)
        assert [h["ticket_id"] for h in hits][0] == "3"  # 最像的是 3，不是工单自己（1）
        assert "1" not in [h["ticket_id"] for h in hits]
        assert hits[0]["engineer_id"] == "u1"
        assert set(hits[0]) >= {"engineer_id", "score", "title", "closed_at", "feed_type", "ticket_id"}

    def test_maps_assignee_name_to_local_engineer_id(self):
        import asyncio

        import numpy as np

        from ai.agents.AiDiagnosisPlatform.assigner.eval.run_dual_tree_history_eval import (
            DatasetHistoryRetriever,
        )

        rows = [
            {
                "ticket_id": 1,
                "title": "路径规划",
                "description": "x",
                "assigned_to": "wechat_a",
                "assignee_name": "甲",
                "metadata_info": {},
            },
            {
                "ticket_id": 2,
                "title": "路径规划",
                "description": "x",
                "assigned_to": "wechat_b",
                "assignee_name": "外人",
                "metadata_info": {},
            },
        ]

        async def fake_embed(text):
            return np.array([1.0, 0.0])

        r = DatasetHistoryRetriever(rows, fake_embed, name_to_id={"甲": "local-1"})
        asyncio.run(r.build())
        hits = asyncio.run(r.retrieve_dispatch_history("路径规划"))
        assert [(h["ticket_id"], h["engineer_id"]) for h in hits] == [
            ("1", "local-1")
        ]  # 不在工程师池的人不进库

    def test_top_k_and_threshold(self):
        import asyncio

        r = self._retriever()
        assert len(asyncio.run(r.retrieve_dispatch_history("路径", top_k=1))) == 1
        hits = asyncio.run(r.retrieve_dispatch_history("路径", top_k=5, score_threshold=0.9))
        assert {h["ticket_id"] for h in hits} == {"1", "3"}  # 库位那条相似度低，被阈值挡掉


class TestHistoryMetrics:
    def test_history_added_and_picked_counts(self):
        rows = [
            {"truth": "甲", "pred": "乙", "conf": 0.7, "cands": ["乙"], "history_added": ["乙"]},
            {"truth": "乙", "pred": "乙", "conf": 0.7, "cands": ["乙"], "history_added": ["乙"]},
            {"truth": "甲", "pred": "甲", "conf": 0.7, "cands": ["甲"], "history_added": []},
        ]
        m = compute_metrics(rows)
        assert m["history_added_rows"] == 2
        assert m["picked_history_only"] == 2
        assert m["picked_history_only_correct"] == 1
        assert "历史相似补进候选的工单 2 条" in format_report(m)

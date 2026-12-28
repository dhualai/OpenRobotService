"""历史相似工单召回（双树第三路）：查询文本、得分与时间衰减。"""

from types import SimpleNamespace

from ai.agents.AiDiagnosisPlatform.assigner.recall.dispatch_text import (
    build_dispatch_ticket_text,
)
from ai.agents.AiDiagnosisPlatform.assigner.recall.history_recall import (
    HistoryRecall,
    score_similar_hits,
    similar_person_score,
    time_decay_factor,
)
from ai.agents.AiDiagnosisPlatform.assigner.schemas import TicketContext


def _cfg(**kwargs):
    data = dict(history_recall={})
    data.update(kwargs)
    return SimpleNamespace(**data)


def _ticket(**kwargs) -> TicketContext:
    data = {
        "id": "t-hist",
        "title": "现场报障",
        "problem_description": "车子停了",
        "status": "new",
    }
    data.update(kwargs)
    return TicketContext(**data)


class TestDispatchTicketText:
    def test_all_slots_present_when_empty(self):
        text = build_dispatch_ticket_text(title="页面打不开", description="点了没反应")
        assert "标题：页面打不开" in text
        assert "描述：点了没反应" in text
        assert "车型：无" in text
        assert "故障码：无" in text

    def test_description_truncated(self):
        text = build_dispatch_ticket_text(title="t", description="长" * 400)
        desc_line = [ln for ln in text.splitlines() if ln.startswith("描述：")][0]
        assert len(desc_line) == len("描述：") + 300

    def test_query_uses_same_template(self):
        rec = HistoryRecall(_cfg())
        q = rec._build_query_text(
            _ticket(
                title="定位漂移",
                problem_description="无法重定位",
                robot_type="S20",
                fault_code="E1001",
            )
        )
        assert q == ("标题：定位漂移\n描述：无法重定位\n车型：S20\n故障码：E1001")


class TestRetrieveTopKFromConfig:
    def test_retrieve_top_k_reads_config(self):
        rec = HistoryRecall(_cfg(history_recall={"retrieve_top_k": 17}))
        assert rec._retrieve_top_k == 17

    def test_retrieve_top_k_default_not_five(self):
        rec = HistoryRecall(_cfg(history_recall={"top_k": 5}))
        assert rec._retrieve_top_k == 30


class TestSimilarHitsScoring:
    def test_time_decay_floors_at_point_four(self):
        assert time_decay_factor(0) == 1.0
        assert 0.60 < time_decay_factor(90) < 0.65
        assert 0.47 < time_decay_factor(180) < 0.50
        assert abs(time_decay_factor(10_000) - 0.4) < 0.01
        assert time_decay_factor(10_000) >= 0.4

    def test_similar_person_score_max_and_clip(self):
        assert similar_person_score([0.72]) == 0.72
        assert similar_person_score([0.40, 0.85, 0.50]) == 0.85
        assert similar_person_score([1.25, 0.90]) == 1.0

    def test_misassign_hit_boosts_b_and_penalizes_a(self):
        hits = [
            {"engineer_id": "u-a", "score": 0.90, "feed_type": "normal"},
            {
                "engineer_id": "u-b",
                "score": 0.80,
                "feed_type": "reassign",
                "rejected_id": "u-a",
                "reason": "不归硬件",
            },
        ]
        scores, confirmed, rejected = score_similar_hits(
            hits,
            sim_threshold=0.3,
            half_life_days=90,
            decay_floor=0.4,
            confirm_boost=0.15,
            reject_factor=0.70,
        )
        assert confirmed["u-b"] == "不归硬件"
        assert rejected["u-a"] == "不归硬件"
        assert scores["u-b"] == 0.95
        assert abs(scores["u-a"] - 0.90 * 0.70) < 1e-6

    def test_stage_feed_type_does_not_learn(self):
        hits = [{"engineer_id": "u-b", "score": 0.80, "feed_type": "normal"}]
        scores, confirmed, rejected = score_similar_hits(
            hits,
            sim_threshold=0.3,
            half_life_days=90,
            decay_floor=0.4,
        )
        assert confirmed == {}
        assert rejected == {}
        assert scores["u-b"] == 0.80

    def test_extra_pairs_penalize_a_on_similar_ticket(self):
        hits = [
            {"engineer_id": "u-a", "score": 0.90, "feed_type": "normal", "ticket_id": "101"},
            {"engineer_id": "u-c", "score": 0.85, "feed_type": "normal", "ticket_id": "101"},
        ]
        scores, confirmed, rejected = score_similar_hits(
            hits,
            sim_threshold=0.3,
            half_life_days=90,
            decay_floor=0.4,
            reject_factor=0.70,
            extra_pairs=[{"from_id": "u-a", "to_id": "u-b", "reason": "派错了"}],
        )
        assert rejected["u-a"] == "派错了"
        assert confirmed["u-b"] == "派错了"
        assert abs(scores["u-a"] - 0.90 * 0.70) < 1e-6
        assert scores["u-c"] == 0.85
        assert "u-b" not in scores

"""直答率 L1 的话题切分、分窗续号和降级行为。"""

import asyncio

import pytest

from ai.scripts import dar_l1 as dl1


def _cls(topics):
    return [{"q": True, "t": False, "topic": t} for t in topics]


@pytest.mark.parametrize(
    ("topics", "expected"),
    [
        pytest.param([0, 0, 1, 1, 2], [[0, 1], [2, 3], [4]], id="contiguous"),
        pytest.param([0, 1, 0], [[0], [1], [2]], id="return-to-topic"),
        pytest.param([0, 0, 1, 1, 1], [[0, 1], [2, 3, 4]], id="manual-renumber"),
        pytest.param([], [], id="empty"),
    ],
)
def test_segments_split_on_topic_change(topics, expected):
    assert dl1._segments(_cls(topics)) == expected


def test_missing_topic_key_treated_as_zero():
    """缺 topic 字段的回合按 0 处理，不炸。"""
    cls = [{"q": True, "t": False}, {"q": True, "t": False}, {"q": True, "t": False, "topic": 1}]
    assert dl1._segments(cls) == [[0, 1], [2]]


def test_segments_partition_all_rounds():
    """不丢回合、不重回合：各段长度和 = 回合数，索引恰好覆盖 0..n-1。"""
    for topics in ([0, 1, 0, 2, 2, 0], [0], [0, 0, 0], [0, 1, 2, 3]):
        segs = dl1._segments(_cls(topics))
        flat = [i for s in segs for i in s]
        assert flat == list(range(len(topics)))


def test_no_window_short_conversation(monkeypatch):
    """短会话（≤ 窗口）单次判定，不走分窗。"""
    calls = []

    async def fake_once(rounds, base):
        calls.append((len(rounds), base))
        out = [{"q": True, "t": False, "topic": base} for _ in rounds]
        out.append({"n_topics": 1})
        return out

    monkeypatch.setattr(dl1, "_classify_once", fake_once)
    rounds = [{"q": "hi", "a": ["x"], "at": ""} for _ in range(10)]
    res = asyncio.run(dl1.classify(rounds))
    assert calls == [(10, 0)]
    assert res[-1]["n_topics"] == 1


def test_windowed_topic_base_continues(monkeypatch):
    """超窗分判：每窗 base = 前窗累计话题数；末尾 n_topics = 各窗之和。"""

    async def fake_once(rounds, base):
        # 每窗固定出 2 个话题：前半 base、后半 base+1
        out = []
        half = len(rounds) // 2
        for i in range(len(rounds)):
            out.append({"q": True, "t": False, "topic": base if i < half else base + 1})
        out.append({"n_topics": 2})
        return out

    monkeypatch.setattr(dl1, "_classify_once", fake_once)
    n = dl1.CLASSIFY_WINDOW * 2 + 5  # 三窗：40+40+5
    rounds = [{"q": "q", "a": ["a"], "at": ""} for _ in range(n)]
    res = asyncio.run(dl1.classify(rounds))
    assert len(res) == n + 1
    assert res[-1]["n_topics"] == 6  # 3 窗 × 2 话题
    # 第一窗话题 0/1，第二窗 2/3，第三窗 4/5——跨窗不撞号
    topics = [r["topic"] for r in res[:-1]]
    assert set(topics) == {0, 1, 2, 3, 4, 5}


def test_window_degrade_keeps_base(monkeypatch):
    """某窗降级（n_topics 异常）不炸外壳，续号基准不前进。"""

    async def fake_once(rounds, base):
        if base == 0:
            out = [{"q": True, "t": False, "topic": 0} for _ in rounds]
            out.append({"n_topics": 1})
            return out
        return [{"q": True, "t": False, "topic": base} for _ in rounds] + [{"n_topics": 0}]

    monkeypatch.setattr(dl1, "_classify_once", fake_once)
    n = dl1.CLASSIFY_WINDOW + 3
    rounds = [{"q": "q", "a": ["a"], "at": ""} for _ in range(n)]
    res = asyncio.run(dl1.classify(rounds))
    assert res[-1]["n_topics"] == 1
    assert all(r["topic"] == 1 for r in res[:-1][dl1.CLASSIFY_WINDOW :])

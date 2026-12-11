"""会话滑动窗口与 context_start 下标（1211 生产空对话事故回归）。

turns 只持久化最近 max_turns 条；context_start 是「窗口内下标」。
截断砍掉前 N 条时必须同步把下标前移，否则提单后下一轮
turns[context_start:] 会变成空切片，字段决策/诊断 prompt 看到空对话
（生产实锤：设备编号/离线时间/现场现象被凭空编出来）。
"""
import pytest

from ai.core.memory import MemoryManager, SessionMemory


def _turns(n: int):
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"t{i}"}
        for i in range(n)
    ]


@pytest.fixture
def manager(monkeypatch):
    mgr = MemoryManager(redis_url="redis://unused", max_turns=10)

    async def _no_redis(for_write=False):
        return None

    monkeypatch.setattr(mgr, "_ensure_redis", _no_redis)
    return mgr


@pytest.mark.asyncio
async def test_add_turn_rebases_context_start_after_trim(manager):
    """提单后窗口已满：新消息进来截断时下标必须前移，切片不能为空。"""
    manager._fallback["s"] = {
        "turns": _turns(10),
        "metadata": {"agent_state": {"context_start": 10}},
    }
    memory = await manager.add_turn("s", "user", "新问题")
    assert len(memory.turns) == 10
    assert memory.metadata["agent_state"]["context_start"] == 9
    assert memory.turns[9]["content"] == "新问题"


@pytest.mark.asyncio
async def test_save_memory_rebases_when_trimmed(manager):
    """持久化截断同样要前移下标（_reset_state_after_submit 追加收尾轮会超限）。"""
    memory = SessionMemory(
        session_id="s2", turns=_turns(12),
        metadata={"agent_state": {"context_start": 12}},
    )
    await manager.save_memory(memory)
    stored = manager._fallback["s2"]
    assert len(stored["turns"]) == 10
    assert stored["metadata"]["agent_state"]["context_start"] == 10


def test_clamp_context_start_on_read(manager):
    """历史会话已经存了越界下标：读侧回退到最后 4 条，绝不喂空对话。"""
    turns = _turns(10)
    metadata = {"agent_state": {"context_start": 11}}
    manager._clamp_context_start(turns, metadata)
    assert metadata["agent_state"]["context_start"] == 6

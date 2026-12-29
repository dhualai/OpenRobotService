"""VLM 抽取字段参与检索 + 图片轮截断放宽 的单测。

链路：上传时 VLM【字段】→ vision_facts.search_query 写入 memory.metadata；
诊断检索 _retrieve_inner 读取最近图片的检索词，与主查询/改写词并行多查一路，
并让字段里的错误码参与车端错误码精确检索。
"""

import time
from types import SimpleNamespace

import pytest

from ai.agents.AiDiagnosisPlatform.pipeline import (
    AgentState,
    AiDiagnosisPlatform,
    _truncate_turn,
)
from ai.core.memory import SessionMemory
from ai.tests.fakes import FakeMemoryManager

UPLOAD_MSG = (
    "我上传了 1 个文件：map.png。图片主要内容为："
    "【画面类型】调度界面-地图编辑\n"
    "【字段】\n- 地图/区域名：单元13\n- 错误码：4201\n"
    "【路网判读】\n- 高亮/规划路径的大致走向：蓝线绕行"
)


class _Retriever:
    def __init__(self):
        self.cheduan_calls = []

    @staticmethod
    def _extract_error_codes(query: str):
        import re

        return re.findall(r"(?<![A-Za-z\d])(\d{3,5})(?!\d)", query)

    async def retrieve_domain_dual(self, query, domain, top_k=8, query_filter=None):
        return [], []

    async def retrieve_cheduan(self, query, top_k=3):
        self.cheduan_calls.append(query)
        return []

    async def _rerank_results(self, query, candidates, top_k=6):
        return list(candidates)[:top_k]


def _result(rid, title, content, score=0.7):
    return SimpleNamespace(
        id=rid,
        title=title,
        content=content,
        domain="team",
        sub_domain="USP/manual",
        vector_score=score,
        sparse_score=0.0,
        score=score,
        source_file="USP/manual/a.md",
    )


def _mem_with_vision(turns=None, facts=None):
    mem = SessionMemory(session_id="s-vision")
    mem.turns = (
        turns
        if turns is not None
        else [
            {"role": "user", "content": UPLOAD_MSG},
            {"role": "assistant", "content": "【画面类型】调度界面-地图编辑"},
            {"role": "user", "content": "那个路线为什么那么规划"},
        ]
    )
    mem.metadata["vision_facts"] = (
        facts
        if facts is not None
        else [
            {
                "screen_type": "调度界面-地图编辑",
                "fields": {"地图/区域名": "单元13", "错误码": "4201"},
                "search_query": "调度界面-地图编辑 单元13 4201",
                "uploaded_at": time.time(),
                "upload_message": UPLOAD_MSG,
            }
        ]
    )
    return mem


def _platform(mem, calls):
    p = AiDiagnosisPlatform()
    p._memory_manager = FakeMemoryManager(mem)
    p._retriever = _Retriever()

    async def fake_three_way(query, domains=None):
        calls.append(query)
        if "单元13" in query:
            return [_result("img-1", "图字段命中", "地图编辑区域属性相关说明")]
        return [_result("orig-1", "原词命中", "路线规划说明")]

    async def fake_rewrite(query, context_turns=None):
        return ""

    async def fake_vm(session_id):
        return None, None

    async def fake_version(result, state, session_id, context_turns=None, query=""):
        return result

    p._three_way_retrieve = fake_three_way
    p._rewrite_query = fake_rewrite
    p._vehicle_mode_domains = fake_vm
    p._with_version_reference = fake_version
    return p


@pytest.mark.asyncio
async def test_retrieve_inner_uses_recent_image_fields():
    calls = []
    mem = _mem_with_vision()
    p = _platform(mem, calls)
    state = AgentState(session_id="s-vision", original_query="那个路线为什么那么规划")
    out = await p._retrieve_inner("s-vision", state, context_turns=mem.turns[-4:])
    # 图片字段检索词被并行多查一路
    assert "那个路线为什么那么规划" in calls
    assert "调度界面-地图编辑 单元13 4201" in calls
    # 截图字段里的错误码进入车端错误码精确检索
    assert any("4201" in q for q in p._retriever.cheduan_calls)
    assert "图字段命中" in out
    assert "原词命中" in out


@pytest.mark.asyncio
async def test_stale_image_facts_not_used():
    """上传轮已滑出最近窗口 / 超时 → 不再用旧截图字段污染新检索。"""
    calls = []
    old_turns = [
        {"role": "user", "content": "其他问题1"},
        {"role": "assistant", "content": "回答1"},
        {"role": "user", "content": "其他问题2"},
        {"role": "assistant", "content": "回答2"},
        {"role": "user", "content": "其他问题3"},
        {"role": "assistant", "content": "回答3"},
        {"role": "user", "content": "其他问题4"},
        {"role": "assistant", "content": "回答4"},
        {"role": "user", "content": "最新问题"},
    ]
    mem = _mem_with_vision(turns=old_turns)
    p = _platform(mem, calls)
    state = AgentState(session_id="s-vision", original_query="最新问题")
    await p._retrieve_inner("s-vision", state, context_turns=mem.turns[-4:])
    assert "调度界面-地图编辑 单元13 4201" not in calls

    # 超时同样失效
    calls.clear()
    expired = _mem_with_vision(
        facts=[
            {
                "search_query": "调度界面-地图编辑 单元13 4201",
                "uploaded_at": time.time() - 9000,
                "upload_message": UPLOAD_MSG,
            }
        ]
    )
    p2 = _platform(expired, calls)
    await p2._retrieve_inner("s-vision", state, context_turns=expired.turns[-4:])
    assert "调度界面-地图编辑 单元13 4201" not in calls


def test_image_turn_truncation_limit():
    """图片上传轮保留到 900 字：Vision 2.0 的【字段】/【路网判读】不被 400 字腰斩。"""
    msg = "我上传了 1 个文件：x.png。图片主要内容为：" + "甲" * 500
    out = _truncate_turn(msg)
    assert "（已截断）" not in out
    assert len(out) >= 520
    # 普通长文本仍按 400 截断
    normal = "乙" * 500
    assert _truncate_turn(normal).endswith("…（已截断）")
    assert len(_truncate_turn(normal)) == 400 + len("…（已截断）")

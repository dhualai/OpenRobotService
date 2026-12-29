# -*- coding: utf-8 -*-
"""用户原话专有名词保真校验单测（工单 1615：耿洪秀小号 → 龚洪秀小号）。"""

import json

import pytest

import ai.agents.AiDiagnosisPlatform.pipeline as pipeline_mod
from ai.agents.AiDiagnosisPlatform.proper_noun_guard import (
    ProperNounGuard,
    extract_protected_terms,
    parse_extracted_terms,
)


class TestParseExtractedTerms:
    def test_keeps_exact_terms_from_user_query(self):
        raw = json.dumps(["耿洪秀小号", "龚洪秀小号", "工单"], ensure_ascii=False)
        assert parse_extracted_terms(raw, "工单怎么操作，提单给耿洪秀小号") == [
            "耿洪秀小号",
            "工单",
        ]

    def test_rejects_term_not_in_user_query(self):
        # 抽取器擅自把错别字“纠正”成不在原话里的写法 → 拒收
        raw = '["龚洪秀小号"]'
        assert parse_extracted_terms(raw, "提单给耿洪秀小号") == []

    def test_parses_fenced_json_and_dict(self):
        assert parse_extracted_terms('```json\n["华睿", "VDA5050"]\n```', "华睿 VDA5050 怎么配") == [
            "VDA5050",
            "华睿",
        ]
        assert parse_extracted_terms('{"terms": ["XQE"]}', "XQE 不上线") == ["XQE"]

    def test_text_fallback(self):
        assert parse_extracted_terms("耿洪秀小号\n不存在的人", "提单给耿洪秀小号") == ["耿洪秀小号"]


class TestProperNounGuard:
    def test_fixes_mingled_cjk_typo_and_is_idempotent(self):
        guard = ProperNounGuard(["耿洪秀小号"])
        wrong = "先说提单：把「龚洪秀小号」写进描述里。如果你这单是要指给「龚洪秀小号」，就按上面第 2 步。"
        fixed = guard.fix_text(wrong)
        assert "龚洪秀" not in fixed
        assert fixed.count("耿洪秀小号") == 2
        assert len(guard.replacements) == 2
        # 幂等：已经正确的不再改动
        guard2 = ProperNounGuard(["耿洪秀小号"])
        assert guard2.fix_text(fixed) == fixed
        assert guard2.replacements == []

    def test_streaming_split_across_chunks(self):
        guard = ProperNounGuard(["耿洪秀小号"])
        chunks = [
            "先说提单：把「龚洪",
            "秀小号」写进描述里。\n\n",
            "如果你这单是要指给「龚洪秀",
            "小号」，就按上面第 2 步。",
        ]
        out = "".join(guard.feed(c) for c in chunks) + guard.flush()
        assert "龚洪秀" not in out
        assert out.count("耿洪秀小号") == 2
        assert guard.replacements == [
            ("龚洪秀小号", "耿洪秀小号"),
            ("龚洪秀小号", "耿洪秀小号"),
        ]

    def test_two_char_name_not_fuzzy_corrected(self):
        # 2 字词误伤面太大：不做模糊替换
        guard = ProperNounGuard(["耿洪"])
        assert guard.fix_text("龚洪工单") == "龚洪工单"

    def test_ascii_model_code_with_boundary(self):
        guard = ProperNounGuard(["VDA5050"])
        assert guard.fix_text("协议要求 VDA505O，按 VDA5050 配") == "协议要求 VDA5050，按 VDA5050 配"
        # 不是整词边界（嵌在更长 token 中）不改
        assert guard.fix_text("VDA505O1 不是型号") == "VDA505O1 不是型号"

    def test_unrelated_word_and_punctuation_untouched(self):
        guard = ProperNounGuard(["耿洪秀小号"])
        text = "**操作步骤**：在【系统任务】里点「转工单」。"
        assert guard.fix_text(text) == text

    def test_no_fuzzy_terms_fast_path_passes_through(self):
        guard = ProperNounGuard(["工单", "AI"])
        assert not guard.active
        assert guard.feed("任意文本") == "任意文本"
        assert guard.flush() == ""


class _ExtractClient:
    def __init__(self, payload: str):
        self.payload = payload
        self.calls = []

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.payload


class TestExtractProtectedTerms:
    @pytest.mark.asyncio
    async def test_extracts_with_injected_client(self):
        client = _ExtractClient('["耿洪秀小号"]')
        terms = await extract_protected_terms("工单怎么操作，提单给耿洪秀小号", llm_client=client)
        assert terms == ["耿洪秀小号"]
        assert client.calls and "耿洪秀小号" in client.calls[0]["prompt"]

    @pytest.mark.asyncio
    async def test_failure_degrades_to_empty(self):
        class _Boom:
            async def complete(self, **kwargs):
                raise RuntimeError("llm down")

        assert await extract_protected_terms("提单给耿洪秀小号", llm_client=_Boom()) == []


class TestPipelineIntegration:
    @pytest.mark.asyncio
    @pytest.mark.unit
    async def test_finalize_corrects_message_and_memory(self, platform, make_state, monkeypatch):
        async def _fake_extract(query, llm_client=None):
            return ["耿洪秀小号"]

        monkeypatch.setattr(pipeline_mod, "extract_protected_terms", _fake_extract)
        state = make_state(phase="diagnosing", problem_summary="", diagnosis_rounds=0)
        memory = await platform._memory_manager.get_memory(state.session_id)
        platform._start_noun_guard_task(state.session_id, "工单怎么操作，提单给耿洪秀小号")
        result = await platform._finalize_diagnosis(
            state.session_id,
            state,
            thinking="",
            action="answer",
            message="把「龚洪秀小号」写进描述里",
            streaming=True,
        )
        assert "耿洪秀小号" in result["message"]
        assert "龚洪秀" not in result["message"]
        assert "耿洪秀小号" in memory.turns[-1]["content"]

    @pytest.mark.asyncio
    @pytest.mark.unit
    async def test_run_stream_corrects_tokens_and_result(
        self,
        platform,
        make_request,
        monkeypatch,
    ):
        """真实 run_stream → 规划 → 检索 → oneshot 流式回答全链路冒烟。"""

        async def _fake_plan(req, state, memory):
            return "diagnosis", []

        async def _fake_classify(llm, raw, resolved, context_turns=None):
            return "diagnosis"

        async def _fake_retrieve(session_id, state, context_turns=None, query_override="", current_query=""):
            return "【知识库】工单操作说明"

        async def _fake_stream(*args, **kwargs):
            for part in [
                "先说提单：把「龚洪",
                "秀小号」写进描述里。\n\n",
                "如果你这单是要指给「龚洪秀小号」，就按上面第 2 步。",
            ]:
                yield part

        async def _fake_title_client():
            return _ExtractClient('"标题"')

        monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
        monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
        monkeypatch.setattr(platform, "_classify_intent", _fake_classify)
        monkeypatch.setattr(platform, "_retrieve_with_context", _fake_retrieve)
        monkeypatch.setattr(platform._llm_client, "stream", _fake_stream)
        monkeypatch.setattr(platform, "_noun_extract_client", _ExtractClient('["耿洪秀小号"]'))
        monkeypatch.setattr(pipeline_mod, "get_intent_client", _fake_title_client)

        request = make_request(
            query="工单怎么操作，提单给耿洪秀小号",
            created_by="",
            skip_retrieval=False,
        )
        events = [ev async for ev in platform.run_stream(request)]
        tokens = "".join(ev["data"] for ev in events if ev["event"] == "token")
        result_ev = [ev for ev in events if ev["event"] == "result"]
        assert result_ev, "必须产出 result 事件"
        assert "龚洪秀" not in tokens
        assert tokens.count("耿洪秀小号") == 2
        assert "耿洪秀小号" in result_ev[0]["data"]["message"]
        assert "龚洪秀" not in result_ev[0]["data"]["message"]

        memory = await platform._memory_manager.get_memory(request.session_id)
        assistant_turns = [t["content"] for t in memory.turns if t["role"] == "assistant"]
        assert assistant_turns and "耿洪秀小号" in assistant_turns[-1]
        assert "龚洪秀" not in assistant_turns[-1]

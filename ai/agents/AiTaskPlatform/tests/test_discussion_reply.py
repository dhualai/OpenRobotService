"""讨论正文的空流重试及非故障提示。"""

from unittest.mock import AsyncMock

import pytest

from ai.agents.AiTaskPlatform.handlers.discussion_reply import finish_reply, stream_reply
from ai.agents.AiTaskPlatform.troubleshoot.resolver import declared_kind


class Client:
    def __init__(self, tokens, result):
        self.tokens = tokens
        self.complete = AsyncMock(return_value=result)

    async def stream(self, **options):
        for token in self.tokens:
            if isinstance(token, Exception):
                raise token
            yield token


@pytest.mark.parametrize("tokens", [[], [None, "", " \n"]])
async def test_empty_stream_retries_once_without_thinking(tokens):
    client = Client(tokens, "接口示例")
    sent = []
    options = dict(prompt="开放接口是什么意思？", max_tokens=600, thinking=True)
    assert await stream_reply(client, options, sent.append, None) == "接口示例"
    client.complete.assert_awaited_once_with(**{**options, "thinking": False})
    assert sent == ["接口示例"]
    assert options["thinking"] is True


async def test_normal_stream_keeps_spacing_and_never_retries():
    client = Client(["\n", "A", " ", "B"], None)
    sent = []
    assert await stream_reply(client, {}, sent.append, None) == "".join(sent) == "\nA B"
    client.complete.assert_not_awaited()


async def test_interrupted_stream_replaces_partial_text_once():
    client = Client(["部分", RuntimeError()], "完整")
    sent, rewritten = [], []
    assert await stream_reply(client, {}, sent.append, rewritten.append) == "完整"
    assert sent == ["部分"] and rewritten == ["完整"]
    client.complete.assert_awaited_once()


@pytest.mark.parametrize("result", [None, "  ", RuntimeError("upstream")])
async def test_failed_retry_has_neutral_message(result):
    client = Client([], result)
    if isinstance(result, Exception):
        client.complete.side_effect = result
    draft = await stream_reply(client, {}, None, None)
    client.complete.assert_awaited_once()
    reply = finish_reply(draft, "", "", "", [], "")
    assert "未能生成回复" in reply and "排查" not in reply


@pytest.mark.parametrize("ticket,kind", [("REQUIREMENT", "feature"), ("feature", "feature"), ("support", "question")])
def test_non_fault_discussion(ticket, kind):
    assert declared_kind(ticket)[0] == kind
    reply = finish_reply("", "", "", "", ["涉及哪个模块？"], "")
    assert "涉及哪个模块" in reply and "排查" not in reply and "定位" not in reply


def test_fault_clarification_keeps_existing_guidance_once():
    reply = finish_reply("检查连接", "", "", "", ["断开时间？"], "", investigating_fault=True)
    assert "继续排查" in reply and "断开时间" in reply
    assert finish_reply("已收到", "", "", reply, ["其他问题？"], "", investigating_fault=True) == "已收到"


@pytest.mark.parametrize("trigger,expected", [("mention", "这次未能生成回复，请稍后再试。"), ("proactive", "")])
async def test_empty_retry_only_notifies_mentions(trigger, expected):
    client = Client([], None)
    events = []
    draft = await stream_reply(client, {}, events.append, events.append)
    assert finish_reply(draft, "", "", "", [], "", trigger=trigger) == expected
    assert not events
    client.complete.assert_awaited_once()


def test_proactive_empty_draft_cannot_publish_supplements():
    assert finish_reply("  ", "", "", "", ["哪个模块？"], "备注", trigger="proactive") == ""


async def test_proactive_recovered_answer_can_be_published():
    client = Client([], "开放接口示例")
    draft = await stream_reply(client, {}, None, None)
    assert finish_reply(draft, "", "", "", [], "", trigger="proactive") == "开放接口示例"


def test_proactive_never_appends_questionnaire():
    assert finish_reply("只补充一句。", "", "", "", ["模块？"], "记忆", trigger="proactive") == "只补充一句。"


async def test_long_direct_comment_rewritten_once_from_original_material():
    from ai.agents.AiTaskPlatform.handlers.discussion_reply import direct_proactive_reply

    class Client:
        calls = []

        async def stream(self, **options):
            self.calls.append(options)
            yield "过长" * 90 if len(self.calls) == 1 else "提交前先核对目的地。"

    client = Client()
    reply = await direct_proactive_reply(client, {"title": "下发失败"}, [("new_human", "字段为空")])
    assert reply == "提交前先核对目的地。"
    assert len(client.calls) == 2
    assert client.calls[0]["prompt"] == client.calls[1]["prompt"]
    assert "正在旁听讨论的资深工程师" in client.calls[0]["system_prompt"]

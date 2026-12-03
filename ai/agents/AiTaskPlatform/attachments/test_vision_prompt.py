"""工单截图看图口径（受约束判读）测试。

纯逻辑：不调真实 VLM。锁住三件事：
  1. 第一阶段提示词允许判读（画面类型 / 字段 / 未显示），不再是「只抄不判」；
  2. 仍保留防编造约束；
  3. 第二阶段线索分析必须引用画面描述、禁止补全「未显示」。
"""

import pytest

from ai.agents.AiTaskPlatform.attachments import parser
from ai.agents.AiTaskPlatform.attachments.parser import (
    TICKET_FIELD_GUIDE,
    TICKET_SCREEN_TYPES,
    TICKET_VISION_SYSTEM,
    _build_analysis_prompt,
    _build_vision_prompt,
)

CTX = {"title": "XQE-2 上线失败", "problem_summary": "车辆无法上轨",
       "hypotheses": ["地图不一致"], "fault_code": "1152", "robot_type": "XQE122"}


def test_system_prompt_allows_grounded_reading_and_forbids_fabrication():
    assert "受约束" in TICKET_VISION_SYSTEM
    assert "画面显示" in TICKET_VISION_SYSTEM
    assert "未显示" in TICKET_VISION_SYSTEM
    assert "禁止编造" in TICKET_VISION_SYSTEM
    # 旧口径「不诊断，不下结论」的整体禁止已退场（现在只禁无依据的结论）
    assert "不诊断，不下结论" not in TICKET_VISION_SYSTEM


def test_user_prompt_has_structured_sections():
    p = _build_vision_prompt("a.png, b.png", CTX)
    for section in ("【画面类型】", "【可见要点】", "【字段】", "【异常信号】", "【人工标注】"):
        assert section in p
    assert TICKET_SCREEN_TYPES in p
    assert "未显示" in p and "（模糊）" in p
    assert "a.png, b.png" in p


def test_user_prompt_carries_ticket_context_but_screen_is_authoritative():
    p = _build_vision_prompt("a.png", CTX)
    assert "XQE-2 上线失败" in p and "故障码：1152" in p and "车型：XQE122" in p
    assert "以图片上真实可见的为准" in p


def test_user_prompt_without_context():
    assert "（无工单背景信息）" in _build_vision_prompt("a.png", None)


def test_user_prompt_is_not_a_chat_reply_prompt():
    """工单场景读者是工程师：没有「回应用户」段，也不限 350 字（那是聊天上传口径）。"""
    p = _build_vision_prompt("a.png", CTX)
    assert "【回应】" not in p
    assert "350" not in p


def test_field_guide_covers_every_screen_type_with_fields():
    # 画面类型表里每个有字段的大类，字段指引里都要有对应条目
    for key in ("地图编辑", "区域属性", "监控大屏", "任务列表", "错误弹窗", "设备现场照", "日志截图"):
        assert key in TICKET_SCREEN_TYPES
        assert f"- {key}" in TICKET_FIELD_GUIDE


def test_analysis_prompt_must_cite_descriptions_and_not_fill_unseen():
    p = _build_analysis_prompt("a.png", CTX, "【画面类型】错误弹窗\n【字段】错误码：未显示")
    assert "【字段】错误码：未显示" in p                    # 画面描述原样带入
    assert "必须引用" in p
    assert "未显示" in p and "不得推断" in p
    assert "画面信息不足以判断" in p


# ── analyze_images 串联：两阶段都用新口径 ───────────────────

class _FakeLLM:
    def __init__(self):
        self.vision_calls, self.text_calls = [], []

    async def complete_vision(self, prompt, images, system_prompt, **kw):
        self.vision_calls.append((prompt, system_prompt))
        return "【画面类型】错误弹窗\n【字段】错误码：未显示"

    async def complete(self, prompt, system_prompt="", **kw):
        self.text_calls.append((prompt, system_prompt))
        return "画面信息不足以判断，请补充错误码截图"


async def test_analyze_images_uses_new_prompts_in_both_stages(monkeypatch):
    llm = _FakeLLM()

    async def fake_get_llm_client():
        return llm

    async def fake_read_bytes(att):
        return b"\x89PNG fake"

    import ai.core
    monkeypatch.setattr(ai.core, "get_llm_client", fake_get_llm_client, raising=False)
    monkeypatch.setattr(parser, "_read_bytes", fake_read_bytes)

    out = await parser.analyze_images(
        [{"filename": "err.png", "path": "x/err.png"}], CTX)

    assert len(llm.vision_calls) == 1 and len(llm.text_calls) == 1
    vprompt, vsys = llm.vision_calls[0]
    assert vsys == TICKET_VISION_SYSTEM
    assert "【画面类型】" in vprompt and "err.png" in vprompt
    tprompt, _ = llm.text_calls[0]
    assert "错误码：未显示" in tprompt and "不得推断" in tprompt
    assert "画面描述" in out and "线索分析" in out


async def test_analyze_images_without_images_returns_empty():
    assert await parser.analyze_images([{"filename": "a.log"}], CTX) == ""

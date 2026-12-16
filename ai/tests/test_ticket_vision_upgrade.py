"""工单附件图片分析链路：小图放大 + 路网判读提示词（与聊天上传 Vision 2.0 同步）。"""
import base64
import io

import pytest
from PIL import Image
from unittest.mock import AsyncMock, patch

from ai.agents.AiTaskPlatform.attachments import parser


def _small_png() -> bytes:
    im = Image.new("RGB", (242, 527), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class _FakeLLM:
    def __init__(self):
        self.images = None
        self.desc_prompt = None

    async def complete_vision(self, prompt, images, system_prompt=None, max_tokens=3072, temperature=0.2):
        self.images = images
        self.desc_prompt = prompt
        return "【画面类型】调度界面-地图编辑\n【字段】\n- 地图/区域名：单元13"

    async def complete(self, prompt, system_prompt=None, max_tokens=400, temperature=0.3):
        return "线索分析"


def test_ticket_vision_prompt_has_network_and_resolution_rules():
    p = parser._build_vision_prompt("a.png", {})
    assert "【路网判读】" in p
    assert "其他画面类型不要输出" in p
    assert "配置页面" in p and "聊天截图" in p and "文档表格" in p
    assert "本可直连" in p
    assert "画面不足以判断" in p
    assert "分辨率不足" in p
    assert "禁用节点" in p and "方向箭头" in p
    assert "分辨率不足" in parser.TICKET_VISION_SYSTEM


@pytest.mark.asyncio
async def test_analyze_images_upscales_small_image_before_vlm(monkeypatch):
    llm = _FakeLLM()
    monkeypatch.setattr(parser, "_read_bytes", AsyncMock(return_value=_small_png()))

    with patch("ai.core.get_llm_client", new=AsyncMock(return_value=llm)):
        out = await parser.analyze_images(
            [{"filename": "shot.png", "path": "helpdesk-comment/x/shot.png"}],
            {"title": "路线绕路"},
        )

    assert llm.images and len(llm.images) == 1
    raw = base64.b64decode(llm.images[0].split(",", 1)[1])
    im = Image.open(io.BytesIO(raw))
    assert max(im.size) == 2048   # 242×527 → 长边 2048 后再送 VLM
    assert "【路网判读】" in llm.desc_prompt
    assert "单元13" in out
    assert "线索分析" in out

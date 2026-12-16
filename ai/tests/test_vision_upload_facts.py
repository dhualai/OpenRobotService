"""上传链路集成：小图放大后送 VLM + VLM 字段写入 memory.metadata.vision_facts。"""
import base64
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image
from starlette.datastructures import Headers, UploadFile

from ai.core.memory import SessionMemory


def _small_png() -> bytes:
    im = Image.new("RGB", (242, 527), (255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class _FakeMinio:
    def create_bucket(self, _name):
        pass

    def upload_bytes(self, _content, _path, content_type=None, raise_on_error=True):
        pass

    def get_presigned_url(self, path, expires_minutes=1440):
        return f"http://minio.local/{path}"


class _FakeMgr:
    def __init__(self):
        self.mem = SessionMemory(session_id="s-upload")

    async def get_memory(self, _sid):
        return self.mem

    async def add_turn(self, _sid, role, content):
        self.mem.turns.append({"role": role, "content": content})
        return self.mem

    async def save_memory(self, _mem):
        pass


class _FakeLLM:
    def __init__(self):
        self.images = None
        self.prompt = None

    def stream_vision(self, prompt, images, system_prompt=None, max_tokens=3072, temperature=0.3):
        self.images = images
        self.prompt = prompt

        async def _gen():
            yield "【画面类型】错误弹窗\n"
            yield "【可见要点】错误码 4201，车型 XQE-169\n"
            yield "【字段】\n- 错误码：4201\n- 车型：XQE-169\n"
            yield "【回应】截图已看到，重点信息记下了。"
        return _gen()


@pytest.mark.asyncio
async def test_upload_upscales_image_and_stores_vision_facts():
    from ai.api import router as ai_router

    mgr = _FakeMgr()
    llm = _FakeLLM()
    cfg = SimpleNamespace(vision_base_url="http://vlm", vision_api_key="k", minio_bucket="b")
    uf = UploadFile(filename="shot.png", file=io.BytesIO(_small_png()),
                    headers=Headers({"content-type": "image/png"}))

    with patch("ai.core.minio_client.minio_client", _FakeMinio()), \
         patch.object(ai_router, "get_memory_manager", new=AsyncMock(return_value=mgr)), \
         patch("ai.core.get_llm_client", new=AsyncMock(return_value=llm)), \
         patch.object(ai_router, "get_ai_config", return_value=cfg), \
         patch.object(ai_router, "_current_user_from_header", return_value=("tester", False)):
        events = []
        async for ev in ai_router._upload_events("s-upload", [uf], "", ""):
            events.append(ev)

    # VLM 收到的是放大后的图（242×527 → 长边 2048）
    assert llm.images and len(llm.images) == 1
    raw = base64.b64decode(llm.images[0].split(",", 1)[1])
    im = Image.open(io.BytesIO(raw))
    assert max(im.size) == 2048

    # 字段写入 memory.metadata.vision_facts（供诊断检索使用）
    facts = mgr.mem.metadata.get("vision_facts") or []
    assert len(facts) == 1
    assert facts[0]["screen_type"] == "错误弹窗"
    assert facts[0]["fields"]["错误码"] == "4201"
    assert facts[0]["error_codes"] == ["4201"]
    assert "4201" in facts[0]["search_query"]
    assert "XQE-169" in facts[0]["search_query"]
    assert facts[0]["upload_message"] in mgr.mem.turns[0]["content"]
    # 对话轮内容保留完整结构化描述（含字段），供主模型阅读
    assert "【字段】" in mgr.mem.turns[0]["content"]
    assert "【回应】" not in mgr.mem.turns[0]["content"]
    # 回执保留【回应】
    assert "截图已看到" in mgr.mem.turns[1]["content"]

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
        self.calls = []

    async def complete_vision(self, prompt, images, system_prompt=None, max_tokens=3072, temperature=0.3):
        self.images = images
        self.prompt = prompt
        self.calls.append((prompt, list(images)))
        return (
            "【画面类型】错误弹窗\n"
            "【可见要点】错误码 4201，车型 XQE-169\n"
            "【字段】\n- 错误码：4201\n- 车型：XQE-169\n"
            "【回应】截图已看到，重点信息记下了。"
        )


@pytest.mark.asyncio
async def test_upload_upscales_image_and_stores_vision_facts():
    from ai.api import router as ai_router

    mgr = _FakeMgr()
    llm = _FakeLLM()
    cfg = SimpleNamespace(vision_base_url="http://vlm", vision_api_key="k", minio_bucket="b")
    uf = UploadFile(
        filename="shot.png", file=io.BytesIO(_small_png()), headers=Headers({"content-type": "image/png"})
    )

    with (
        patch("ai.core.minio_client.minio_client", _FakeMinio()),
        patch.object(ai_router, "get_memory_manager", new=AsyncMock(return_value=mgr)),
        patch("ai.core.get_llm_client", new=AsyncMock(return_value=llm)),
        patch.object(ai_router, "get_ai_config", return_value=cfg),
        patch.object(ai_router, "_current_user_from_header", return_value=("tester", False)),
    ):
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
    # 纯图片上传也要产出主诊断查询（带着画面字段进入主模型分析）
    mw = [e for e in events if e["event"] == "memory_written"][0]
    assert "错误弹窗" in mw["diagnosis_query"]
    assert "4201" in mw["diagnosis_query"]
    assert "分析" in mw["diagnosis_query"]


def test_build_image_only_query():
    from ai.api.router import _build_image_only_query

    assert _build_image_only_query("", {}) == ""
    assert _build_image_only_query("   ", {}) == ""
    q = _build_image_only_query(
        "【画面类型】错误弹窗\n【可见要点】错误码 4201",
        {"screen_type": "错误弹窗", "fields": {"错误码": "4201"}},
    )
    assert "错误弹窗" in q and "4201" in q and "分析" in q
    # 字段没抽出来时退化为画面要点文本，仍要触发分析
    q2 = _build_image_only_query("【可见要点】弹窗提示保存失败", {})
    assert "保存失败" in q2 and "分析" in q2


@pytest.mark.asyncio
async def test_upload_image_only_runs_main_diagnosis_sse():
    """只发图片不带文字：VLM 描述后接主诊断流转，SSE 输出诊断回答。"""
    from ai.api import router as ai_router

    class _DoubleLLM(_FakeLLM):
        async def complete_vision(self, prompt, images, system_prompt=None, max_tokens=3072, temperature=0.3):
            self.images = images
            self.prompt = prompt
            self.calls.append((prompt, list(images)))
            if "shot1.png" in prompt:
                return (
                    "【画面类型】错误弹窗\n"
                    "【可见要点】错误码 4201，车型 XQE-169\n"
                    "【字段】\n- 错误码：4201\n- 车型：XQE-169\n"
                    "【回应】第一张图记下了。"
                )
            return (
                "【画面类型】配置页面\n"
                "【可见要点】页面：地图配置，保存失败提示\n"
                "【字段】\n- 页面/功能名：地图配置\n"
                "【回应】第二张图记下了。"
            )

    class _FakePipeline:
        def __init__(self):
            self.queries = []

        async def run_stream(self, request):
            self.queries.append(request.query)
            yield {"event": "status", "data": {"stage": "analyzing", "round": 1}}
            yield {"event": "token", "data": "根据截图，错误码 4201 可能是"}
            yield {"event": "token", "data": "车辆定位模块异常，先检查……"}
            yield {
                "event": "result",
                "data": {
                    "message": "根据截图，错误码 4201 可能是车辆定位模块异常，先检查……",
                    "action": "answer",
                },
            }

    mgr = _FakeMgr()
    llm = _DoubleLLM()
    cfg = SimpleNamespace(vision_base_url="http://vlm", vision_api_key="k", minio_bucket="b")
    files = [
        UploadFile(
            filename=f"shot{i}.png",
            file=io.BytesIO(_small_png()),
            headers=Headers({"content-type": "image/png"}),
        )
        for i in (1, 2)
    ]
    fake_pipeline = _FakePipeline()
    with (
        patch("ai.core.minio_client.minio_client", _FakeMinio()),
        patch.object(ai_router, "get_memory_manager", new=AsyncMock(return_value=mgr)),
        patch("ai.core.get_llm_client", new=AsyncMock(return_value=llm)),
        patch.object(ai_router, "get_pipeline", new=AsyncMock(return_value=fake_pipeline)),
        patch.object(ai_router, "get_ai_config", return_value=cfg),
        patch.object(ai_router, "_current_user_from_header", return_value=("tester", False)),
    ):
        resp = await ai_router.upload_files(
            session_id="s-upload",
            files=files,
            message="",
            language="",
            web_search="0",
            skill_id="",
            attachment_object_path="",
            authorization="Bearer x",
            accept="text/event-stream",
        )
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
        body = "".join(chunks)

    assert len(llm.calls) == 2, "两张图片必须分别调用 VLM 分析"
    assert all(len(imgs) == 1 for _p, imgs in llm.calls)
    assert fake_pipeline.queries, "纯图片上传必须触发主诊断"
    q = fake_pipeline.queries[0]
    # 两张图的画面字段都要进入主诊断检索词
    assert "错误弹窗" in q and "4201" in q
    assert "配置页面" in q and "地图配置" in q
    # 两张图的描述都要写入上传轮，供主模型阅读
    upload_turn = mgr.mem.turns[0]["content"]
    assert "shot1.png" in upload_turn and "shot2.png" in upload_turn
    assert "错误码 4201" in upload_turn and "地图配置" in upload_turn
    assert "根据截图，错误码 4201 可能是" in body
    assert "event: result" in body
    assert '"message": "根据截图，错误码 4201 可能是车辆定位模块异常，先检查……"' in body

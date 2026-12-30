"""流式问答后端依赖导入失败时，必须返回 SSE error 事件而不是 200 空流。

回归工单 #1550：AI 进程缺少 PyJWT 时，sse() 在首个 yield 前抛
ModuleNotFoundError，Starlette 已发出 200 响应头，前端收不到任何事件，
气泡停在「思考中…」。
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

import ai.api.router as router_mod


def test_ask_stream_emits_error_when_backend_deps_import_fails(monkeypatch):
    app = FastAPI()
    app.include_router(router_mod.qa_router)
    app.dependency_overrides[router_mod.get_pipeline] = lambda: object()
    monkeypatch.setattr(router_mod, "_current_user", lambda _req: ("u-test", False))

    def boom():
        raise ModuleNotFoundError("No module named 'jwt'")

    monkeypatch.setattr(router_mod, "_load_backend_chat_deps", boom)
    with TestClient(app) as client:
        resp = client.post(
            "/api/ai/qa/ask/stream",
            json={"session_id": "sess_init_err", "query": "你好"},
        )
    assert resp.status_code == 200
    body = resp.text
    assert "event: error" in body
    assert "jwt" in body
    assert "token" not in body

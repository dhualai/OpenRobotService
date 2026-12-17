"""摇人吧 Skill 生成文件的鉴权下载测试。"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.database import get_async_db
from app.modules.call.api.auth import get_current_active_user_from_token

_BACKEND = Path(__file__).resolve().parent.parent
_MODULE_PATH = _BACKEND / "app" / "modules" / "call" / "api" / "artifact.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("_call_artifact_under_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    def __init__(self, data: bytes):
        self.data = data

    def stream(self, amt: int):
        for index in range(0, len(self.data), amt):
            yield self.data[index:index + amt]

    def close(self):
        pass

    def release_conn(self):
        pass


class _FakeMinio:
    def __init__(self, data: bytes):
        self.data = data
        self.client = self

    def get_file_info(self, object_path: str):
        return SimpleNamespace(size=len(self.data), content_type="application/json")

    def get_object(self, bucket, object_name, offset=0, length=None):
        end = offset + length if length is not None else len(self.data)
        return _FakeResponse(self.data[offset:end])


@pytest.fixture
def artifact_api(monkeypatch):
    module = _load_module()
    data = b'{"maps": []}\n'
    fake = _FakeMinio(data)
    monkeypatch.setattr(module, "minio_client", fake)
    import app.utils.attachment_proxy as proxy
    monkeypatch.setattr(proxy, "minio_client", fake)

    artifact_id = "a" * 32
    metadata = json.dumps({"artifacts": [{
        "id": artifact_id,
        "name": "landmark.json",
        "content_type": "application/json",
        "size": len(data),
        "sha256": "b" * 64,
        "skill": "usp_to_keti_landmark",
    }]})
    message = SimpleNamespace(id=10, conversation_id=1, metadata_=json.dumps(metadata))
    conversation = SimpleNamespace(id=1, user_id="1", is_deleted=False)
    current = {"id": 1, "permissions": []}

    async def get_message(db, message_id):
        return message if message_id == 10 else None

    async def get_conversation(db, conversation_id):
        return conversation if conversation_id == 1 else None

    monkeypatch.setattr(module, "MessageService", SimpleNamespace(get_message=get_message))
    monkeypatch.setattr(module, "ConversationService", SimpleNamespace(get_conversation=get_conversation))

    app = FastAPI()
    app.include_router(module.router)

    async def get_db():
        yield None

    app.dependency_overrides[get_async_db] = get_db
    app.dependency_overrides[get_current_active_user_from_token] = lambda: current
    with TestClient(app) as client:
        yield client, current, artifact_id, message


def test_owner_can_download_with_attachment_headers(artifact_api):
    client, _, artifact_id, _ = artifact_api
    response = client.get(f"/artifacts/10/{artifact_id}")
    assert response.status_code == 200
    assert response.content == b'{"maps": []}\n'
    assert response.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"


def test_other_user_gets_404(artifact_api):
    client, current, artifact_id, _ = artifact_api
    current["id"] = 2
    assert client.get(f"/artifacts/10/{artifact_id}").status_code == 404


def test_admin_can_download(artifact_api):
    client, current, artifact_id, _ = artifact_api
    current.update({"id": 2, "permissions": ["admin"]})
    assert client.get(f"/artifacts/10/{artifact_id}").status_code == 200


def test_anonymous_gets_401(artifact_api):
    client, _, artifact_id, _ = artifact_api
    client.app.dependency_overrides.pop(get_current_active_user_from_token)
    assert client.get(f"/artifacts/10/{artifact_id}").status_code == 401


def test_missing_artifact_metadata_gets_404(artifact_api):
    client, _, artifact_id, message = artifact_api
    message.metadata_ = json.dumps({"artifacts": []})
    assert client.get(f"/artifacts/10/{artifact_id}").status_code == 404


def test_invalid_artifact_id_gets_404(artifact_api):
    client, _, _, _ = artifact_api
    assert client.get("/artifacts/10/not-a-uuid").status_code == 404

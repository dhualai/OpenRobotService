# -*- coding: utf-8 -*-
"""摇人吧 Skill：USP 地图 JSON → 科钛二维码地图。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ai.agents.AiDiagnosisPlatform.skills import (
    Artifact,
    SkillContext,
    SkillError,
    SkillRegistry,
    SkillResult,
    UspToKetiLandmarkSkill,
)
from ai.agents.AiDiagnosisPlatform.skills.usp_to_keti_landmark import (
    convert_usp_map_to_landmark,
)


def _source(points, maps=1):
    return {
        "maps": [
            {"content": {"points": list(points)}}
            for _ in range(maps)
        ]
    }


def test_convert_preserves_ids_and_coordinates():
    source = _source([
        {"qrCodeId": "3001", "x": 0, "y": 0},
        {"qrCodeId": 3002, "x": -1.25, "y": 3.5},
    ])
    result, count = convert_usp_map_to_landmark(source)
    assert count == 2
    assert result == {
        "maps": [{
            "id": 1,
            "info": "qr_code_map",
            "sections": [{
                "id": 1,
                "landmarks": [
                    {"id": 3001, "x": 0, "y": 0},
                    {"id": 3002, "x": -1.25, "y": 3.5},
                ],
            }],
        }]
    }


def test_convert_merges_all_map_units_in_order():
    source = {
        "maps": [
            {"content": {"points": [{"qrCodeId": "3001", "x": 0, "y": 0}]}},
            {"content": {"points": [{"qrCodeId": "3002", "x": 1, "y": 2}]}},
        ]
    }
    result, count = convert_usp_map_to_landmark(source)
    assert count == 2
    assert result["maps"][0]["sections"][0]["landmarks"] == [
        {"id": 3001, "x": 0, "y": 0},
        {"id": 3002, "x": 1, "y": 2},
    ]


def test_convert_numeric_string_drops_leading_zero():
    result, count = convert_usp_map_to_landmark(
        _source([{"qrCodeId": "001", "x": 1, "y": 2}])
    )
    assert count == 1
    assert result["maps"][0]["sections"][0]["landmarks"][0]["id"] == 1


@pytest.mark.parametrize(
    "source, message",
    [
        ([], "顶层"),
        ({}, "maps"),
        ({"maps": []}, "maps"),
        ({"maps": [{"content": {}}]}, "points"),
        ({"maps": [{"content": {"points": [{"qrCodeId": 1, "x": 0}]}}]}, "缺少字段"),
        ({"maps": [{"content": {"points": [{"qrCodeId": 1, "x": "0", "y": 0}]}}]}, "有限数字"),
        ({"maps": [{"content": {"points": [{"qrCodeId": "A-001", "x": 0, "y": 0}]}}]}, "有效数字"),
        ({"maps": [{"content": {"points": [
            {"qrCodeId": 1, "x": 0, "y": 0},
            {"qrCodeId": "1", "x": 1, "y": 1},
        ]}}]}, "重复"),
    ],
)
def test_convert_rejects_invalid_source(source, message):
    with pytest.raises(SkillError) as error:
        convert_usp_map_to_landmark(source)
    assert message in str(error.value)


def test_skill_match_requires_intent_json_and_owner():
    skill = UspToKetiLandmarkSkill()
    attachment = {"filename": "1.json", "object_path": "helpdesk/sess/1.json", "uploaded_by": "alice"}
    assert skill.matches(SkillContext("s", "alice", "帮我把地图转换为科钛二维码地图", [attachment]))
    assert skill.matches(SkillContext("s", "alice", "处理一下科钛二维码地图", [attachment]))
    assert skill.matches(SkillContext("s", "alice", "科钛的二维码地图怎么转换", [attachment]))
    assert not skill.matches(SkillContext("s", "alice", "只说了科钛", [attachment]))
    assert not skill.matches(SkillContext("s", "alice", "只说了二维码地图", [attachment]))
    assert not skill.matches(SkillContext("s", "alice", "你好", [attachment]))
    assert not skill.matches(SkillContext("s", "alice", "转换地图", [{"filename": "a.txt", "object_path": "helpdesk/a.txt"}]))
    assert not skill.matches(SkillContext("s", "bob", "转换地图", [attachment]))
    # 选择器显式指定 skill_id 时，不要求 query 命中关键词
    assert skill.matches(SkillContext("s", "alice", "", [attachment], skill_id="usp_to_keti_landmark"))


def test_explicit_attachment_path_selects_exact_file():
    skill = UspToKetiLandmarkSkill()
    attachments = [
        {"filename": "old.json", "object_path": "helpdesk/s/old.json", "size": 10, "uploaded_by": "alice"},
        {"filename": "1.json", "object_path": "helpdesk/s/1.json", "size": 20, "uploaded_by": "alice"},
    ]
    context = SkillContext(
        "s", "alice", "", attachments,
        skill_id="usp_to_keti_landmark",
        attachment_object_path="helpdesk/s/1.json",
    )
    assert skill._select_attachment(context)["object_path"] == "helpdesk/s/1.json"

    invalid = SkillContext(
        "s", "alice", "", attachments,
        skill_id="usp_to_keti_landmark",
        attachment_object_path="helpdesk/s/missing.json",
    )
    with pytest.raises(SkillError, match="指定的地图附件不可用"):
        skill._select_attachment(invalid)


def test_registry_manifest_exposes_selector_metadata():
    skill = UspToKetiLandmarkSkill()
    manifest = skill.manifest()
    assert manifest.id == "usp_to_keti_landmark"
    assert manifest.title == "USP 地图转科钛二维码地图"
    assert manifest.scene == "call"
    assert manifest.enabled is True
    assert manifest.requires_attachment is True
    assert manifest.accepted_extensions == (".json",)
    assert manifest.max_file_size == 10 * 1024 * 1024
    assert manifest.prompt_example

    registry = SkillRegistry()
    registry.register(skill)
    manifests = registry.list_manifests(scene="call")
    assert manifests == [manifest.to_public()]


@pytest.mark.asyncio
async def test_registry_dispatch_explicit_uses_skill_id():
    class _Skill(UspToKetiLandmarkSkill):
        async def run(self, context):
            return SkillResult(message=f"selected:{context.skill_id}:{context.invocation_source}")

    registry = SkillRegistry()
    skill = _Skill()
    registry.register(skill)
    result = await registry.dispatch_explicit(SkillContext(
        "s", "alice", "普通文本", [],
        skill_id="usp_to_keti_landmark",
        invocation_source="selector",
    ))
    assert result is not None
    assert result.message == "selected:usp_to_keti_landmark:selector"

    with pytest.raises(SkillError, match="不存在或已下线"):
        await registry.dispatch_explicit(SkillContext("s", "alice", "", [], skill_id="missing"))


@pytest.mark.asyncio
async def test_qa_skills_endpoint_returns_public_manifests(monkeypatch):
    from ai.api import router as ai_router

    monkeypatch.setattr(ai_router, "_current_user", lambda request: ("alice", False))
    result = await ai_router.list_qa_skills(SimpleNamespace(headers={}))
    assert result["code"] == 0
    skills = result["data"]["skills"]
    assert len(skills) == 1
    assert skills[0]["id"] == "usp_to_keti_landmark"
    assert "object_path" not in skills[0]
    assert "max_file_size" in skills[0]


@pytest.mark.asyncio
async def test_qa_skills_endpoint_requires_login(monkeypatch):
    from ai.api import router as ai_router
    from fastapi import HTTPException

    monkeypatch.setattr(ai_router, "_current_user", lambda request: ("", False))
    with pytest.raises(HTTPException) as error:
        await ai_router.list_qa_skills(SimpleNamespace(headers={}))
    assert error.value.status_code == 401


class _FakeResponse:
    def __init__(self, data: bytes):
        self.data = data
        self.closed = False
        self.released = False

    def read(self, size):
        return self.data[:size]

    def close(self):
        self.closed = True

    def release_conn(self):
        self.released = True


class _FakeMinio:
    def __init__(self, data: bytes):
        self.data = data
        self.uploaded = []
        self.response = _FakeResponse(data)
        self.client = self

    def stat_object(self, bucket, key):
        return SimpleNamespace(size=len(self.data))

    def get_object(self, bucket, key):
        return self.response

    def upload_bytes(self, data, object_path, content_type, raise_on_error=False):
        self.uploaded.append((data, object_path, content_type, raise_on_error))
        return True


@pytest.mark.asyncio
async def test_skill_run_generates_downloadable_artifact(monkeypatch):
    source = _source([{"qrCodeId": "3001", "x": 0, "y": 0}])
    raw = json.dumps(source).encode("utf-8")
    fake = _FakeMinio(raw)
    monkeypatch.setattr(
        "ai.agents.AiDiagnosisPlatform.skills.usp_to_keti_landmark.minio_client",
        fake,
    )
    monkeypatch.setattr(
        "ai.agents.AiDiagnosisPlatform.skills.usp_to_keti_landmark.get_ai_config",
        lambda: SimpleNamespace(minio_bucket="helpdesk"),
    )
    context = SkillContext(
        session_id="sess_1",
        username="alice",
        query="帮我把这个地图转换为科钛车端的二维码地图",
        attachments=[{
            "filename": "1.json",
            "object_path": "helpdesk/sess_1/1.json",
            "size": len(raw),
            "uploaded_by": "alice",
        }],
    )
    result = await UspToKetiLandmarkSkill().run(context)
    assert "已转换为科钛车端二维码地图" in result.message
    assert len(result.artifacts) == 1
    public = result.artifacts[0].to_public()
    assert public["name"] == "landmark.json"
    assert public["landmark_count"] == 1
    assert "object_path" not in public
    assert fake.uploaded[0][1].startswith("helpdesk/artifacts/qr_map/")
    assert fake.uploaded[0][1].endswith(".json")
    assert fake.response.closed and fake.response.released


@pytest.mark.asyncio
async def test_registry_returns_none_when_no_skill_matches():
    registry = SkillRegistry()
    registry.register(UspToKetiLandmarkSkill())
    result = await registry.dispatch(SkillContext("s", "alice", "你好", []))
    assert result is None


@pytest.mark.asyncio
async def test_pipeline_skill_branch_emits_artifacts(monkeypatch):
    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AgentState,
        AiDiagnosisPlatform,
        DiagnosisRequest,
    )

    memory = SimpleNamespace(
        session_id="sess_1",
        turns=[],
        metadata={"agent_state": {"attachments": []}},
    )

    class _MemoryManager:
        max_turns = 10

        async def add_turn(self, session_id, role, content):
            return memory

    pipeline = object.__new__(AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()

    async def _finalize(session_id, state, thinking, action, message, streaming=False):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _finalize
    artifact = Artifact(
        id="a" * 32,
        name="landmark.json",
        content_type="application/json",
        size=10,
        sha256="b" * 64,
        skill="usp_to_keti_landmark",
    )

    async def _dispatch(context):
        return SkillResult(message="转换完成", artifacts=[artifact])

    monkeypatch.setattr(
        "ai.agents.AiDiagnosisPlatform.skills.skill_registry.dispatch",
        _dispatch,
    )
    request = DiagnosisRequest(session_id="sess_1", query="转换地图", created_by="alice")
    state = AgentState(session_id="sess_1")
    events = [event async for event in pipeline._agent_think_stream(request, state, memory)]
    assert events[0]["event"] == "status"
    assert events[1] == {"event": "token", "data": "转换完成"}
    assert events[-1]["event"] == "result"
    assert events[-1]["data"]["artifacts"][0]["id"] == artifact.id

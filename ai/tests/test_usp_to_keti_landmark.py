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
    return {"maps": [{"content": {"points": list(points)}} for _ in range(maps)]}


def test_convert_preserves_ids_and_coordinates():
    source = _source(
        [
            {"qrCodeId": "3001", "x": 0, "y": 0},
            {"qrCodeId": 3002, "x": -1.25, "y": 3.5},
        ]
    )
    result, count = convert_usp_map_to_landmark(source)
    assert count == 2
    assert result == {
        "maps": [
            {
                "id": 1,
                "info": "qr_code_map",
                "sections": [
                    {
                        "id": 1,
                        "landmarks": [
                            {"id": 3001, "x": 0, "y": 0},
                            {"id": 3002, "x": -1.25, "y": 3.5},
                        ],
                    }
                ],
            }
        ]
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
    result, count = convert_usp_map_to_landmark(_source([{"qrCodeId": "001", "x": 1, "y": 2}]))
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
        (
            {
                "maps": [
                    {
                        "content": {
                            "points": [
                                {"qrCodeId": 1, "x": 0, "y": 0},
                                {"qrCodeId": "1", "x": 1, "y": 1},
                            ]
                        }
                    }
                ]
            },
            "重复",
        ),
    ],
)
def test_convert_rejects_invalid_source(source, message):
    with pytest.raises(SkillError) as error:
        convert_usp_map_to_landmark(source)
    assert message in str(error.value)


def test_skill_available_requires_json_and_owner():
    """1204：技能只判断前置条件（本人 .json 附件）；是否调用由 LLM 规划器决定。"""
    skill = UspToKetiLandmarkSkill()
    attachment = {"filename": "1.json", "object_path": "helpdesk/sess/1.json", "uploaded_by": "alice"}
    assert skill.available(SkillContext("s", "alice", "随便说点什么", [attachment]))
    assert skill.available(SkillContext("s", "alice", "", [attachment]))
    assert not skill.available(SkillContext("s", "alice", "转换地图", []))
    assert not skill.available(
        SkillContext("s", "alice", "转换地图", [{"filename": "a.txt", "object_path": "helpdesk/a.txt"}])
    )
    assert not skill.available(SkillContext("s", "bob", "转换地图", [attachment]))


def test_skill_exposes_planner_tool_schema():
    schema = UspToKetiLandmarkSkill().planner_tool_schema()
    assert schema and schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "usp_to_keti_landmark"
    assert "转换" in fn["description"]
    assert fn["parameters"]["required"] == []


def test_explicit_attachment_path_selects_exact_file():
    """选择器指定附件路径时，必须精确使用该附件，不能回退到最后一个候选。"""
    skill = UspToKetiLandmarkSkill()
    attachments = [
        {"filename": "old.json", "object_path": "helpdesk/s/old.json", "size": 10, "uploaded_by": "alice"},
        {"filename": "1.json", "object_path": "helpdesk/s/1.json", "size": 20, "uploaded_by": "alice"},
    ]
    context = SkillContext(
        "s",
        "alice",
        "",
        attachments,
        skill_id="usp_to_keti_landmark",
        attachment_object_path="helpdesk/s/1.json",
    )
    assert skill._select_attachment(context)["object_path"] == "helpdesk/s/1.json"

    invalid = SkillContext(
        "s",
        "alice",
        "",
        attachments,
        skill_id="usp_to_keti_landmark",
        attachment_object_path="helpdesk/s/missing.json",
    )
    with pytest.raises(SkillError, match="指定的地图附件不可用"):
        skill._select_attachment(invalid)


def test_registry_manifest_exposes_selector_metadata():
    """能力列表 API 依赖 manifest 暴露选择器展示与前置校验所需元数据。"""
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
async def test_registry_dispatch_explicit_checks_availability_and_runs():
    """显式调度仍必须满足前置条件；满足时按 selector 来源执行。"""

    class _Skill(UspToKetiLandmarkSkill):
        async def run(self, context):
            return SkillResult(message=f"selected:{context.skill_id}:{context.invocation_source}")

    registry = SkillRegistry()
    skill = _Skill()
    registry.register(skill)

    attachment = {"filename": "1.json", "object_path": "helpdesk/s/1.json", "uploaded_by": "alice"}
    result = await registry.dispatch_explicit(
        SkillContext(
            "s",
            "alice",
            "普通文本",
            [attachment],
            skill_id="usp_to_keti_landmark",
            invocation_source="selector",
        )
    )
    assert result is not None
    assert result.message == "selected:usp_to_keti_landmark:selector"

    with pytest.raises(SkillError, match="该 Skill 当前不可用"):
        await registry.dispatch_explicit(
            SkillContext(
                "s",
                "alice",
                "普通文本",
                [],
                skill_id="usp_to_keti_landmark",
                invocation_source="selector",
            )
        )

    with pytest.raises(SkillError, match="不存在或已下线"):
        await registry.dispatch_explicit(SkillContext("s", "alice", "", [], skill_id="missing"))


@pytest.mark.asyncio
async def test_qa_skills_endpoint_returns_public_manifests(monkeypatch):
    from ai.api import router as ai_router

    monkeypatch.setattr(ai_router, "_current_user", lambda request: ("alice", False))
    result = await ai_router.list_qa_skills(SimpleNamespace(headers={}))
    assert result["code"] == 0
    skills = result["data"]["skills"]
    ids = {item["id"] for item in skills}
    assert {"usp_to_keti_landmark", "usp_version_lookup"} <= ids
    landmark = next(item for item in skills if item["id"] == "usp_to_keti_landmark")
    assert "object_path" not in landmark
    assert "max_file_size" in landmark


@pytest.mark.asyncio
async def test_qa_skills_endpoint_requires_login(monkeypatch):
    from fastapi import HTTPException

    from ai.api import router as ai_router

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
        attachments=[
            {
                "filename": "1.json",
                "object_path": "helpdesk/sess_1/1.json",
                "size": len(raw),
                "uploaded_by": "alice",
            }
        ],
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
async def test_registry_planner_tools_filters_by_availability():
    """规划器工具列表只暴露前置条件满足的技能（1204）。"""
    registry = SkillRegistry()
    registry.register(UspToKetiLandmarkSkill())
    no_attachment = SkillContext("s", "alice", "转换地图", [])
    assert registry.planner_tools(no_attachment) == []
    attachment = {"filename": "1.json", "object_path": "helpdesk/sess/1.json", "uploaded_by": "alice"}
    tools = registry.planner_tools(SkillContext("s", "alice", "转换地图", [attachment]))
    assert [t["function"]["name"] for t in tools] == ["usp_to_keti_landmark"]
    assert registry.get("usp_to_keti_landmark") is not None
    assert registry.names() == {"usp_to_keti_landmark"}


@pytest.mark.asyncio
async def test_plan_tools_exposes_skill_only_when_attachment_present(monkeypatch):
    """规划器工具目录按附件前置条件动态包含技能；LLM 选中后 plan 带技能名。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm

    captured: dict = {}

    class _FakeLLM:
        async def complete_with_tools(self, tools=None, prompt=None, system_prompt=None, **kwargs):
            captured["tools"] = tools or []
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "diagnosis"}},
                    {"name": "usp_to_keti_landmark", "arguments": {}},
                ]
            }

    async def _fake_get_intent_client():
        return _FakeLLM()

    import ai.core as ai_core

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_get_intent_client)
    pipe = object.__new__(pm.AiDiagnosisPlatform)
    req = pm.DiagnosisRequest(session_id="s", query="帮我把这个地图转成科钛格式", created_by="alice")
    state = pm.AgentState(session_id="s")

    mem = SimpleNamespace(turns=[], metadata={"agent_state": {"attachments": []}})
    await pipe._plan_tools(req, state, mem)
    names = [t["function"]["name"] for t in captured["tools"]]
    assert "usp_to_keti_landmark" not in names

    attachment = {"filename": "1.json", "object_path": "helpdesk/sess/1.json", "uploaded_by": "alice"}
    mem2 = SimpleNamespace(turns=[], metadata={"agent_state": {"attachments": [attachment]}})
    intent, plan = await pipe._plan_tools(req, state, mem2)
    names = [t["function"]["name"] for t in captured["tools"]]
    assert "usp_to_keti_landmark" in names
    assert intent == "diagnosis"
    assert any(n == "usp_to_keti_landmark" for n, _a in plan)
    assert pm._TOOL_STATUS_LABELS["usp_to_keti_landmark"] == "地图转换中…"


@pytest.mark.asyncio
async def test_pipeline_runs_skill_selected_by_planner(monkeypatch):
    """规划器选中技能 → 执行技能、发过程状态、带 artifacts 收尾（1204）。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm
    from ai.agents.AiDiagnosisPlatform.skills import skill_registry

    memory = SimpleNamespace(
        session_id="sess_1",
        turns=[],
        metadata={"agent_state": {"attachments": []}},
    )

    class _MemoryManager:
        max_turns = 10

        async def add_turn(self, session_id, role, content):
            return memory

    artifact = Artifact(
        id="a" * 32,
        name="landmark.json",
        content_type="application/json",
        size=10,
        sha256="b" * 64,
        skill="usp_to_keti_landmark",
    )

    class _FakeSkill:
        name = "usp_to_keti_landmark"
        status_label = "地图转换中…"

        async def run(self, context):
            return SkillResult(message="转换完成", artifacts=[artifact])

    fake_skill = _FakeSkill()
    monkeypatch.setattr(skill_registry, "get", lambda name: fake_skill if name == fake_skill.name else None)
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")

    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()

    async def _fake_plan(request, state, mem):
        return "diagnosis", [("usp_to_keti_landmark", {})]

    pipeline._plan_tools = _fake_plan

    async def _finalize(session_id, state, thinking, action, message, streaming=False):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _finalize

    request = pm.DiagnosisRequest(session_id="sess_1", query="把这个地图转成科钛格式", created_by="alice")
    state = pm.AgentState(session_id="sess_1")
    events = [event async for event in pipeline._agent_think_stream(request, state, memory)]
    statuses = [e for e in events if e["event"] == "status"]
    skill_status = [e for e in statuses if e["data"].get("stage") == "tool_running"]
    assert skill_status and skill_status[0]["data"]["label"] == "地图转换中…"
    assert {"event": "token", "data": "转换完成"} in events
    assert events[-1]["event"] == "result"
    assert events[-1]["data"]["artifacts"][0]["id"] == artifact.id


@pytest.mark.asyncio
async def test_pipeline_runs_explicit_selector_skill_without_planner(monkeypatch):
    """前端选择器 skill_id → 直接显式执行，不进入 LLM 规划器。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm
    from ai.agents.AiDiagnosisPlatform.skills import skill_registry

    memory = SimpleNamespace(
        session_id="sess_1",
        turns=[],
        metadata={"agent_state": {"attachments": []}},
    )

    class _MemoryManager:
        max_turns = 10

        async def add_turn(self, session_id, role, content):
            return memory

    artifact = Artifact(
        id="c" * 32,
        name="landmark.json",
        content_type="application/json",
        size=10,
        sha256="d" * 64,
        skill="usp_to_keti_landmark",
    )

    class _FakeSkill:
        name = "usp_to_keti_landmark"
        status_label = "地图转换中…"

        def is_available(self, context):
            return True

        async def run(self, context):
            return SkillResult(message="选择器转换完成", artifacts=[artifact])

    fake_skill = _FakeSkill()
    monkeypatch.setattr(skill_registry, "get", lambda name: fake_skill if name == fake_skill.name else None)

    async def _unexpected_plan(request, state, mem):
        raise AssertionError("显式选择器调用不应进入规划器")

    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()
    pipeline._plan_tools = _unexpected_plan

    async def _finalize(session_id, state, thinking, action, message, streaming=False):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _finalize
    request = pm.DiagnosisRequest(
        session_id="sess_1",
        query="转换地图",
        created_by="alice",
        skill_id="usp_to_keti_landmark",
        attachment_object_path="helpdesk/sess_1/1.json",
    )
    state = pm.AgentState(session_id="sess_1")
    events = [event async for event in pipeline._agent_think_stream(request, state, memory)]
    statuses = [e for e in events if e["event"] == "status"]
    assert statuses and statuses[0]["data"]["label"] == "地图转换中…"
    assert {"event": "token", "data": "选择器转换完成"} in events
    assert events[-1]["event"] == "result"
    assert events[-1]["data"]["artifacts"][0]["id"] == artifact.id


@pytest.mark.asyncio
async def test_pipeline_real_skill_generates_artifact(monkeypatch):
    """真实技能接入 pipeline：附件→转换→status→result.artifacts 全链路。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm
    from ai.config import get_ai_config

    source = _source([{"qrCodeId": 3001, "x": 0, "y": 0}])
    raw = json.dumps(source).encode("utf-8")
    fake = _FakeMinio(raw)
    monkeypatch.setattr(
        "ai.agents.AiDiagnosisPlatform.skills.usp_to_keti_landmark.minio_client",
        fake,
    )
    bucket = get_ai_config().minio_bucket
    attachment = {
        "filename": "1.json",
        "object_path": f"{bucket}/sess/1.json",
        "uploaded_by": "alice",
        "size": len(raw),
    }
    memory = SimpleNamespace(
        session_id="sess_1",
        turns=[],
        metadata={"agent_state": {"attachments": [attachment]}},
    )

    class _MemoryManager:
        max_turns = 10

        async def add_turn(self, session_id, role, content):
            return memory

    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()

    async def _fake_plan(request, state, mem):
        return "diagnosis", [("usp_to_keti_landmark", {})]

    pipeline._plan_tools = _fake_plan

    async def _finalize(session_id, state, thinking, action, message, streaming=False):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _finalize
    request = pm.DiagnosisRequest(session_id="sess_1", query="把这个地图转成科钛格式", created_by="alice")
    state = pm.AgentState(session_id="sess_1")
    events = [e async for e in pipeline._agent_think_stream(request, state, memory)]
    result = events[-1]["data"]
    assert result["artifacts"][0]["name"] == "landmark.json"
    assert result["artifacts"][0]["skill"] == "usp_to_keti_landmark"
    assert result["landmark_count"] == 1
    assert fake.uploaded and fake.uploaded[0][1].startswith(f"{bucket}/artifacts/qr_map/")
    assert any(e["event"] == "status" and e["data"].get("label") == "地图转换中…" for e in events)


@pytest.mark.asyncio
async def test_pipeline_skill_without_attachment_returns_friendly_error(monkeypatch):
    """规划器误选/附件缺失：返回可读提示，不抛异常、不产生 artifact。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm

    memory = SimpleNamespace(
        session_id="sess_1",
        turns=[],
        metadata={"agent_state": {"attachments": []}},
    )

    class _MemoryManager:
        max_turns = 10

        async def add_turn(self, session_id, role, content):
            return memory

    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()

    async def _fake_plan(request, state, mem):
        return "diagnosis", [("usp_to_keti_landmark", {})]

    pipeline._plan_tools = _fake_plan

    async def _finalize(session_id, state, thinking, action, message, streaming=False):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _finalize
    request = pm.DiagnosisRequest(session_id="sess_1", query="把这个地图转成科钛格式", created_by="alice")
    state = pm.AgentState(session_id="sess_1")
    events = [e async for e in pipeline._agent_think_stream(request, state, memory)]
    result = events[-1]["data"]
    assert "请先上传" in result["message"]
    assert not result.get("artifacts")

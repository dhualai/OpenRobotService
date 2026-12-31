"""PR 950 使用真实 SQLite 事务，模型、通知及权限目录均为本地替身。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.schema import CreateTable

from app.models.task import ArchiveReport, TaskStep
from app.modules.admin.api import usp
from app.modules.admin.services import (
    usp_release_ai as ai, usp_release_binding as binding,
    usp_weekly_release as weekly,
)
from backend.tests.test_usp_release_handoff import (
    lab, ready, start, publish, NOW, OWNER, EDITOR, Task, TaskStatus, TaskType, TaskRelation, RelationType,
    TaskComment, UspVersion, NotificationOutbox, handoff, generation,
)

V = "2.11.0"


def prepare(db):
    for table in [ArchiveReport, TaskStep]:
        db.connection().exec_driver_sql(str(CreateTable(table.__table__).compile(db.bind)).replace("BIGINT", "INTEGER"))


def add(db, ident, title, meta=None, description="用户希望支持全部车型自动恢复"):
    db.add(Task(id=ident, title=title, description=description, created_by="pm", task_type=TaskType.BUG,
                status=TaskStatus.RESOLVED, metadata_info=meta or {}))


def link(db, parent, child, kind=RelationType.SUBTASK):
    db.add(TaskRelation(source_task_id=parent, target_task_id=child, relation_type=kind))


def change(ident):
    return dict(sources=[str(ident)], section="问题修复", platform="调度基础", name="恢复作业",
                condition="仅 X 型车手动模式", change="修复作业中断", customer="修复作业中断")


def fake(monkeypatch, output):
    model = AsyncMock(return_value=json.dumps(output, ensure_ascii=False))
    monkeypatch.setattr(ai.llm_client, "get_llm_client", lambda: SimpleNamespace(complete=model))
    return model


@pytest.mark.asyncio
async def test_scope_resolution_review_and_conditions(lab, monkeypatch):
    sessions, _, _ = lab
    with sessions.begin() as db:
        prepare(db)
        add(db, 1, "直连子单", {"resolution_summary": "仅 X 型车手动模式，未实现自动恢复 token=SECRET_123",
                            "customer_info": "private-customer", "resolution_gen_state": "confirmed"})
        add(db, 2, "仅按版本字段绑定", {"usp_version": {"semver": V, "id": V}})
        add(db, 3, "已完成的孙单", {"resolution_summary": "草稿不可见", "resolution_gen_state": "generating"})
        add(db, 4, "另一版本反向依赖", {"usp_version": {"semver": "2.12.0", "id": "2.12.0"}})
        add(db, 5, "待定", {"usp_version_pending": True})
        link(db, 1590, 1)
        link(db, 1, 3)
        link(db, 4, 1590, RelationType.PREDECESSOR)
        link(db, 1590, 5)
        db.add(ArchiveReport(task_id=1, created_by="qa", content="不得提供原文", value_point="已复测恢复边界",
                             submit_status="approved"))
        db.flush()
        ui = weekly.release_subtasks(db, db.get(UspVersion, V), 1590)
        model = fake(monkeypatch, {
            "changes": [{**change(1), "sources": ["1", "3"], "evidence_refs": ["resolution/1"]}],
            "review_items": [{"source": "2", "outcome": "证据不足", "reason": "未确认实际范围"}],
        })
        draft = await ai.generate_release_draft(db, None, V, ["1590"])
        prompt = model.await_args.kwargs["prompt"]
        payload = json.loads(prompt)
        assert {t["id"] for t in ui} == {t["id"] for t in payload["work_orders"]} == {"1", "2", "3"}
        assert "未实现自动恢复" in prompt and "已复测恢复边界" in prompt and "不得提供原文" not in prompt
        assert all(term not in prompt for term in ("SECRET_123", "private-customer", "草稿不可见", "另一版本反向依赖"))
        assert "证据不足" in model.await_args.kwargs["system_prompt"]
        assert draft["review_items"][0]["source"] == "2"
        assert draft["change_records"][0]["evidence_refs"] == ["resolution/1"]
        for doc in [draft["content"], draft["customer_content"]]:
            assert "仅 X 型车手动模式" in doc and "未确认实际范围" not in doc


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [
    {"markdown": "无来源", "customer_markdown": "旧协议"},
    {"changes": [change(2)]}, {"changes": [change(1), change(1)]}, {"changes": []},
    {"changes": [{**change(1), "evidence_refs": ["resolution/999"]}]},
    {"changes": [change(1)], "review_items": [{"source": "1", "outcome": "重复", "reason": "重复"}]},
])
async def test_reject_invalid_structure_before_notification(lab, monkeypatch, bad):
    sessions, sent, _ = lab
    with sessions.begin() as db:
        prepare(db)
        add(db, 1, "修复")
        link(db, 1590, 1)
        start(db)
    monkeypatch.setattr(generation, "SessionLocal", sessions)
    fake(monkeypatch, bad)
    await generation.process_next_generation()
    await handoff.process_due(sessions, NOW)
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        assert meta["release_generation"]["status"] == "pending" and "release_draft" not in meta
        assert not db.scalar(select(TaskComment))
    sent.assert_not_awaited()


@pytest.mark.asyncio
async def test_batch_over_budget_preserves_all_sources_and_merges_identical_changes(lab, monkeypatch):
    sessions, _, _ = lab
    calls = []

    async def answer(prompt, system_prompt, **opts):
        assert opts["json_object"] is True
        assert len(prompt) + len(system_prompt) <= ai.MAX_PROMPT_CHARS
        sources = [row["id"] for row in json.loads(prompt)["work_orders"]]
        calls.append(sources)
        return json.dumps({"changes": [{**change(1), "sources": sources}]})

    fake(monkeypatch, {}).side_effect = answer
    with sessions.begin() as db:
        prepare(db)
        for i in range(1, 46):
            add(db, i, "修复" + str(i), description="测试" * 300)
            link(db, 1590, i)
        db.flush()
        draft = await ai.generate_release_draft(db, None, V, ["1590"])
    assert len(calls) > 1
    record, = draft["change_records"]
    assert sorted(map(int, record["sources"])) == list(range(1, 46))
    assert draft["customer_content"].count("修复作业中断") == 1


@pytest.mark.asyncio
async def test_only_review_items_are_visible_to_editor_without_false_ready(lab, monkeypatch):
    sessions, sent, _ = lab
    with sessions.begin() as db:
        prepare(db)
        add(db, 1, "问题未复现")
        link(db, 1590, 1)
        start(db)
    monkeypatch.setattr(generation, "SessionLocal", sessions)
    fake(monkeypatch, {"changes": [], "review_items": [{"source": "1", "outcome": "无需发布", "reason": "仅排查"}]})
    await generation.process_next_generation()
    await handoff.process_due(sessions, NOW)
    with sessions() as db:
        assert usp.get_release(V, db, EDITOR)["review_items"][0]["reason"] == "仅排查"
        assert "review_items" not in usp.get_release(V, db, {"permissions": []})
        assert not db.scalar(select(TaskComment))
    assert "生成失败" in str(sent.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["", "人工研发稿"])
async def test_partial_draft_waits_and_only_fills_missing_text(lab, text):
    sessions, sent, _ = lab
    with sessions() as db:
        view = usp.get_release(V, db, EDITOR)
        usp.put_release(V, usp.ReleaseUpdate(content=text, tip="保留备注", revision=view["revision"]), db, EDITOR)
    with sessions.begin() as db:
        start(db)
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()
    with sessions() as db:
        _, job = generation.claim_generation(db)
    with sessions() as db:
        generation.finish_generation(db, job, {"content": "AI研发稿", "task_ids": ["1590"], "customer_content": "客户稿"})
    from datetime import timedelta
    await handoff.process_due(sessions, NOW + timedelta(minutes=1))
    with sessions() as db:
        view = usp.get_release(V, db, EDITOR)
        assert view["draft_content"] == (text or "AI研发稿") and view["draft_tip"] == "保留备注"
        assert view["customer_draft_content"] == "客户稿"
    sent.assert_awaited_once()


def test_reentry_drops_old_token_and_can_republish_after_acceptance(lab):
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    with sessions() as db:
        publish(db)
    with sessions.begin() as db:
        db.get(Task, 1590).status = TaskStatus.CLOSED
    with sessions() as db:
        result = publish(db, customer_text="验收后的客户修订稿")
        assert not result.get("completed_release_task_id")
        assert db.get(Task, 1590).status == TaskStatus.CLOSED
    with sessions.begin() as db:
        task = db.get(Task, 1590)
        task.status = TaskStatus.IN_PROGRESS
        task.step_phase_round = 1
        start(db)
    with sessions() as db:
        _, old = generation.claim_generation(db)
    with sessions.begin() as db:
        generation.cancel_entry(db, db.get(Task, 1590))
        start(db)
    with sessions() as db:
        generation.finish_generation(db, old, {"content": "旧", "customer_content": "旧", "task_ids": []})
        assert not usp.get_release(V, db, EDITOR)["draft_content"]
        assert generation.claim_generation(db)[1]["token"] != old["token"]


@pytest.mark.parametrize("product", ["ors", "usp"])
def test_same_version_cannot_steal_handoff(lab, product):
    sessions, _, _ = lab
    with sessions.begin() as db:
        start(db)
    with sessions.begin() as db:
        md = {"release_version": V}
        if product == "ors":
            md.update(trigger="ors_manual", ors_version={"id": V})
        other = Task(id=1600, title="同号版本", description="同号", created_by="pm", assigned_to=OWNER.username,
                     task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, curr_step_name="发布",
                     step_phase_round=2, metadata_info=md)
        db.add(other)
        db.flush()
        assert generation.enqueue(db, other) is None
        assert not handoff.register(db, other, V, "测试", "tester", OWNER, "tester", now=NOW)
        assert db.get(UspVersion, V).version_meta["release_handoff"]["task_id"] == 1590
        assert db.scalars(select(NotificationOutbox)).one().task_id == 1590


@pytest.mark.asyncio
async def test_normal_resolution_and_assignment_guards(lab, monkeypatch):
    from app.modules.tasks.services.ticket_service import TicketService
    from app.services.permission_service import PermissionService
    sessions, _, _ = lab
    with sessions.begin() as db:
        start(db)
        task = db.get(Task, 1590)
        monkeypatch.setattr(TicketService, "get_ticket_by_id", AsyncMock(return_value=task))

        async def run_sync(fn, *args):
            return fn(db, *args)

        async_db = SimpleNamespace(run_sync=run_sync, refresh=AsyncMock(side_effect=db.refresh))
        with pytest.raises(HTTPException, match="同时发布"):
            await TicketService.update_ticket_status(async_db, 1590, TaskStatus.RESOLVED)
        for fields in ({"status": TaskStatus.RESOLVED}, {"status": TaskStatus.CLOSED}, {"metadata_info": {}}):
            with pytest.raises(HTTPException) as error:
                await TicketService.update_ticket(async_db, 1590, SimpleNamespace(dict=lambda **_: fields))
            assert error.value.status_code == 422
        for visible, hint in [(False, "访问权限"), (True, "编辑权限")]:
            monkeypatch.setattr(PermissionService, "get_user_with_roles", Mock(return_value={"usp_product_access": visible}))
            with pytest.raises(HTTPException, match=hint):
                await TicketService.assign_ticket(async_db, 1590, "other")
        assert task.status == TaskStatus.IN_PROGRESS and task.assigned_to == OWNER.username
        monkeypatch.setattr(PermissionService, "get_user_with_roles", Mock(return_value={
            "usp_product_access": True, "permissions": ["frontend:kb:write"]}))
        await binding.require_publisher(OWNER.username)


@pytest.mark.asyncio
async def test_completion_notifies_reporter_and_acknowledged_principal_once_after_commit(lab, monkeypatch):
    from fastapi import BackgroundTasks
    from app.modules.tasks.services import ticket_service as svc
    from app.modules.tasks.api import ws
    from app.core import db as core_db
    from unittest.mock import MagicMock
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    monkeypatch.setattr(core_db, "AsyncSessionLocal", MagicMock())
    monkeypatch.setattr(ws, "ws_broadcast_task_updated", AsyncMock())
    monkeypatch.setattr(ws, "ws_broadcast_comment", AsyncMock())
    monkeypatch.setattr(svc, "identity_keys", lambda value: [value])
    monkeypatch.setattr(svc.TicketService, "_notify_principal_key", AsyncMock(return_value="principal"))
    monkeypatch.setattr(svc.TicketService, "_get_user_map", AsyncMock(return_value={}))
    notify = AsyncMock()
    monkeypatch.setattr(svc.NotificationUtils, "send_ticket_update_notification", notify)
    tasks = BackgroundTasks()
    with sessions() as db:
        for customer in ("客户", "客户修订稿"):
            body = usp.ReleaseUpdate(content="研发", customer_content=customer, tip="", publish=True,
                                     publish_customer=True, revision=usp.get_release(V, db, EDITOR)["revision"])
            usp.put_release(V, body, db, EDITOR, tasks)
    notify.assert_not_awaited()
    await tasks()
    notify.assert_awaited_once()
    assert set(notify.await_args.kwargs["user_names"]) == {"pm", "principal"}
    assert notify.await_args.kwargs["update_content"] == "status: resolved"


@pytest.mark.asyncio
async def test_direct_child_bound_elsewhere_never_enters_delivery(lab, monkeypatch):
    sessions, _, _ = lab
    with sessions.begin() as db:
        prepare(db)
        add(db, 5, "另一个版本", {"usp_version": "2.12.0"})
        link(db, 1590, 5)
        db.flush()
        model = fake(monkeypatch, {})
        with pytest.raises(HTTPException, match="已完成工单"):
            await ai.generate_release_draft(db, None, V, ["1590"])
        model.assert_not_awaited()


@pytest.mark.asyncio
async def test_json_output_format_is_opt_in(monkeypatch):
    from app.core.llm_client import LLMClient
    client = LLMClient("test-only", "http://127.0.0.1", "local")
    request = AsyncMock(return_value={"choices": [{"message": {"content": "{}"}}]})
    monkeypatch.setattr(client, "_make_request", request)
    await client.complete("普通请求")
    assert "response_format" not in request.await_args.args[0]
    await client.complete("返回 JSON", json_object=True)
    assert request.await_args.args[0]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_only_missing_rows_are_retried_and_every_source_accounted(lab, monkeypatch):
    sessions, _, _ = lab
    replies = fake(monkeypatch, {})
    replies.side_effect = [
        json.dumps({"changes": [change(1)]}),
        json.dumps({"changes": [], "review_items": [{"source": "2", "outcome": "证据不足", "reason": "范围不明"}]}),
    ]
    with sessions.begin() as db:
        prepare(db)
        for i in (1, 2):
            add(db, i, str(i))
            link(db, 1590, i)
        db.flush()
        result = await ai.generate_release_draft(db, None, V, ["1590"])
    assert result["change_records"][0]["sources"] == ["1"]
    assert result["review_items"][0]["source"] == "2"
    assert [json.loads(c.kwargs["prompt"])["required_source_ids"] for c in replies.await_args_list] == [["1", "2"], ["2"]]


@pytest.mark.parametrize("claim", [
    "全部车型均可使用", "性能提升 30%", "切换更加高效", "已支持零故障切换", "可直接注册新用户",
    "新增注册按钮，提升操作效率", "新增注册按钮，便于维护用户信息",
])
def test_unsupported_scope_and_promises_go_to_review(claim):
    part = {"work_orders": [{"type": "requirement", "id": "1", "title": "新增注册按钮"}], "evidence": {}}
    raw = {**change(1), "change": "新增注册按钮", "section": "新增功能", "customer": claim, "condition": ""}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not delivered and not missing
    assert review[0]["source"] == "1" and review[0]["outcome"] == "证据不足"


def test_explicit_numeric_result_and_known_section_alias_are_retained():
    part = {"work_orders": [{"type": "bug", "id": "1", "title": "修复超时"}],
            "evidence": {"1": [{"ref": "resolution/1", "kind": "resolution", "text": "已确认超时改为 15 秒"}]}}
    raw = {**change(1), "section": "功能修复", "change": "超时改为 15 秒", "customer": "", "condition": ""}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not review and not missing
    assert delivered[0].section == "问题修复"


@pytest.mark.parametrize(("title", "development", "customer"), [
    ("在首页新增预约按钮", "增加预约", "用户可直接完成预约"),
    ("支持新建分组", "增加分组创建", "支持创建和管理分组"),
    ("支持导出报表", "导出月报", "支持导出和导入报表"),
    ("支持按组分配资源", "支持按组分配资源", "分配资源时解决了任务中断问题"),
    ("设备巡检记录支持按日查询", "按日查询", "修改并保存后，弹窗会自动关闭。"),
])
def test_customer_must_describe_its_own_delivered_action(title, development, customer):
    part = {"work_orders": [{"type": "requirement", "id": "1", "title": title}],
            "evidence": {"1": [{"ref": "devel/1", "kind": "devel", "text": development}]}}
    raw = {**change(1), "section": "新增功能", "change": title, "condition": "", "customer": customer}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not delivered and not missing and review[0]["source"] == "1"


def test_supplied_evidence_is_scoped_to_source_and_excludes_background():
    part = {"work_orders": [{"type": "bug", "id": "1", "title": "作业中断"}],
            "evidence": {"1": [{"ref": "resolution/1", "kind": "resolution", "text": "修复作业中断"},
                               {"ref": "doc/1", "kind": "background", "text": "另一场景"}],
                         "2": [{"ref": "resolution/2", "kind": "resolution", "text": "无关"}]}}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [change(1)]}), part)
    assert not review and not missing and delivered[0].evidence_refs == ["resolution/1"]


@pytest.mark.asyncio
async def test_internal_only_release_preserves_dev_draft_without_ready_notice(lab, monkeypatch):
    sessions, sent, _ = lab
    with sessions.begin() as db:
        prepare(db)
        add(db, 1, "修复配置文件存储目录")
        link(db, 1590, 1)
        start(db)
    monkeypatch.setattr(generation, "SessionLocal", sessions)
    fake(monkeypatch, {"changes": [{**change(1), "name": "存储目录", "condition": "",
                                   "change": "修复配置文件存储目录", "customer": "可设置配置文件存储目录"}]})
    await generation.process_next_generation()
    with sessions() as db:
        view = usp.get_release(V, db, EDITOR)
        assert "配置文件存储目录" in view["draft_content"]
        assert not view["customer_draft_content"] and view["generation_status"] == "failed"
    await handoff.process_due(sessions, NOW)
    with sessions() as db:
        assert not db.scalar(select(TaskComment))
    sent.assert_awaited_once()
    assert "已生成" not in str(sent.await_args)


@pytest.mark.parametrize(("title", "public"), [
    ("修复设备报文未下发bit7标志位的问题", False),
    ("修复寄存器地址映射错误的问题", False),
    ("修复设备离线后未上报告警的问题", True),
])
def test_protocol_details_are_specific_to_engineering(title, public):
    part = {"work_orders": [{"type": "bug", "id": "1", "title": title}], "evidence": {}}
    raw = {**change(1), "change": title, "customer": title, "condition": ""}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not review and not missing and delivered[0].change == title
    assert bool(delivered[0].customer) is public


def test_no_symptom_or_concrete_change_goes_to_review():
    part = {"work_orders": [{"type": "bug", "id": "1", "title": "导入提示信息需要修改"}], "evidence": {}}
    raw = {**change(1), "change": "修复导入提示信息的问题", "customer": "修复导入提示信息的问题"}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not delivered and not missing and "缺少" in review[0]["reason"]


def claimed_job(sessions):
    with sessions.begin() as db:
        start(db)
    with sessions() as db:
        return generation.claim_generation(db)[1]


PAIR = {"task_ids": ["1590"], "content": "旧研发", "customer_content": "旧客户"}


@pytest.mark.parametrize("change_kind", ["step", "round", "closed", "scope"])
def test_late_result_invalidated(lab, change_kind):
    sessions, _, _ = lab
    job = claimed_job(sessions)
    with sessions.begin() as db:
        task = db.get(Task, 1590)
        if change_kind == "step":
            task.curr_step_name = "测试"
        elif change_kind == "round":
            task.step_phase_round += 1
        elif change_kind == "closed":
            task.status = TaskStatus.CLOSED
        else:
            add(db, 1601, "生成中新增的交付", {"usp_version": V})
    with sessions() as db:
        generation.finish_generation(db, job, PAIR)
        meta = db.get(UspVersion, V).version_meta
        assert ("release_draft" in meta) == (change_kind == "scope")
        assert meta["release_generation"]["status"] == ("completed" if change_kind == "scope" else "superseded")


@pytest.mark.asyncio
async def test_manual_draft_after_failure_does_not_rearm_card(lab):
    from datetime import timedelta
    sessions, sent, _ = lab
    job = claimed_job(sessions)
    with sessions() as db:
        generation.finish_generation(db, job, {"review_items": [{"source": "1", "reason": "待确认", "outcome": "证据不足"}]})
    await handoff.process_due(sessions, NOW)
    for _ in range(2):
        with sessions() as db:
            view = usp.get_release(V, db, EDITOR)
            usp.put_release(V, usp.ReleaseUpdate(tip="", content="人工研发", customer_content="人工客户",
                                                  revision=view["revision"]), db, EDITOR)
        await handoff.process_due(sessions, NOW + timedelta(minutes=2))
    sent.assert_awaited_once()
    with sessions() as db:
        assert not db.scalar(select(TaskComment))


@pytest.mark.asyncio
async def test_reentry_after_manual_edit_and_new_delivery(lab):
    sessions, sent, _ = lab
    job = claimed_job(sessions)
    with sessions() as db:
        generation.finish_generation(db, job, PAIR)
        view = usp.get_release(V, db, EDITOR)
        usp.put_release(V, usp.ReleaseUpdate(tip="", content="人工修订", revision=view["revision"]), db, EDITOR)
    with sessions.begin() as db:
        add(db, 1601, "新增交付", {"usp_version": V})
        db.get(Task, 1590).step_phase_round += 1
        db.flush()
        start(db)
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        assert meta["release_generation"]["status"] == "pending"
        assert meta["previous_release_drafts"]["release_draft"]["content"] == "人工修订"
        assert "customer_release_draft" not in meta and not db.scalar(select(TaskComment))


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["good", "unsupported", "malformed", "wrong_id"])
async def test_rewrite_is_scoped_once_and_cannot_expand_capability(monkeypatch, reply):
    good = {**change(1), "section": "新增功能", "name": "注册入口", "condition": "",
            "change": "登录页新增注册按钮", "customer": "登录页新增注册按钮"}
    payload = {**good}
    if reply == "unsupported":
        payload["customer"] = "可直接注册"
    if reply == "wrong_id":
        payload["sources"] = ["2"]
    model = fake(monkeypatch, {"changes": [payload]})
    if reply == "malformed":
        model.return_value = "not json"
    data = {"work_orders": [{"id": "1", "type": "requirement", "title": "登录页新增注册按钮"},
                            {"id": "2", "type": "requirement", "title": "未确认"}],
            "platform_guidance": {}, "evidence": {"2": [{"kind": "test", "text": "不得混入"}]}}
    original = [{"source": "1", "outcome": "证据不足", "reason": "只确认入口"},
                {"source": "2", "outcome": "证据不足", "reason": "无证据"}]
    fixed, review = await ai._repair_rejected(data, original)
    model.assert_awaited_once()
    assert "不得混入" not in model.await_args.kwargs["prompt"]
    assert bool(fixed) == (reply == "good")
    assert review == (original[1:] if fixed else original)


def test_overall_audit_merges_duplicates_and_rejects_conflicting_editions():
    from app.modules.admin.services.usp_release_changes import Change, audit
    sources = [{"id": str(i)} for i in range(1, 5)]
    items = [Change(**change(i)) for i in range(1, 5)]
    items[2].change, items[2].customer = "支持导出", "不支持导出"
    items[3].change, items[3].customer = "允许同时运行2台", "允许同时运行5台"
    accepted, review = audit(items, [], sources)
    assert len(accepted) == 1 and accepted[0].sources == ["1", "2"]
    assert {r["source"] for r in review} == {"3", "4"}
    with pytest.raises(HTTPException):
        audit(items[:-1], [], sources)
    with pytest.raises(HTTPException):
        audit([*items, items[0]], [], sources)


def test_api_details_without_user_impact_are_engineering_only():
    title = "点击下拉列表后调用设备接口"
    part = {"work_orders": [{"id": "1", "type": "bug", "title": title}], "evidence": {}}
    raw = {**change(1), "change": title, "customer": title, "condition": ""}
    delivered, review, missing = ai._parse_batch(json.dumps({"changes": [raw]}), part)
    assert not review and not missing and delivered[0].change == title and not delivered[0].customer


@pytest.mark.asyncio
async def test_content_change_does_not_replace_frozen_draft(lab):
    sessions, sent, _ = lab
    with sessions.begin() as db:
        add(db, 1601, "调整提示文案", {"usp_version": V})
    job = claimed_job(sessions)
    with sessions() as db:
        generation.finish_generation(db, job, PAIR)
    with sessions.begin() as db:
        db.get(Task, 1601).title = "调整报表字段"
    await handoff.process_due(sessions, NOW)
    sent.assert_awaited_once()
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        assert meta["release_generation"]["status"] == "completed"
        assert meta["release_draft"]["content"] == PAIR["content"]
        assert not db.scalar(select(TaskComment))


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [True, False])
async def test_delivery_change_after_notification_only_invalidates_legacy_review(lab, legacy):
    from app.models.usp_release import DeliveryScope
    sessions, _, _ = lab
    with sessions.begin() as db:
        if legacy:
            DeliveryScope.__table__.drop(db.connection())
        prepare(db)
        add(db, 1, "原交付")
        link(db, 1590, 1)
        ready(db)
        start(db)
    await handoff.process_due(sessions, NOW)
    with sessions() as db:
        old = usp.get_release(V, db, EDITOR)
        assert db.query(TaskComment).count() == 0
    with sessions.begin() as db:
        add(db, 2, "补充交付")
        link(db, 1590, 2)
    with sessions() as db:
        if not legacy:
            assert usp.get_release(V, db, EDITOR)["revision"] == old["revision"]
            assert publish(db, revision=old["revision"])["completed_release_task_id"] == "1590"
            return
        with pytest.raises(HTTPException) as err:
            publish(db, revision=old["revision"])
        assert err.value.status_code == 409
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        assert db.query(TaskComment).count() == 0
        latest = usp.get_release(V, db, EDITOR)
        assert latest["draft_content"] == old["draft_content"]
        assert latest["revision"] != old["revision"]
        assert publish(db, revision=latest["revision"])["completed_release_task_id"] == "1590"


def test_publication_locks_task_before_version(lab):
    from sqlalchemy import event
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    with sessions() as db:
        locks = []

        @event.listens_for(db, "do_orm_execute")
        def record(state):
            stmt = state.statement
            if getattr(stmt, "_for_update_arg", None) is not None:
                locks.append(stmt.column_descriptions[0].get("entity"))

        publish(db)
        assert locks.index(Task) < locks.index(UspVersion)


def test_publication_rejects_rebinding_while_waiting_for_version(lab, monkeypatch):
    from app.modules.admin.services import usp_release_content
    sessions, _, _ = lab
    with sessions.begin() as db:
        ready(db)
        start(db)
    locked_row = usp_release_content.locked_row

    def rebind(db, row):
        with sessions.begin() as other:
            version = other.get(UspVersion, V)
            meta = version.version_meta
            version.version_meta = {**meta, "release_handoff": {**meta["release_handoff"], "task_id": 1591}}
        return locked_row(db, row)

    monkeypatch.setattr(usp_release_content, "locked_row", rebind)
    with sessions() as db:
        with pytest.raises(HTTPException) as err:
            publish(db)
        assert err.value.status_code == 409
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        assert db.query(TaskComment).count() == 0
        assert db.get(UspVersion, V).version_meta["release_handoff"]["task_id"] == 1591

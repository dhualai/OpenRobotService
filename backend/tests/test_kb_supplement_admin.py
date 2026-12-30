"""知识补充单管理员操作（1203）：撤回 / 改期。

被测（app/modules/admin/api/kb_supplement.py）：
  - POST /{qid}/revoke    工单关闭、知识点回 open、清空接单人/奖励
  - POST /{qid}/deadline  修改在途工单截止时间（未来 180 天内）
  - GET  /{qid}           详情返回 ticket_deadline_at

一律不连真库：conftest 已把 app.core.database 换成 MagicMock；这里 override get_db 与鉴权。
"""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.kb_supplement import KbSupplementQuestion
from app.modules.admin.api import kb_supplement as ks
from app.modules.tasks.models.ticket import TicketStatus

OPERATOR = {"id": "u-hu", "username": "hujn", "name": "胡健楠", "permissions": [], "roles": {}}
OTHER = {"id": "u-bob", "username": "bob", "name": "Bob", "permissions": [], "roles": {}}
ASSIGNEE = {"id": "u-x", "username": "x", "name": "X", "permissions": [], "roles": {}}
REVIEWER = {"id": "u-r", "username": "reviewer", "name": "审核人", "permissions": ["admin"], "roles": {}}


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None


class _Res:
    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def scalars(self):
        return _Scalars(self._rows)

    def all(self):
        return self._rows

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return None


def _q(**over):
    data = dict(
        id="q1", week_date="20261203", env="prod", title="测试知识点",
        description="", qtype="其他", hit_count=1, status="ticketed",
        ticket_id=5, ticket_no=1, assignee_id="u-x", assignee_name="X",
        review_comment=None, reward_cents=500, pushed_at=None, updated_at=None,
    )
    data.update(over)
    return SimpleNamespace(**data)


def _ticket(**over):
    data = dict(id=5, status=TicketStatus.NEW, assigned_to=None,
                created_by="u-hu",
                deadline_at=datetime(2026, 12, 10, 10, 0, 0))
    data.update(over)
    return SimpleNamespace(**data)


@pytest.fixture
def db():
    mock = MagicMock()
    mock.commit = AsyncMock()
    mock.execute = AsyncMock(return_value=_Res())
    mock.get = AsyncMock(return_value=None)
    return mock


@pytest.fixture
def make_client(db):
    clients = []

    def _make(user):
        app = FastAPI()
        app.include_router(ks.kb_supplement_router, prefix="/api/admin")

        async def override_db():
            yield db

        app.dependency_overrides[ks.get_db] = override_db
        app.dependency_overrides[ks.get_current_active_user_from_token] = lambda: user
        clients.append(TestClient(app))
        return clients[-1]

    yield _make
    for c in clients:
        c.close()


def test_submit_review_hands_ticket_to_creator(make_client, db):
    """提交审核：工单转给提单人（知识库管理员），但奖励快照仍是原接单人。"""
    q = _q(status="ticketed", assignee_id="u-x", assignee_name="X")
    t = _ticket(assigned_to="u-x", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    db.execute.return_value = _Res(rows=[(1,)])  # 有草稿
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "assign_ticket",
                      new=AsyncMock()) as assign:
        resp = make_client(ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/submit-review")
    body = resp.json()
    assert resp.status_code == 200, resp.text
    assert q.status == "reviewing"
    assert q.assignee_id == "u-x"          # 奖励仍发给原接单人
    assert q.assignee_name == "X"
    assign.assert_awaited_once_with(db, 5, "u-hu")
    db.commit.assert_awaited()


def test_submit_review_backfills_assignee_snapshot(make_client, db):
    """自动派单的单子没有接单人快照：转交前先用工单当前处理人补齐。"""
    q = _q(status="ticketed", assignee_id=None, assignee_name=None)
    t = _ticket(assigned_to="u-x", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    db.execute.return_value = _Res(rows=[(1,)])
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-x": "张三"})), \
         patch.object(ks.TicketService, "assign_ticket", new=AsyncMock()):
        body = make_client(ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/submit-review").json()
    assert body["code"] == 0
    assert q.assignee_id == "u-x"
    assert q.assignee_name == "张三"


def test_submit_review_keeps_submitter_related_as_participant(make_client, db):
    """提交后工单转给审核人：接单人写成参与人，审核通过关单后仍能在「与我相关」回看。"""
    q = _q(status="ticketed", assignee_id="u-x", assignee_name="X")
    t = _ticket(assigned_to="u-x", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    db.execute.return_value = _Res(rows=[(1,)])
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "assign_ticket", new=AsyncMock()):
        resp = make_client(ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/submit-review")
    assert resp.status_code == 200, resp.text
    # 第一次 execute 是草稿存在性查询，最后一次是参与人 upsert
    assert db.execute.await_count >= 2
    stmt = db.execute.await_args_list[-1].args[0]
    assert "task_participants" in str(stmt)
    assert "x" in stmt.compile().params.values()


def test_reject_returns_ticket_to_assignee(make_client, db):
    """审核驳回：工单回到原接单人，接单人可以继续改/重提。"""
    q = _q(status="reviewing", assignee_id="u-x", assignee_name="X")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-hu", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks.TicketService, "assign_ticket",
                      new=AsyncMock()) as assign:
        body = make_client(REVIEWER).post(
            "/api/admin/kb/supplement-questions/q1/reject",
            json={"reason": "请补充截图"}).json()
    assert body["code"] == 0
    assert q.status == "rejected"
    assign.assert_awaited_once_with(db, 5, "u-x")


def test_reject_skips_closed_ticket(make_client, db):
    q = _q(status="reviewing", assignee_id="u-x")
    t = _ticket(status=TicketStatus.CLOSED, assigned_to="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks.TicketService, "assign_ticket",
                      new=AsyncMock()) as assign:
        body = make_client(REVIEWER).post(
            "/api/admin/kb/supplement-questions/q1/reject",
            json={"reason": "x"}).json()
    assert body["code"] == 0
    assign.assert_not_awaited()


def test_revoke_operator(make_client, db):
    q = _q()
    db.get.return_value = q
    body = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/revoke").json()
    assert body["code"] == 0
    assert q.status == "open"
    assert q.ticket_id is None and q.ticket_no is None
    assert q.assignee_id is None and q.assignee_name is None
    assert q.reward_cents == 0
    db.commit.assert_awaited()


def test_revoke_requires_operator(make_client):
    resp = make_client(OTHER).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 403


def test_revoke_rejects_reviewing(make_client, db):
    db.get.return_value = _q(status="reviewing")
    resp = make_client(OPERATOR).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 400


def test_revoke_without_ticket(make_client, db):
    db.get.return_value = _q(ticket_id=None, ticket_no=None)
    resp = make_client(OPERATOR).post("/api/admin/kb/supplement-questions/q1/revoke")
    assert resp.status_code == 400


def test_deadline_update(make_client, db):
    q, t = _q(), _ticket()

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    future = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
    body = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": future},
    ).json()
    assert body["code"] == 0
    assert t.deadline_at is not None
    db.commit.assert_awaited()


def test_deadline_rejects_past(make_client, db):
    db.get.return_value = _q()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    resp = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": past},
    )
    assert resp.status_code == 400


def test_deadline_without_ticket(make_client, db):
    db.get.return_value = _q(ticket_id=None)
    payload = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    resp = make_client(OPERATOR).post(
        "/api/admin/kb/supplement-questions/q1/deadline",
        json={"deadline_at": payload},
    )
    assert resp.status_code == 400


def test_detail_returns_ticket_deadline(make_client, db):
    q, t = _q(), _ticket(deadline_at=datetime(2026, 12, 20, 8, 0, 0))

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    body = make_client(OPERATOR).get("/api/admin/kb/supplement-questions/q1").json()
    assert body["data"]["ticket_deadline_at"] == "2026-12-20T08:00:00"


def test_detail_returns_live_assignee(make_client, db):
    """自动派单派完之后，详情直接显示实时接单人（并把快照回填）。"""
    q = _q(assignee_id=None, assignee_name=None)
    t = _ticket(assigned_to="u-x")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-x": "张三"})):
        body = make_client(OPERATOR).get("/api/admin/kb/supplement-questions/q1").json()
    assert body["data"]["ticket_assignee_id"] == "u-x"
    assert body["data"]["ticket_assignee_name"] == "张三"
    # 快照被回填（列表随即可见，不再显示「自动派单」）
    assert q.assignee_id == "u-x"
    assert q.assignee_name == "张三"
    db.commit.assert_awaited()


def test_fill_live_assignee_snapshots_helper():
    q = _q(assignee_id=None, assignee_name=None)
    fake_db = MagicMock()
    fake_db.execute = AsyncMock(return_value=_Res(rows=[(5, "u-x")]))
    fake_db.commit = AsyncMock()
    with patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-x": "张三"})):
        asyncio.run(ks._fill_live_assignee_snapshots(fake_db, [q], ""))
    assert q.assignee_id == "u-x"
    assert q.assignee_name == "张三"
    fake_db.commit.assert_awaited()


def test_unwrap_markdown_fence():
    """整篇被 ```markdown 包住时剥外层；内层代码块保留。"""
    wrapped = "```markdown\n# 文档标题\n\n## 1. 章节\n\n```json\n{\"a\": 1}\n```\n\n结尾说明\n```"
    out = ks._unwrap_markdown_fence(wrapped)
    assert out.startswith("# 文档标题")
    assert "```json" in out
    assert out.rstrip().endswith("结尾说明")
    assert "```markdown" not in out


def test_unwrap_markdown_fence_keeps_normal_content():
    plain = "# 标题\n\n## 1. 章节\n\n正文"
    assert ks._unwrap_markdown_fence(plain) == plain


def test_unwrap_markdown_fence_keeps_code_only_doc():
    code = "```python\nprint(1)\n```"
    assert ks._unwrap_markdown_fence(code) == code


def test_localize_external_image(tmp_path):
    """白名单外链图片审核时下载进 media/，正文改相对路径。"""
    with patch.object(ks, "_fetch_external_image",
                      return_value=(b"\x89PNG\r\n\x1a\nfake", "png")):
        out = ks._localize_images(
            "![图|997px](https://wdcdn.qpic.cn/a.png?w=1)", tmp_path)
    assert "media/ext_" in out
    fname = out.split("media/")[1].rstrip(")")
    assert (tmp_path / fname).exists()
    assert "wdcdn" not in out


def test_localize_external_image_keeps_url_on_failure(tmp_path):
    with patch.object(ks, "_fetch_external_image", side_effect=ValueError("blocked")):
        src = "![图](https://wdcdn.qpic.cn/a.png)"
        assert ks._localize_images(src, tmp_path) == src


def test_localize_attachment_link_sanitizes_filename(tmp_path):
    """上传文档的原件链接：审核时落 media/；文件名里的空格/括号换成下划线
    （markdown 链接会在空格和 ) 处截断，知识库页就点不开了）。"""
    class _Resp:
        def read(self):
            return b"PK fake docx"

        def close(self):
            pass

        def release_conn(self):
            pass

    fake_minio = SimpleNamespace(
        client=SimpleNamespace(get_object=lambda bucket, key: _Resp()))
    fake_module = SimpleNamespace(minio_client=fake_minio)
    with patch.dict("sys.modules", {"app.utils.minio_client": fake_module}):
        # 前端用 encodeURIComponent 编码括号/空格（未编码的 ) 会截断 markdown 链接）
        out = ks._localize_images(
            "[原件](/api/tasks/attachments/download?path=helpdesk-comment"
            "%2Fkb-supplement-doc%2Fa%2F%E6%89%8B%E5%86%8C%20%28v2%29.docx)",
            tmp_path,
        )
    assert "attachments/download" not in out
    assert "media/" in out
    fname = out.split("media/")[1].rstrip(")")
    assert " " not in fname and "(" not in fname and ")" not in fname
    assert fname.endswith(".docx")
    assert (tmp_path / fname).exists()


def test_external_img_url_allowlist():
    assert ks._external_img_url_allowed("https://wdcdn.qpic.cn/a.png") is True
    assert ks._external_img_url_allowed("http://mmbiz.qpic.cn/a.png") is True
    assert ks._external_img_url_allowed("https://example.com/a.png") is False
    # 后缀匹配不能被构造域名绕过
    assert ks._external_img_url_allowed("https://qpic.cn.evil.com/a.png") is False
    assert ks._external_img_url_allowed("file:///etc/passwd") is False


def test_host_resolves_public_blocks_internal():
    def fake(ip):
        return [(2, 1, 6, "", (ip, 0))]

    with patch.object(ks.socket, "getaddrinfo", return_value=fake("169.254.169.254")):
        assert ks._host_resolves_public("wdcdn.qpic.cn") is False
    with patch.object(ks.socket, "getaddrinfo", return_value=fake("10.0.0.5")):
        assert ks._host_resolves_public("wdcdn.qpic.cn") is False
    with patch.object(ks.socket, "getaddrinfo", return_value=fake("8.8.8.8")):
        assert ks._host_resolves_public("wdcdn.qpic.cn") is True


def test_fetch_external_image_blocks_non_whitelisted():
    with pytest.raises(ValueError):
        ks._fetch_external_image("https://169.254.169.254/latest/meta-data")


def test_no_redirect_handler():
    handler = ks._NoRedirect()
    assert handler.redirect_request(None, None, 302, "", {}, "http://x") is None


DEPT_USER = {"id": "u-d", "username": "d", "name": "部门同事", "permissions": [],
             "roles": {}, "department_id": ks.DEPT_ID}


def test_list_requires_kb_viewer(make_client, monkeypatch):
    """生产口径下非部门/非操作员/非审核人不能看知识补充列表。"""
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    resp = make_client(OTHER).get("/api/admin/kb/supplement-questions")
    assert resp.status_code == 403


def test_list_allows_department_member(make_client, db, monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    db.execute.side_effect = [_Res(), _Res(), _Res()]
    body = make_client(DEPT_USER).get("/api/admin/kb/supplement-questions").json()
    assert body["code"] == 0


SUPER_USER = {"id": "u-super", "username": "fengweiquzi", "name": "风味茄子",
              "permissions": [], "roles": {}, "department_id": "other-dept"}


def test_superuser_is_operator_and_reviewer():
    assert ks._is_operator(SUPER_USER)
    assert ks._is_reviewer(SUPER_USER)


def test_list_allows_superuser_in_strict(make_client, db, monkeypatch):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    db.execute.side_effect = [_Res(), _Res(), _Res()]
    body = make_client(SUPER_USER).get("/api/admin/kb/supplement-questions").json()
    assert body["code"] == 0


def test_list_allows_any_user_in_open_mode(make_client, db, monkeypatch):
    """测试环境（KB_PERMISSION_MODE=open）登录即可查看列表。"""
    monkeypatch.setenv("KB_PERMISSION_MODE", "open")
    db.execute.side_effect = [_Res(), _Res(), _Res()]
    body = make_client(OTHER).get("/api/admin/kb/supplement-questions").json()
    assert body["code"] == 0


def test_user_submission_detail_marks_reviewing_for_reviewer(make_client, db):
    """审核人点开用户投稿详情：submitted → reviewing（用户侧显示审核中）。"""
    q = _q(
        status="submitted", source="user", submitter_id="u-bob", submitter_name="Bob",
        ticket_id=None, ticket_no=None, assignee_id=None, assignee_name=None,
        usp_version="2.11.2", similar_hits="", duplicate_ack=True, feedback_id="",
        description="用户补充内容",
    )
    db.get.side_effect = lambda model, pk: q if model is KbSupplementQuestion else None
    db.execute.return_value = _Res(rows=[])
    resp = make_client(REVIEWER).get("/api/admin/kb/supplement-questions/q1")
    assert resp.status_code == 200, resp.text
    assert q.status == "reviewing"
    db.commit.assert_awaited()
    assert resp.json()["data"]["source"] == "user"
    assert resp.json()["data"]["usp_version"] == "2.11.2"


def test_return_saves_reason_and_resets_question(make_client, db):
    """接单人退回：退回原因/退回人/时间落库（管理员详情页可见），知识点回待补充。"""
    q = _q(status="ticketed", assignee_id="u-x", assignee_name="X")
    db.get.return_value = q
    with patch.object(ks, "_live_assignee", new=AsyncMock(return_value="u-x")), \
         patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks, "_close_supplement_ticket", new=AsyncMock()) as close:
        body = make_client(ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/return",
            json={"reason": "与调度的关系不大"}).json()
    assert body["code"] == 0
    assert q.status == "open"
    assert q.ticket_id is None and q.ticket_no is None
    assert q.review_comment is None
    assert q.return_reason == "与调度的关系不大"
    assert q.returned_by == "X"
    assert q.returned_at is not None
    close.assert_awaited_once_with(5)
    db.commit.assert_awaited()


def test_detail_returns_return_reason(make_client, db):
    """详情返回接单人退回原因/退回人/时间（服务号待补充详情页展示）。"""
    q = _q(status="open", ticket_id=None, ticket_no=None)
    q.return_reason = "与调度的关系不大"
    q.returned_by = "徐浩南"
    q.returned_at = datetime(2026, 12, 15, 17, 16, 56)
    db.get.return_value = q
    body = make_client(OPERATOR).get("/api/admin/kb/supplement-questions/q1").json()
    assert body["data"]["return_reason"] == "与调度的关系不大"
    assert body["data"]["returned_by"] == "徐浩南"
    assert body["data"]["returned_at"].startswith("2026-12-15T17:16:56")


# ---- 审核权限按单收敛：接单人（即使在审核名单/管理员）不能审核自己提交的内容 ----

REVIEWER_ASSIGNEE = {
    "id": "u-x", "username": "x", "name": "白永奇", "permissions": [], "roles": {},
}
OTHER_REVIEWER = {
    "id": "u-r2", "username": "r2", "name": "罗昊", "permissions": [], "roles": {},
}


def test_detail_hides_review_for_assignee_reviewer(make_client, db):
    """提交审核后，原接单人即使属于审核名单也不能在工单详情看到审核权限。"""
    q = _q(status="reviewing", assignee_id="u-x", assignee_name="白永奇")
    t = _ticket(assigned_to="u-hu", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-hu": "胡健楠"})):
        body = make_client(REVIEWER_ASSIGNEE).get(
            "/api/admin/kb/supplement-questions/q1").json()
    assert body["me"]["can_review"] is False
    assert body["me"]["can_review_ticket"] is False
    assert body["me"]["can_write"] is False


def test_detail_allows_ticket_reviewer_only_for_ticket(make_client, db):
    """提单人（当前工单处理人）在工单详情可审；其他审核人只能在工作台审。"""
    q = _q(status="reviewing", assignee_id="u-x", assignee_name="白永奇")
    t = _ticket(assigned_to="u-hu", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-hu": "胡健楠"})):
        owner_me = make_client(OPERATOR).get(
            "/api/admin/kb/supplement-questions/q1").json()["me"]
        other_me = make_client(OTHER_REVIEWER).get(
            "/api/admin/kb/supplement-questions/q1").json()["me"]
    assert owner_me["can_review"] is True
    assert owner_me["can_review_ticket"] is True
    assert other_me["can_review"] is True
    assert other_me["can_review_ticket"] is False


def test_approve_blocks_self_review(make_client, db):
    q = _q(status="reviewing", assignee_id="u-x", assignee_name="白永奇")
    db.get.return_value = q
    with patch.object(ks, "to_user_id", side_effect=lambda v: v):
        resp = make_client(REVIEWER_ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/approve")
    assert resp.status_code == 403
    assert "自己" in resp.json()["detail"]
    assert q.status == "reviewing"
    db.commit.assert_not_awaited()


def test_reject_blocks_self_review(make_client, db):
    q = _q(status="reviewing", assignee_id="u-x", assignee_name="白永奇")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-hu", created_by="u-hu")
    db.get.side_effect = lambda model, pk: q if model is KbSupplementQuestion else t
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "assign_ticket",
                      new=AsyncMock()) as assign:
        resp = make_client(REVIEWER_ASSIGNEE).post(
            "/api/admin/kb/supplement-questions/q1/reject",
            json={"reason": "自审"})
    assert resp.status_code == 403
    assert q.status == "reviewing"
    assign.assert_not_awaited()
    db.commit.assert_not_awaited()


def test_self_review_matches_normalized_username():
    q = _q(ticket_id=5, assignee_id="x-username")
    with patch.object(ks, "to_user_id",
                      side_effect=lambda v: "u-x" if v == "x-username" else v):
        assert ks._is_supplement_submitter(q, REVIEWER_ASSIGNEE) is True
    # 无关联工单的用户投稿不受工单接单人规则影响
    assert ks._is_supplement_submitter(_q(ticket_id=None, assignee_id="u-x"),
                                       REVIEWER_ASSIGNEE) is False


def test_detail_allows_self_assigned_ticket_creator_review(make_client, db):
    """自己给自己派补充单：提单人=接单人=当前用户，无独立审核人，需允许本人审核。"""
    q = _q(status="reviewing", assignee_id="u-hu", assignee_name="胡健楠")
    t = _ticket(assigned_to="u-hu", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-hu": "胡健楠"})):
        body = make_client(OPERATOR).get(
            "/api/admin/kb/supplement-questions/q1").json()
    assert body["me"]["can_review"] is True
    assert body["me"]["can_review_ticket"] is True


def test_approve_allows_self_assigned_ticket_creator(make_client, db, tmp_path):
    """自己给自己派的补充单可完成审核通过并写入知识库，不再死锁。"""
    q = _q(status="reviewing", assignee_id="u-hu", assignee_name="胡健楠",
           reward_cents=0, source="gap")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-hu", created_by="u-hu")
    db.get.side_effect = lambda model, pk: q if model is KbSupplementQuestion else t
    draft = SimpleNamespace(content_md="预计 20G 左右。", is_merged=False, updated_at=None)
    db.execute = AsyncMock(return_value=_Res(rows=[draft]))
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks, "_kb_file_path", return_value=tmp_path / "q1.md"), \
         patch.object(ks, "_localize_images", lambda content, media_dir: content), \
         patch.object(ks, "_close_supplement_ticket", new=AsyncMock()), \
         patch.object(ks.httpx, "AsyncClient", side_effect=RuntimeError("no network")):
        resp = make_client(OPERATOR).post(
            "/api/admin/kb/supplement-questions/q1/approve")
    assert resp.status_code == 200, resp.text
    assert q.status == "approved"
    assert (tmp_path / "q1.md").read_text(encoding="utf-8").startswith("# 测试知识点")


def test_supplement_default_deadline_is_30_days():
    now = datetime(2026, 12, 25, 8, 0, tzinfo=timezone.utc)
    assert ks._default_supplement_deadline(now) - now == timedelta(days=30)


def test_detail_heals_stale_rejected_after_transfer(make_client, db):
    """被驳回后转派给新人：新接单人没有草稿 → 旧驳回状态清掉，回待填写，不展示前任的驳回理由。"""
    q = _q(status="rejected", assignee_id="u-new", assignee_name="吴彦清",
           review_comment="希望给出相关图示来解释路径依赖中不同颜色路径代表的含义")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-new", created_by="u-hu")
    old_draft = SimpleNamespace(id=1, question_id="q1", author_id="u-old",
                                author_name="旧人", content_md="旧答案", media=None,
                                is_merged=False, updated_at=None)
    db.get.side_effect = lambda model, pk: q if model is KbSupplementQuestion else t
    db.execute.return_value = _Res(rows=[old_draft])
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks, "same_identity", side_effect=lambda a, b: a == b):
        body = make_client({"id": "u-new", "username": "wuyq", "name": "吴彦清",
                            "permissions": [], "roles": {}}).get(
            "/api/admin/kb/supplement-questions/q1").json()
    data = body["data"]
    assert q.status == "ticketed"
    assert q.review_comment is None
    assert data["status"] == "ticketed"
    assert data["review_comment"] == ""
    db.commit.assert_awaited()


def test_detail_keeps_rejected_for_original_assignee(make_client, db):
    """原接单人本人的草稿还在 → 仍展示驳回原因（正常修改后重提）。"""
    q = _q(status="rejected", assignee_id="u-x", assignee_name="X",
           review_comment="请补充图示")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-x", created_by="u-hu")
    own_draft = SimpleNamespace(id=2, question_id="q1", author_id="u-x",
                                author_name="X", content_md="答案", media=None,
                                is_merged=False, updated_at=None)
    db.get.side_effect = lambda model, pk: q if model is KbSupplementQuestion else t
    db.execute.return_value = _Res(rows=[own_draft])
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks, "same_identity", side_effect=lambda a, b: a == b):
        body = make_client(ASSIGNEE).get(
            "/api/admin/kb/supplement-questions/q1").json()
    assert q.status == "rejected"
    assert body["data"]["review_comment"] == "请补充图示"


def test_detail_exposes_reassign_reason_only_to_assignee_and_reviewers(make_client, db):
    """转派原因：接单人/审核人可见；无关的人看不到。"""
    q = _q(status="ticketed", assignee_id="u-x", assignee_name="X")
    t = _ticket(status=TicketStatus.IN_PROGRESS, assigned_to="u-x", created_by="u-hu")

    def get(model, pk):
        return q if model is KbSupplementQuestion else t

    db.get.side_effect = get
    with patch.object(ks, "to_user_id", side_effect=lambda v: v), \
         patch.object(ks, "_latest_reassign_reason", new=AsyncMock(return_value="阶段交接给吴彦清")), \
         patch.object(ks.TicketService, "_get_user_map",
                      new=AsyncMock(return_value={"u-x": "X", "u-hu": "胡健楠"})):
        assignee_body = make_client(ASSIGNEE).get(
            "/api/admin/kb/supplement-questions/q1").json()
        operator_body = make_client(OPERATOR).get(
            "/api/admin/kb/supplement-questions/q1").json()
        other_body = make_client(OTHER).get(
            "/api/admin/kb/supplement-questions/q1").json()
    assert assignee_body["data"]["ticket_reassign_reason"] == "阶段交接给吴彦清"
    assert operator_body["data"]["ticket_reassign_reason"] == "阶段交接给吴彦清"
    assert other_body["data"]["ticket_reassign_reason"] == ""


def test_latest_reassign_reason_reads_log_and_falls_back_to_kind():
    from app.models.task import OperationType, TaskOperationLog

    class _Scalars:
        def __init__(self, row):
            self._row = row

        def first(self):
            return self._row

    def _run(detail):
        db = MagicMock()
        db.execute = AsyncMock(return_value=SimpleNamespace(
            scalars=lambda: _Scalars(SimpleNamespace(detail=detail))))
        return asyncio.run(ks._latest_reassign_reason(db, 1499))

    assert _run({"reason": "阶段交接给吴彦清", "kind": "stage"}) == "阶段交接给吴彦清"
    assert _run({"kind": "stage"}) == "阶段转派"
    assert _run(None) == ""


def test_sync_kb_supplement_assignee_resets_old_rejection_state():
    """转派给另一人时清掉原接单人的驳回原因，并把 rejected/drafting 重置为新人的待填写。"""
    from app.modules.tasks.api import task as task_mod

    async def _run(q_status, old_id="u-old", new_id="u-new"):
        q = _q(status=q_status, assignee_id=old_id, assignee_name="旧人",
               review_comment="给旧人的驳回意见")
        db = MagicMock()
        db.get = AsyncMock(return_value=q)
        db.commit = AsyncMock()
        ticket = SimpleNamespace(
            id=1499, metadata_info={"ticket_kind": "kb_supplement",
                                    "supplement_question_id": "q1"})
        with patch.object(task_mod, "same_identity",
                          side_effect=lambda a, b: a == b):
            await task_mod._sync_kb_supplement_assignee(db, ticket, new_id, "新人")
        return q

    q1 = asyncio.run(_run("rejected"))
    assert q1.status == "ticketed"
    assert q1.review_comment is None
    assert q1.assignee_id == "u-new" and q1.assignee_name == "新人"

    q2 = asyncio.run(_run("drafting"))
    assert q2.status == "ticketed"
    assert q2.review_comment is None

    # 仍指派给同一个人（非转派）：保留驳回原因和状态
    q3 = asyncio.run(_run("rejected", old_id="u-old", new_id="u-old"))
    assert q3.status == "rejected"
    assert q3.review_comment == "给旧人的驳回意见"

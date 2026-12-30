"""知识库浏览权限：仅智能规划研究院（或 admin）可见（1203）。

被测：backend/app/modules/admin/api/kb_browse.py 的 router 级依赖
`require_kb_department` —— 非部门成员访问 tree/file/media 一律 403。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.modules.admin.api import kb_browse

DEPT = {"id": "u-dept", "username": "dept", "name": "部门同事",
        "permissions": [], "department_id": kb_browse.KB_DEPT_ID}
OTHER = {"id": "u-other", "username": "other", "name": "路人",
         "permissions": [], "department_id": "some-other-dept"}
ADMIN = {"id": "u-admin", "username": "admin", "name": "管理员",
         "permissions": ["admin"], "department_id": "some-other-dept"}


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    # 把 KB_ROOT 指到临时目录，避免依赖生产 kb 目录；测试环境给签名密钥
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    monkeypatch.setattr(kb_browse, "_KB_MEDIA_SECRET", b"test-media-secret")
    # 权限相关用例默认按生产口径（部门限制）
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "media").mkdir()
    (tmp_path / "a" / "media" / "p.png").write_bytes(b"\x89PNG fake")
    (tmp_path / "a" / "x.md").write_text("# x\n\n![p](media/p.png)\n", encoding="utf-8")
    # 知识库治理内部目录（备份/元数据）不得出现在前端目录树
    (tmp_path / "_backup").mkdir()
    (tmp_path / "_backup" / "manual.md.bak_20261217").write_text("old", encoding="utf-8")
    (tmp_path / "_meta").mkdir()
    (tmp_path / "_meta" / "kb_manifest.json").write_text("{}", encoding="utf-8")

    clients = []

    def _make(user):
        app = FastAPI()
        app.include_router(kb_browse.kb_browse_router, prefix="/api/admin")
        app.dependency_overrides[kb_browse.get_current_active_user_from_token] = lambda: user
        app.dependency_overrides[kb_browse._optional_user] = lambda: user
        clients.append(TestClient(app))
        return clients[-1]

    yield _make
    for c in clients:
        c.close()


def test_tree_rejects_other_department(make_client):
    resp = make_client(OTHER).get("/api/admin/kb/tree")
    assert resp.status_code == 403


def test_file_rejects_other_department(make_client):
    resp = make_client(OTHER).get("/api/admin/kb/file", params={"path": "a/x.md"})
    assert resp.status_code == 403


def test_media_rejects_other_department(make_client):
    resp = make_client(OTHER).get("/api/admin/kb/media", params={"path": "a/x.md"})
    assert resp.status_code == 403


def test_department_member_can_browse(make_client):
    client = make_client(DEPT)
    root = client.get("/api/admin/kb/tree").json()
    assert root["code"] == 0
    dir_names = [d["name"] for d in root["data"]["dirs"]]
    assert "a" in dir_names
    assert "_backup" not in dir_names and "_meta" not in dir_names
    sub = client.get("/api/admin/kb/tree", params={"path": "a"}).json()
    names = [f["name"] for f in sub["data"]["files"]]
    assert "x.md" in names
    media = client.get("/api/admin/kb/media", params={"path": "a/x.md"})
    assert media.status_code == 200


def test_new_department_member_can_browse(make_client):
    """2026-12-23 组织架构调整后的新部门 ID 同样可浏览知识库。"""
    user = {**DEPT, "id": "u-new", "department_id": "26c24e4f-c44a-4e60-9d9f-1419b1df2da6"}
    client = make_client(user)
    assert client.get("/api/admin/kb/tree").status_code == 200
    assert client.get("/api/admin/kb/tree", params={"path": "a"}).status_code == 200


def test_admin_can_browse(make_client):
    resp = make_client(ADMIN).get("/api/admin/kb/tree")
    assert resp.status_code == 200


def test_industry_dirs_and_article_titles_show_chinese_labels(make_client, tmp_path):
    d = tmp_path / "industry" / "行业与市场"
    d.mkdir(parents=True)
    (d / "01_demo.md").write_text("# 测试知识点标题\n\n## 知识结论\n内容\n", encoding="utf-8")
    client = make_client(DEPT)
    root = client.get("/api/admin/kb/tree").json()
    industry = next(x for x in root["data"]["dirs"] if x["name"] == "industry")
    assert industry["label"] == "行业知识"
    sub = client.get("/api/admin/kb/tree", params={"path": "industry/行业与市场"}).json()
    assert sub["data"]["crumbs"][-1]["label"] == "行业与市场"
    article = next(x for x in sub["data"]["files"] if x["name"] == "01_demo.md")
    assert article["label"] == "测试知识点标题"
    doc = client.get("/api/admin/kb/file", params={"path": "industry/行业与市场/01_demo.md"}).json()
    assert doc["data"]["label"] == "测试知识点标题"


def test_kb_file_returns_signed_media(make_client):
    """kb_file 给库内图片附短时签名（前端拼到媒体 URL，不再用 JWT）。"""
    body = make_client(DEPT).get("/api/admin/kb/file", params={"path": "a/x.md"}).json()
    sigs = body["data"]["media_sigs"]
    assert "a/media/p.png" in sigs
    assert sigs["a/media/p.png"].startswith("exp=")
    assert "sig=" in sigs["a/media/p.png"]


def _noauth_media_client(tmp_path):
    app = FastAPI()
    app.include_router(kb_browse.kb_browse_router, prefix="/api/admin")
    return TestClient(app)


def test_media_signed_url_serves_without_login(tmp_path, monkeypatch):
    """真跑鉴权链路：不带任何 Authorization / token，仅凭签名即可取图。"""
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    monkeypatch.setattr(kb_browse, "_KB_MEDIA_SECRET", b"test-media-secret")
    (tmp_path / "a").mkdir(exist_ok=True)
    (tmp_path / "a" / "p.png").write_bytes(b"\x89PNG fake")
    client = _noauth_media_client(tmp_path)
    try:
        q = kb_browse._media_sig_query("a/p.png")
        exp, sig = q.split("&")
        resp = client.get("/api/admin/kb/media", params={
            "path": "a/p.png", "exp": exp.split("=")[1], "sig": sig.split("=")[1],
        })
        assert resp.status_code == 200, resp.text
    finally:
        client.close()


def test_media_expired_or_tampered_sig_rejected(tmp_path, monkeypatch):
    """过期签名 / 换路径复用签名 → 走回落鉴权，无登录态则 401。"""
    import time
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    monkeypatch.setattr(kb_browse, "_KB_MEDIA_SECRET", b"test-media-secret")
    (tmp_path / "a").mkdir(exist_ok=True)
    (tmp_path / "a" / "p.png").write_bytes(b"\x89PNG fake")
    client = _noauth_media_client(tmp_path)
    try:
        exp = int(time.time()) - 10
        sig = kb_browse._sign_media("a/p.png", exp)
        resp = client.get("/api/admin/kb/media", params={
            "path": "a/p.png", "exp": exp, "sig": sig,
        })
        assert resp.status_code in (401, 403)

        q = kb_browse._media_sig_query("a/p.png")
        exp_s, sig_s = q.split("&")
        resp2 = client.get("/api/admin/kb/media", params={
            "path": "a/other.png",
            "exp": exp_s.split("=")[1],
            "sig": sig_s.split("=")[1],
        })
        assert resp2.status_code in (401, 403, 404)
    finally:
        client.close()


def test_media_signing_disabled_without_secret(tmp_path, monkeypatch):
    """缺密钥时拒绝签发签名（绝不使用硬编码兜底），媒体回落登录+部门校验。"""
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    monkeypatch.setattr(kb_browse, "_KB_MEDIA_SECRET", b"")
    (tmp_path / "a").mkdir(exist_ok=True)
    (tmp_path / "a" / "x.md").write_text("![p](media/p.png)\n", encoding="utf-8")
    (tmp_path / "a" / "media").mkdir(exist_ok=True)
    (tmp_path / "a" / "media" / "p.png").write_bytes(b"\x89PNG fake")

    assert kb_browse._media_sig_query("a/media/p.png") == ""
    assert kb_browse._media_sigs_for("![p](media/p.png)", "a/x.md") == {}
    assert kb_browse._verify_media_sig("a/media/p.png", 9999999999, "whatever") is False

    client = _noauth_media_client(tmp_path)
    try:
        resp = client.get("/api/admin/kb/media", params={"path": "a/media/p.png"})
        assert resp.status_code == 401
    finally:
        client.close()


SUPER = {"id": "u-super", "username": "fengweiquzi", "name": "风味茄子",
         "permissions": [], "department_id": "other-dept"}


def test_superuser_can_browse_in_strict_mode(make_client):
    """胡健楠/风味茄子（同一人）即使不在部门，也必须能看知识库。"""
    resp = make_client(SUPER).get("/api/admin/kb/tree")
    assert resp.status_code == 200


def test_open_mode_allows_any_logged_in_user(make_client, monkeypatch):
    """测试/开发环境（KB_PERMISSION_MODE=open）不按部门限制，登录即可浏览。"""
    monkeypatch.setenv("KB_PERMISSION_MODE", "open")
    resp = make_client(OTHER).get("/api/admin/kb/tree")
    assert resp.status_code == 200


def test_kb_file_signs_relative_links(make_client, tmp_path):
    """知识补充文档的原件是 [名称](media/xxx.docx) 相对链接：
    kb_file 也要给它签短时 query，否则新开页签下载 401。"""
    (tmp_path / "a" / "link.md").write_text(
        "# x\n\n[原件](media/手册_v2.docx)\n", encoding="utf-8")
    body = make_client(DEPT).get(
        "/api/admin/kb/file", params={"path": "a/link.md"}).json()
    sigs = body["data"]["media_sigs"]
    assert "a/media/手册_v2.docx" in sigs
    assert sigs["a/media/手册_v2.docx"].startswith("exp=")


def test_media_sigs_skip_external_and_anchor_links(make_client, tmp_path):
    (tmp_path / "a" / "link2.md").write_text(
        "# x\n\n[外链](https://example.com/a.docx) [锚点](#top)\n", encoding="utf-8")
    body = make_client(DEPT).get(
        "/api/admin/kb/file", params={"path": "a/link2.md"}).json()
    assert body["data"]["media_sigs"] is None or body["data"]["media_sigs"] == {}

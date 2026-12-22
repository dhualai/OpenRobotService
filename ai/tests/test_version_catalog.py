# -*- coding: utf-8 -*-
"""版本号定向召回单测：查询里的版本号（v2.8.3）→ 对应版本历史文件。"""
from pathlib import Path

from ai.core import version_catalog as vc
from ai.agents.AiDiagnosisPlatform.pipeline import AiDiagnosisPlatform


def _make_history(tmp_path: Path) -> Path:
    d = tmp_path / "team" / "USP" / "release_notes" / "版本历史"
    d.mkdir(parents=True)
    for name in [
        "2024-12-23 V0.1 早期构建 功能与问题.md",
        "2026-08-28 v2.8.0 功能与问题.md",
        "2026-09-18 v2.8.3 功能与问题.md",
        "2026-09-25 v2.9.0 功能与问题.md",
        "USP版本号速查.md",
    ]:
        (d / name).write_text("x", encoding="utf-8")
    return tmp_path


def test_list_and_match_versions(tmp_path):
    kb = _make_history(tmp_path)
    vs = vc.list_release_versions(kb_root=kb)
    assert set(vs) == {"0.1", "2.8.0", "2.8.3", "2.9.0"}
    assert vc.match_release_versions("v2.8.3 修复了哪些问题", kb_root=kb) == ["2.8.3"]
    assert vc.match_release_versions("2.9.0版本新增了什么", kb_root=kb) == ["2.9.0"]
    assert vc.match_release_versions("V0.1 早期构建", kb_root=kb) == ["0.1"]
    assert vc.match_release_versions("v2.8.3 和 2.9.0 对比", kb_root=kb) == ["2.8.3", "2.9.0"]
    # 未知版本/非版本数字不触发
    assert vc.match_release_versions("v3.14.15 的事", kb_root=kb) == []
    assert vc.match_release_versions("10.10.10.202 登录不上", kb_root=kb) == []
    assert vc.match_release_versions("错误码 2.8 是什么", kb_root=kb) == []


def test_version_source_files(tmp_path):
    kb = _make_history(tmp_path)
    files = vc.version_source_files(["2.8.3"], kb_root=kb)
    assert files == ["USP/release_notes/版本历史/2026-09-18 v2.8.3 功能与问题.md"]


class _FakeResult:
    def __init__(self, rid, title, *, vector_score=0.0, sparse_score=0.0, domain="", sub_domain=""):
        self.id = rid
        self.title = title
        self.vector_score = vector_score
        self.sparse_score = sparse_score
        self.domain = domain
        self.sub_domain = sub_domain


def _platform_with_fake_retriever(calls, ret):
    p = AiDiagnosisPlatform()
    r = type("R", (), {})()

    async def retrieve_domain_dual(query, domain, top_k=8, query_filter=None):
        calls.append({"query": query, "domain": domain, "top_k": top_k, "filter": query_filter})
        return ret() if callable(ret) else ret

    r.retrieve_domain_dual = retrieve_domain_dual
    p._retriever = r
    return p


async def test_version_history_retrieve_filters_release_files(monkeypatch):
    monkeypatch.setattr(vc, "match_release_versions", lambda q, kb_root=None: ["2.8.3"])
    monkeypatch.setattr(vc, "version_source_files", lambda vs, kb_root=None: [
        "USP/release_notes/版本历史/2026-09-18 v2.8.3 功能与问题.md"])
    calls = []
    p = _platform_with_fake_retriever(calls, (
        [_FakeResult("a", "v2.8.3（2026-09-18） 功能与问题", vector_score=0.5)],
        [],
    ))
    out = await p._version_history_retrieve("v2.8.3 修复了哪些问题")
    assert [r.id for r in out] == ["a"]
    assert out[0].domain == "team"
    assert len(calls) == 1 and calls[0]["domain"] == "team"
    flt = calls[0]["filter"]
    cond = flt.must[0]
    assert cond.key == "source_file"
    assert list(cond.match.any) == ["USP/release_notes/版本历史/2026-09-18 v2.8.3 功能与问题.md"]


async def test_version_history_retrieve_skips_when_no_version(monkeypatch):
    monkeypatch.setattr(vc, "match_release_versions", lambda q, kb_root=None: [])
    calls = []
    p = _platform_with_fake_retriever(calls, ([], []))
    assert await p._version_history_retrieve("自动门对接失败怎么办") == []
    assert calls == []


async def test_version_history_retrieve_tolerates_error(monkeypatch):
    monkeypatch.setattr(vc, "match_release_versions", lambda q, kb_root=None: ["2.8.3"])
    monkeypatch.setattr(vc, "version_source_files", lambda vs, kb_root=None: [
        "USP/release_notes/版本历史/2026-09-18 v2.8.3 功能与问题.md"])

    def boom():
        raise TimeoutError("qdrant timeout")

    p = _platform_with_fake_retriever([], boom)
    assert await p._version_history_retrieve("v2.8.3 修复了哪些问题") == []

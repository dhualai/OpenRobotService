# -*- coding: utf-8 -*-
"""型号目录召回单测：查询里的车型前缀（XP1 → XP1201/XP1151…）匹配产品目录。

背景：生产实锤「XP1的通道要求」漏答 XP1201 的「单侧取卸货通道宽度仅2.3m」——
产品目录在 company 域被手册/工单噪音淹没，进不了精排池。
"""
from pathlib import Path

import pytest

from ai.core import model_catalog as mc
from ai.agents.AiDiagnosisPlatform.pipeline import AiDiagnosisPlatform


def _make_catalog(tmp_path: Path) -> Path:
    root = tmp_path
    d = root / "company" / "product_catalog"
    d.mkdir(parents=True)
    for name in ["XP1151", "XP1152", "XP1153", "XP1201", "XPL201", "XPL201P", "XPL201T", "XTD-H30", "XCS101U"]:
        (d / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    (d / "index.md").write_text("# index\n", encoding="utf-8")
    return root


def test_extract_model_tokens():
    assert mc.extract_model_tokens("XP1的通道要求") == ["XP1"]
    assert mc.extract_model_tokens("xp1201 的通道宽度") == ["XP1201"]
    assert mc.extract_model_tokens("XCS101U通道") == ["XCS101U"]
    assert mc.extract_model_tokens("GB/T 45750 安全通道要求") == []
    assert mc.extract_model_tokens("v2.11 版本更新了什么") == []


def test_match_catalog_models_prefix_and_exact(tmp_path):
    kb = _make_catalog(tmp_path)
    # 前缀命中 XP1* 全系（含用户常说的简写 XP1）
    assert mc.match_catalog_models("XP1的通道要求", kb_root=kb) == ["XP1151", "XP1152", "XP1153", "XP1201"]
    # 完整型号 → 只取精确匹配，不带出同前缀的其他车型
    assert mc.match_catalog_models("XP1201的通道宽度", kb_root=kb) == ["XP1201"]
    assert mc.match_catalog_models("XPL201 参数", kb_root=kb) == ["XPL201"]
    # 不完整前缀（XPL20）→ 命中族内多款
    assert mc.match_catalog_models("XPL20 参数", kb_root=kb) == ["XPL201", "XPL201P", "XPL201T"]
    # 带连字符型号（正则抽不出，兜底全量归一化匹配）
    assert mc.match_catalog_models("XTD-H30 的载重", kb_root=kb) == ["XTD-H30"]
    # 普通问题不误触发
    assert mc.match_catalog_models("自动门对接失败怎么排查", kb_root=kb) == []
    assert mc.match_catalog_models("通道宽度要求多少", kb_root=kb) == []


def test_catalog_source_files(tmp_path):
    assert mc.catalog_source_files(["XP1201", "XP1151"]) == [
        "product_catalog/XP1201.md", "product_catalog/XP1151.md"]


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


async def test_model_catalog_retrieve_filters_catalog_files(monkeypatch):
    monkeypatch.setattr(mc, "match_catalog_models", lambda q, kb_root=None: ["XP1201", "XP1151"])
    calls = []
    p = _platform_with_fake_retriever(calls, (
        [_FakeResult("a", "XP1201 薄背搬运式机器人", vector_score=0.45)],
        [_FakeResult("b", "XP1151 点对点智能搬运机器人", sparse_score=0.4)],
    ))
    out = await p._model_catalog_retrieve("XP1的通道要求")
    assert [r.id for r in out] == ["a", "b"]
    assert all(r.domain == "company" and r.sub_domain == "product_catalog" for r in out)
    assert len(calls) == 1 and calls[0]["domain"] == "company"
    flt = calls[0]["filter"]
    cond = flt.must[0]
    assert cond.key == "source_file"
    assert list(cond.match.any) == ["product_catalog/XP1201.md", "product_catalog/XP1151.md"]


async def test_model_catalog_retrieve_skips_when_no_model(monkeypatch):
    monkeypatch.setattr(mc, "match_catalog_models", lambda q, kb_root=None: [])
    calls = []
    p = _platform_with_fake_retriever(calls, ([], []))
    assert await p._model_catalog_retrieve("自动门对接失败") == []
    assert calls == []


async def test_model_catalog_retrieve_tolerates_retrieval_error(monkeypatch):
    monkeypatch.setattr(mc, "match_catalog_models", lambda q, kb_root=None: ["XP1201"])

    def boom():
        raise TimeoutError("qdrant timeout")

    p = _platform_with_fake_retriever([], boom)
    assert await p._model_catalog_retrieve("XP1的通道要求") == []

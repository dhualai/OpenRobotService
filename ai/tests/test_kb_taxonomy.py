# -*- coding: utf-8 -*-
"""KB 文档元数据 / 诊断卡锚点入 payload 单测。"""

import json
from pathlib import Path

from ai.core import kb_taxonomy as tax
from ai.ingestion.parsers.kb_markdown import KBDomainIngester


def test_infer_doc_type_and_module():
    assert tax.infer_doc_type("team", "USP/diagnosis_cards/task/KB-TASK-002.md") == "diagnosis_card"
    assert tax.infer_module("team", "USP/diagnosis_cards/task/KB-TASK-002.md") == "task"
    assert (
        tax.infer_doc_type("team", "USP/release_notes/版本历史/2026-09-18 v2.8.3 功能与问题.md")
        == "release_note"
    )
    assert tax.infer_doc_type("team", "USP/release_notes/版本历史/USP版本号速查.md") == "release_index"
    assert tax.infer_module("team", "USP/manual/manual.md") == "USP/manual"
    assert tax.infer_doc_type("team", "kb_supplement/x.md") == "kb_supplement"
    assert tax.infer_doc_type("team", "USP/api接口/USP产品接口文档.md") == "api_doc"
    assert tax.infer_doc_type("team", "USP/api接口/USP编排接口文档.md") == "api_doc"
    assert tax.infer_module("team", "USP/api接口/USP产品接口文档.md") == "USP/api接口"
    assert tax.sub_domain_label("USP/api接口") == "📘 接口文档"
    assert tax.infer_doc_type("company", "product_catalog/index.md") == "product_catalog_index"
    assert tax.infer_doc_type("company", "product_catalog/XP1201.md") == "product_catalog"
    assert tax.infer_doc_type("company", "vehicle_models/XQE/30_实施.md") == "vehicle_model_doc"
    assert tax.infer_module("company", "vehicle_models/XQE/30_实施.md") == "XQE"
    assert tax.infer_doc_type("industry", "standards/gbt45750_2025_agv_safety.md") == "standard"
    assert tax.infer_module("industry", "standards/gbt45750_2025_agv_safety.md") == "standards"
    assert tax.infer_doc_type("industry", "scenarios/01_demo.md") == "industry_doc"
    assert tax.sub_domain_label("market") == "🏭 行业·市场"
    assert tax.sub_domain_label("scenarios") == "🏭 行业·场景"
    assert tax.sub_domain_label("operations") == "🏭 行业·运维"
    assert tax.sub_domain_label("行业与市场") == "🏭 行业·市场"
    assert tax.sub_domain_label("运维与故障") == "🏭 行业·运维"
    assert tax.sub_domain_label("usp_cards") == "🔍 诊断卡"
    assert tax.sub_domain_label("USP/release_notes/版本历史") == "📅 版本历史"
    assert tax.sub_domain_label("whatever") == "📄 whatever"


CARD = """---
id: KB-TASK-002
title: 任务一直不被调度
domain: task
modules: [Base]
severity: high
symptom_terms: [任务不被调度, 任务卡在调度中]
anchors:
  error_codes: []
  error_keys: []
  log_patterns:
    - "refresh unallocatedTask error:{*}"
    - "task scheduler error:{*}"
  ui_paths: ["/mission/table", "/robots"]
  code_refs:
    - "Base/src/business/task/TaskScheduler.py:620"
version_min: ""
related_cards: [KB-TASK-003]
---

## 现象

任务卡在调度中。
"""


def _write(tmp_path: Path, rel: str, text: str):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def test_diagnosis_card_payload_has_all_anchors_and_meta(tmp_path):
    _write(tmp_path, "team/USP/diagnosis_cards/task/KB-TASK-002.md", CARD)
    ing = KBDomainIngester(domain="team", kb_root=tmp_path)
    ing.source_paths = [tmp_path / "team/USP/diagnosis_cards/task/KB-TASK-002.md"]
    entries = ing.parse()
    assert len(entries) == 1
    chunks = [ing.to_chunk(e) for e in entries]
    pl = chunks[0].payload
    assert pl["doc_type"] == "diagnosis_card"
    assert pl["module"] == "task"
    assert pl["applicable_version"] == tax.DEFAULT_APPLICABLE_VERSION
    assert pl["owner"] == tax.DEFAULT_OWNER
    assert pl["card_id"] == "KB-TASK-002"
    assert pl["card_domain"] == "task"
    assert pl["severity"] == "high"
    assert pl["ui_paths"] == ["/mission/table", "/robots"]
    assert pl["modules"] == ["Base"]
    assert pl["related_cards"] == ["KB-TASK-003"]
    assert any("refresh unallocatedTask error" in x for x in pl["log_patterns"])
    assert pl["code_refs"] == ["Base/src/business/task/TaskScheduler.py:620"]
    assert pl["symptom_terms"] == ["任务不被调度", "任务卡在调度中"]


def test_manifest_override_applied_to_payload(tmp_path):
    _write(tmp_path, "team/USP/manual/manual.md", "## 第一节\n\n内容\n")
    meta = tmp_path / "_meta"
    meta.mkdir()
    (meta / "kb_manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "defaults": {"applicable_version": "v2.11.2", "owner": "USP 产品团队"},
                "files": {
                    "team/USP/manual/manual.md": {
                        "doc_type": "manual",
                        "module": "USP/manual",
                        "applicable_version": "v2.11.3",
                        "owner": "手册组",
                    },
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ing = KBDomainIngester(domain="team", kb_root=tmp_path)
    ing.source_paths = [tmp_path / "team/USP/manual/manual.md"]
    chunks = [ing.to_chunk(e) for e in ing.parse()]
    assert chunks
    pl = chunks[0].payload
    assert pl["doc_type"] == "manual"
    assert pl["applicable_version"] == "v2.11.3"
    assert pl["owner"] == "手册组"

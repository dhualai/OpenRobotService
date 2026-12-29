# -*- coding: utf-8 -*-
import json
from pathlib import Path


def _load_lint():
    import importlib.util

    p = Path(__file__).resolve().parents[1] / "scripts" / "kb_lint.py"
    spec = importlib.util.spec_from_file_location("kb_lint_mod", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


kb_lint = _load_lint()

CARD = """---
id: KB-TEST-001
title: 测试卡片
domain: task
modules: [Base]
severity: high
symptom_terms: [测试]
anchors:
  error_codes: []
  log_patterns: []
  ui_paths: ["/monitor"]
  code_refs: []
version_min: ""
related_cards: []
---

## 现象
测试现象
"""


def _make_kb(tmp_path: Path, card_text: str = CARD, extra_files: dict | None = None) -> Path:
    kb = tmp_path / "kb"
    rel = "team/USP/diagnosis_cards/task/KB-TEST-001.md"
    p = kb / rel
    p.parent.mkdir(parents=True)
    p.write_text(card_text, encoding="utf-8")
    meta = kb / "_meta"
    meta.mkdir()
    (meta / "kb_manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "defaults": {"applicable_version": "v2.11.2", "owner": "USP 产品团队"},
                "files": {
                    rel: {
                        "doc_type": "diagnosis_card",
                        "module": "task",
                        "applicable_version": "v2.11.2",
                        "owner": "USP 产品团队",
                    }
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    for r, t in (extra_files or {}).items():
        fp = kb / r
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(t, encoding="utf-8")
    return kb


def test_lint_clean_kb_passes(tmp_path):
    kb = _make_kb(tmp_path)
    errors, warnings, stats = kb_lint.lint(kb, Path("Z:/no-such-front-repo"))
    assert errors == []
    assert stats["cards"] == 1
    assert any("跳过 ui_paths 路由校验" in w for w in warnings)


def test_lint_catches_errors(tmp_path):
    kb = _make_kb(
        tmp_path,
        card_text=CARD.replace("severity: high\n", "").replace("## 现象", "## 现象\n请联系售后"),
        extra_files={
            "team/USP/manual/manual.md": "## 章节\n![x](media/missing.png)\n",
            "team/USP/manual/manual.md.bak_1": "old",
        },
    )
    errors, warnings, _ = kb_lint.lint(kb, Path("Z:/no-such-front-repo"))
    joined = "\n".join(errors)
    assert "诊断卡缺 severity" in joined
    assert "售后" in joined
    assert "图片缺失" in joined
    assert "备份/临时文件" in joined
    assert "manifest 缺少" in joined

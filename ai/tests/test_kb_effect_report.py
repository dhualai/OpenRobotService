# -*- coding: utf-8 -*-
import importlib.util
import json
from pathlib import Path


def _load_mod(name: str):
    p = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_mod", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


eff = _load_mod("kb_effect_report")


def test_latest_date(tmp_path):
    proc = tmp_path / "prod" / "processed"
    proc.mkdir(parents=True)
    (proc / "weekly_20261130.json").write_text("{}", encoding="utf-8")
    (proc / "weekly_20261214.json").write_text("{}", encoding="utf-8")
    (proc / "weekly_20261214.md").write_text("x", encoding="utf-8")
    assert eff._latest_date(proc) == "20261214"


def test_build_report_minimal(tmp_path):
    export_dar = tmp_path / "export_dar"
    proc = export_dar / "prod" / "processed"
    proc.mkdir(parents=True)
    (proc / "weekly_20260101.json").write_text(
        json.dumps({"dar_rates": {"L2_人工": "x"}, "kb_gap": "g", "fail_top": []}), encoding="utf-8"
    )
    (proc / "unanswered_20260101.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "cid": "1",
                        "astart": 0,
                        "q": "任务卡在调度中",
                        "pre": "未覆盖",
                        "type": "故障处置",
                        "at": "2026-01-01 10:00",
                    },
                    {
                        "cid": "2",
                        "astart": 0,
                        "q": "怎么配置库位",
                        "pre": "未直答",
                        "type": "操作指引",
                        "at": "2026-01-01 11:00",
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (proc / "retrieval_check_20260101.json").write_text("[]", encoding="utf-8")
    kb = tmp_path / "kb"  # 空 KB：不建 domain 目录，chunk index 为空
    rep = eff.build_report(export_dar, "prod", "20260101", kb)
    assert rep["unanswered_total"] == 2
    assert rep["matched_retrieval_check"] == 0
    assert rep["coverage_gap_no_doc"] == 2
    assert rep["by_pre_type"]
    md = eff.render_md(rep)
    assert "知识库文档级效果报告" in md

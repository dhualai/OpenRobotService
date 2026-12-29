# -*- coding: utf-8 -*-
"""ledger.py 台账生成：判定表解析与准确率聚合的单测。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import ledger  # noqa: E402


def test_load_verdicts_parse(tmp_path):
    md = """# AI Review 误报台账（观察期）

## 观察期意见台账

| 日期 | PR | 级别 | 意见摘要 | 判定（有效/误报/无法判定） | 备注 |
|---|---|---|---|---|---|
| 2026-11-23 | #492 | 高危(快筛) | 删列风险+疑似密钥 ×3 | 误报 | 自命中 |
| 2026-11-23 | #492 | 高危(快筛) | ai-review.yml 工作流提醒 | 有效 | 信息性 |
| 2026-11-23 | #501 | 高危(快筛) | workflow 变更 ×2 | 有效 | 提示成立 |
| 2026-11-23 | #495 | 高危(AI) | UTC 锚点提醒 | 有效 | 方向正确 |
| | | | | | |

## 观察期小结
"""
    p = tmp_path / "evaluation.md"
    p.write_text(md, encoding="utf-8")
    v = ledger.load_verdicts(str(p))
    assert v[492]["快筛"] == [("误报", 3), ("有效", 1)]
    assert v[501]["快筛"] == [("有效", 2)]
    assert v[495]["AI"] == [("有效", 1)]      # 级别列含 AI → AI 层


def test_render_accuracy_weighted():
    verdicts = {492: {"快筛": [("误报", 3), ("有效", 1)]},
                501: {"快筛": [("有效", 2)]},
                516: {"快筛": [("误报", 1)]}}
    data = [{"pr": 492, "created": "2026-11-23T06:08", "runs": 2,
             "sentinel": 0, "report": True,
             "items": [{"level": "快筛", "path": "a.yml",
                        "desc": "工作流提醒"}]},
            {"pr": 501, "created": "2026-11-23T10:03", "runs": 1,
             "sentinel": 0, "report": True, "items": []},
            {"pr": 516, "created": "2026-11-25T04:54", "runs": 1,
             "sentinel": 0, "report": True, "items": []}]
    block = ledger.render(data, "2026-11-23T06:00Z", verdicts)
    assert "有效 3 / 误报 4 = 43%" in block   # (1+2)/(3+1+2+1) 按条数加权
    assert "误报（×3） / 有效（×1）" in block   # 流水行拼接多批次判定
    assert "#516 | 快筛" not in block          # 无 items 的 PR 不进流水
    assert "快筛自检率 | 3/3 = 100%" in block


REPORT_BODY = """<!-- ors-ai-review:fp=abc12345 -->
### 🔴 必须采纳

- `backend/app/services/x.py:281`：SQL 拼接——疑似字符串拼接 SQL ✅ **采纳**（@junlei.zhang 12-03）
- 📍 `backend/app/services/x.py:556`：宽表查询未分页 ❌ **不予采纳**：误报（@junlei.zhang 12-03）

### 🟡 选择采纳（建议关注）

- `.github/workflows/test-gate.yml`：CI/CD 工作流——工作流变更影响门禁行为
"""


def test_parse_report_items_extracts_verdicts():
    items = ledger.parse_report_items(REPORT_BODY)
    assert [it["verdict"] for it in items] == ["adopt", "reject", None]
    # 处置标记从 desc 展示中剥离
    assert items[0]["desc"] == "SQL 拼接——疑似字符串拼接 SQL"
    assert items[1]["path"] == "backend/app/services/x.py:556"   # 📍 行也进流水


def test_parse_report_items_level_by_section():
    body = ("### 🔴 规则快筛命中 1 项高危\n\n"
            "- `.github/workflows/a.yml`：工作流——变更影响门禁\n"
            "### 🔴 必须采纳\n\n"
            "- `b.py:1`：SQL 拼接——风险\n")
    items = ledger.parse_report_items(body)
    assert [it["level"] for it in items] == ["快筛", "AI"]


def test_render_verdict_progress_row():
    data = [{"pr": 607, "created": "2026-12-03T02:00", "runs": 1,
             "sentinel": 0, "report": True, "items": [
                 {"level": "AI", "path": "a.py:281", "desc": "SQL 拼接",
                  "verdict": "adopt"},
                 {"level": "AI", "path": "a.py:556", "desc": "未分页",
                  "verdict": "reject"},
                 {"level": "AI", "path": "b.yml", "desc": "工作流提醒",
                  "verdict": None}]}]
    block = ledger.render(data, "2026-11-23T06:00Z", {})
    assert "意见处置 | 已判 2 / 3（采纳 1 · 不予采纳 1）" in block
    assert "#607 | AI | `a.py:281` SQL 拼接 | ✅ 采纳 |" in block
    assert "#607 | AI | `b.yml` 工作流提醒 | 待判定 |" in block


def test_render_verdict_mark_overrides_manual_table():
    # PR 评论处置标记优先于人工台账表判定
    data = [{"pr": 516, "created": "2026-11-25T04:54", "runs": 1,
             "sentinel": 0, "report": True,
             "items": [{"level": "快筛", "path": "a.tsx",
                        "desc": "命令/动态执行", "verdict": "adopt"}]}]
    verdicts = {516: {"快筛": [("误报", 1)]}}
    block = ledger.render(data, "2026-11-23T06:00Z", verdicts)
    assert "`a.tsx` 命令/动态执行 | ✅ 采纳 |" in block


def test_week_start_for_utc8_monday_boundary():
    # 周日 23:59（UTC+8）仍属上周；周一 00:00（UTC+8）起算新一周
    assert ledger.week_start_for("2026-12-13T15:59:00Z") == "2026-12-07"
    assert ledger.week_start_for("2026-12-13T16:00:00Z") == "2026-12-14"


def test_week_bounds_rejects_non_monday():
    import pytest
    assert ledger.week_bounds("2026-12-14") == (
        "2026-12-13T16:00:00Z", "2026-12-20T16:00:00Z")
    with pytest.raises(ValueError):
        ledger.week_bounds("2026-12-15")


def test_parse_report_items_index_and_verdict_meta():
    body = (
        "### 🔴 规则快筛命中（确定性）\n\n"
        "- `.github/workflows/a.yml`：工作流变更 ❌ **不予采纳**：误报（@junlei.zhang 12-03）\n\n"
        "### 🔴 必须采纳\n\n"
        "- 📍 `backend/x.py:281`：SQL 拼接 ✅ **采纳**（@junlei.zhang 12-04）\n"
    )
    items = ledger.parse_report_items(body)
    assert [it["item_index"] for it in items] == [1, 2]
    assert [it["level"] for it in items] == ["快筛", "AI"]
    assert items[0]["verdict"] == "reject"
    assert items[0]["verdict_reason"] == "误报"
    assert items[0]["verdict_by"] == "junlei.zhang"
    assert items[1]["path"] == "backend/x.py:281"
    assert items[1]["line"] == 281
    assert items[1]["verdict"] == "adopt"


def test_parse_quick_items_default_level():
    body = ("<!-- ors-ai-review:quick -->\n**🔴 必须采纳（高危）**\n\n"
            "- `frontend/package.json`：依赖变更——前端依赖引入需要确认\n")
    items = ledger.parse_report_items(body, default_level="快筛")
    assert items[0]["level"] == "快筛"
    assert items[0]["item_index"] == 1


def test_parse_report_items_keeps_unpinned_bullet():
    """深度报告未钉行内条目用 `- • ` 前缀，台账不得漏统计。"""
    body = ("### 🔴 必须采纳\n\n"
            "- 📍 `a.py:10`：已钉行内问题\n"
            "- • `b.py`：未钉行内问题\n")
    items = ledger.parse_report_items(body)
    assert [it["path"] for it in items] == ["a.py:10", "b.py"]
    assert [it["item_index"] for it in items] == [1, 2]


def test_parse_quick_comment_line_outside_backticks():
    """快筛评论行号为 `- \`path\`:1：...`（行号在反引号外），台账不得漏统计。"""
    body = ("<!-- ors-ai-review:quick -->\n**🟡 选择采纳（建议关注）**\n\n"
            "- `a/b.py`:18：未声明依赖——import x 未声明\n"
            "- `c/d.yml`：CI/CD 工作流——变更影响门禁\n")
    items = ledger.parse_report_items(body, default_level="快筛")
    assert [it["path"] for it in items] == ["a/b.py", "c/d.yml"]
    assert [it["level"] for it in items] == ["快筛", "快筛"]
    assert items[0]["desc"].startswith("未声明依赖")


def test_build_payload_weeks():
    data = [
        {"pr": 1, "week_start": "2026-12-07", "items": []},
        {"pr": 2, "week_start": "2026-12-14", "items": []},
        {"pr": 3, "week_start": "2026-12-07", "items": []},
    ]
    payload = ledger.build_payload(data, "2026-12-06T16:00:00Z")
    assert payload["weeks"] == ["2026-12-07", "2026-12-14"]
    assert len(payload["prs"]) == 3
    assert payload["generated_at"].endswith("Z")

# -*- coding: utf-8 -*-
"""verdict.py 意见处置打标：条目定位/打标/覆盖/回落与参数校验的单测。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import pytest  # noqa: E402

import verdict  # noqa: E402

REPORT_BODY = """<!-- ors-ai-review:fp=abc12345 -->
## 🤖 AI 检视报告

**PR #607** · `abc1234` · 2026-12-03 10:00:00
<!-- ors-ai-review:delta -->

### 🔴 必须采纳

- `backend/app/modules/admin/services/learning_service.py:281`：SQL 拼接——疑似字符串拼接 SQL
- 📍 `backend/app/modules/admin/services/learning_service.py:556`：宽表查询未分页

### 🟡 选择采纳（建议关注）

- `.github/workflows/test-gate.yml`：CI/CD 工作流——工作流变更影响构建/部署/门禁行为

---
🪵 本报告不阻塞合并 · 由人工复核决定 · deepseek-v4-flash
"""


def test_item_rows_includes_pinned_lines():
    # 普通条目与行内钉回（📍）都算意见条目
    assert len(verdict.item_rows(REPORT_BODY)) == 3


def test_apply_adopt_appends_tail():
    out = verdict.apply_verdict(REPORT_BODY, 1, "adopt", None,
                                "junlei.zhang", date="12-03")
    target = [l for l in out.split("\n") if ":281" in l][0]
    assert target.endswith("✅ **采纳**（@junlei.zhang 12-03）")
    # 其余行不受影响
    assert "🪵 本报告不阻塞合并" in out


def test_apply_reject_with_reason():
    out = verdict.apply_verdict(REPORT_BODY, 3, "reject", "信息性锚点，已知变更",
                                "ros.show", date="12-03")
    target = [l for l in out.split("\n") if "test-gate.yml" in l][0]
    assert target.endswith(
        "❌ **不予采纳**：信息性锚点，已知变更（@ros.show 12-03）")


def test_apply_overwrites_previous_verdict():
    once = verdict.apply_verdict(REPORT_BODY, 1, "adopt", None,
                                 "junlei.zhang", date="12-03")
    twice = verdict.apply_verdict(once, 1, "reject", "误报：正则自命中",
                                  "junlei.zhang", date="12-04")
    target = [l for l in twice.split("\n") if ":281" in l][0]
    assert "✅" not in target
    assert target.endswith("❌ **不予采纳**：误报：正则自命中（@junlei.zhang 12-04）")


def test_apply_overwrites_with_bracketed_reason():
    # reason 含全角括号时，起点截断式剥离不能残留旧标记（回归：锚定式正则失配）
    once = verdict.apply_verdict(REPORT_BODY, 1, "adopt", None,
                                 "junlei.zhang", date="12-03")
    twice = verdict.apply_verdict(once, 1, "reject", "误报：正则（自命中）",
                                  "junlei.zhang", date="12-04")
    target = [l for l in twice.split("\n") if ":281" in l][0]
    assert "✅" not in target
    assert target.endswith("❌ **不予采纳**：误报：正则（自命中）（@junlei.zhang 12-04）")


def test_apply_index_out_of_range():
    with pytest.raises(IndexError):
        verdict.apply_verdict(REPORT_BODY, 9, "adopt", None,
                              "junlei.zhang", date="12-03")


def test_build_tail_reason_single_line():
    tail = verdict.build_tail("reject", "第一行\n第二行", "a", "12-03")
    assert "\n" not in tail
    assert "第一行 第二行" in tail


def test_resolve_comment_fallback_quick():
    quick = {"body": "<!-- ors-ai-review:quick -->\n- `a.py`：x——y"}
    hit, layer = verdict.resolve_comment([quick], "deep")
    assert layer == "quick" and hit is quick
    miss, layer2 = verdict.resolve_comment([], "quick")
    assert miss is None and layer2 == "quick"


def test_resolve_comment_prefers_deep():
    deep = {"body": "<!-- ors-ai-review:report -->\n## 报告"}
    quick = {"body": "<!-- ors-ai-review:quick -->\n- `a.py`：x——y"}
    hit, layer = verdict.resolve_comment([quick, deep], "deep")
    assert layer == "deep" and hit is deep


def test_list_items_with_sections():
    rows = verdict.list_items(REPORT_BODY)
    assert [r[0] for r in rows] == [1, 2, 3]
    assert rows[0][1] == "🔴 必须采纳"
    assert rows[2][1] == "🟡 选择采纳"


def test_main_reject_requires_reason():
    # --reject 不给 --reason 应拒绝执行（退出码 2），不触网
    argv = sys.argv
    sys.argv = ["verdict.py", "--pr", "0", "--item", "1", "--reject"]
    try:
        rc = verdict.main()
    finally:
        sys.argv = argv
    assert rc == verdict.EXIT_USAGE

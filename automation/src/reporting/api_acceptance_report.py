"""Render the API results carried by one test deployment attempt."""

from __future__ import annotations

from collections import Counter
from html import escape
import re

if __package__:
    from .report_data import actions_step_links
else:
    from report_data import actions_step_links


STATUS = {
    "passed": "通过",
    "failed": "失败",
    "skipped": "跳过",
    "unverified": "未验证",
}
LOG_STEPS = {
    "quality-api": ("Automation tests (non-blocking)", "Run main-flow API tests"),
    "quality-detail": ("Automation tests (non-blocking)", "Run remaining API tests (advisory)"),
    "real": ("Real backend smoke (non-blocking)", "Run real backend smoke tests"),
    "contract": ("Real backend smoke (non-blocking)", "Run OpenAPI contract smoke"),
    "scenarios": ("Ticket functional cases (deploy range)", "Run real scenario tests"),
}

API_ACCEPTANCE_STYLE = (
    '.api-acceptance{margin:24px 0}'
    '.api-acceptance details{border:1px solid #d8dee4;border-radius:8px;background:#fff}'
    '.api-acceptance summary{padding:12px;cursor:pointer;font-weight:600}'
    '.api-acceptance .api-content{padding:0 12px 12px}'
    '.api-acceptance .api-scroll{overflow-x:auto}'
    '.api-acceptance .api-counts{display:inline-flex;flex-wrap:wrap;gap:6px 14px;margin-left:10px}'
    '.api-acceptance .api-fail{color:#a02020}'
    '.api-acceptance p{color:#57606a;font-size:13px}'
    '.api-acceptance td{overflow-wrap:anywhere}'
    '.api-acceptance .api-all{margin-top:14px}'
)


def api_log_links(evidence: dict, pages: list, repository: str) -> dict[str, str]:
    """Resolve log URLs from the source attempt's Actions jobs response."""
    return actions_step_links(pages, repository, evidence["run_id"], evidence["attempt"], LOG_STEPS)


def _link(url: str, label: str) -> str:
    if not re.fullmatch(
        r"https://github\.com/[\w.-]+/[\w.-]+/actions/runs/[1-9]\d*/"
        r"(?:attempts/[1-9]\d*|job/[1-9]\d*(?:#step:[1-9]\d*:1)?)",
        url,
    ):
        return "—"
    return f'<a href="{escape(url)}">{escape(label)}</a>'


def api_acceptance_totals(
    evidence: dict, *, run_id: str, attempt: str, commit: str,
) -> tuple[Counter[str], int] | None:
    """Use counts only when the API evidence matches this deployment attempt."""
    if (
        not run_id or not attempt or not commit
        or any(evidence.get(k) != v for k, v in (
            ("run_id", run_id), ("attempt", attempt), ("commit", commit),
        ))
        or not evidence.get("suites")
    ):
        return None

    totals = Counter()
    for suite in evidence["suites"]:
        totals.update(suite["counts"])
    return totals, sum(suite["incomplete"] for suite in evidence["suites"])


def api_pass_text(totals: Counter[str]) -> str:
    completed = totals["passed"] + totals["failed"]
    return f'{totals["passed"]}/{completed} 通过' if completed else "通过 0"


def render_api_acceptance(
    evidence: dict, *, run_id: str, attempt: str, commit: str,
) -> str:
    """Render the API section only when its deployment identity matches this report."""
    summary = api_acceptance_totals(evidence, run_id=run_id, attempt=attempt, commit=commit)
    if summary is None:
        return ""
    totals, incomplete = summary
    suites = evidence["suites"]
    links = evidence.get("log_links", {})
    suite_rows = []
    failure_rows = []
    case_rows = []
    for suite in suites:
        label = escape(suite["label"])
        counts = suite["counts"]
        cells = "".join(f"<td>{counts.get(status, 0)}</td>" for status in STATUS)
        note = "证据不完整" if suite["incomplete"] else "—"
        suite_rows.append(f"<tr><td>{label}</td>{cells}<td>{note}</td></tr>")
        url = links.get(suite["key"], "")
        for case in suite["cases"]:
            status = case["status"]
            name = escape(case["name"])
            reason = escape(case["reason"]) or "—"
            case_rows.append(
                f"<tr><td>{label}</td><td>{name}</td>"
                f"<td>{STATUS[status]}</td><td>{reason}</td></tr>"
            )
            if status == "failed":
                link = _link(url, "查看日志")
                failure_rows.append(
                    f"<tr><td>{label}</td><td>{name}</td><td>{reason}</td><td>{link}</td></tr>"
                )

    counts = "".join(
        f'<span class="{"api-fail" if status == "failed" and totals[status] else ""}">'
        f"{label} {totals[status]}</span>" for status, label in STATUS.items()
    )
    coverage_note = (
        f"<p>{incomplete} 组证据不完整。未验证数量仅统计能核对的用例，详见套件备注。</p>"
        if incomplete else ""
    )
    failure_table = (
        '<h3>失败用例</h3><div class="api-scroll"><table><thead><tr>'
        '<th>套件</th><th>用例</th><th>结果</th><th>原部署日志</th>'
        f'</tr></thead><tbody>{"".join(failure_rows)}</tbody></table></div>'
        if failure_rows else ""
    )
    all_cases = (
        '<details class="api-all"><summary>查看全部接口明细</summary>'
        '<div class="api-scroll"><table><thead><tr>'
        '<th>套件</th><th>用例</th><th>状态</th><th>说明</th></tr></thead>'
        f'<tbody>{"".join(case_rows)}</tbody></table></div></details>'
        if case_rows else '<p>暂无可核对的逐条结果。</p>'
    )
    attempt_link = _link(links.get("attempt", ""), "查看原部署运行")
    return (
        '<section class="api-acceptance" id="api-acceptance"><details>'
        f'<summary>接口自动化<span class="api-counts">{counts}</span></summary>'
        '<div class="api-content">'
        f'<p>提交 {escape(commit[:8])} · 部署运行 {escape(run_id)} · 第 {escape(attempt)} 次 · {attempt_link}</p>'
        '<div class="api-scroll"><table><thead><tr><th>接口套件</th>'
        + "".join(f"<th>{name}</th>" for name in STATUS.values())
        + '<th>备注</th></tr></thead>'
        f'<tbody>{"".join(suite_rows)}</tbody></table></div>'
        f'{coverage_note}{failure_table}{all_cases}</div></details></section>'
    )

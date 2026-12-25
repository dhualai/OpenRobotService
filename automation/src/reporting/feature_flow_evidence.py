"""Capture and render evidence for the Yaorenba feature ticket UI scenarios."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from html import escape
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

import allure
import pytest


_OUTPUT_ENV = "UI_REGRESSION_FEATURE_FLOW_OUTPUT_DIR"
_STEP_RESULTS = {
    "passed": "通过",
    "failed": "未通过",
    "broken": "执行异常",
    "blocked": "未执行（前置条件未满足）",
    "unverified": "本次未验证",
}
_TEST_TITLES = {
    "test_feature_ticket_lifecycle": "功能工单八阶段推进、解决和关闭",
    "test_feature_ticket_stage_number": "阶段选择和详情的编号一致",
    "test_ticket_suspend_resume": "工单暂停与恢复",
    "test_service_account_ticket_transfer": "改派后由新处理人解决，提单人关闭",
}


def _safe_identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError(f"用例和步骤编号仅支持字母、数字、连字符及下划线 ({value!r})")
    return value


def _redact(text: object) -> str:
    message = str(text)
    secrets = {
        value
        for name, value in os.environ.items()
        if name.startswith(("UI_REGRESSION_", "REAL_"))
        and name.endswith(("_PASSWORD", "_TOKEN", "_SECRET"))
        and value
    }
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "[已隐藏]")
    return re.sub(r"(?i)(\bBearer\s+)[\w./+=-]+", r"\1[已隐藏]", message)


class FeatureFlowEvidence:
    """Record steps before running them so blocked downstream work stays visible."""

    def __init__(
        self,
        case_id: str,
        title: str,
        steps: Iterable[tuple[str, str, str, str]],
        *,
        output_dir: str | Path | None = None,
    ) -> None:
        self.case_id = _safe_identifier(case_id)
        configured = output_dir or os.getenv(_OUTPUT_ENV)
        self.output_dir = Path(configured or tempfile.mkdtemp(prefix="ors-feature-flow-"))
        rows = {}
        for step_id, role, action, expected in steps:
            _safe_identifier(step_id)
            if step_id in rows:
                raise ValueError(f"重复的步骤编号 {step_id}")
            rows[step_id] = {
                "role": role,
                "action": action,
                "expected": expected,
                "outcome": "unverified",
            }
        self.data = {
            "case_id": self.case_id,
            "title": title,
            "run_id": self.output_dir.name,
            "trace_id": f"{self.output_dir.name}:{self.case_id}",
            "steps": rows,
        }

    def capture(self, step_id: str, page, label: str = "") -> Path | None:
        """Save a viewport screenshot and attach it to the current reporting step."""
        row = self.data["steps"][step_id]
        screenshots = row.setdefault("screenshots", [])
        number = len(screenshots) + 1
        ticket_id = self.data.get("ticket_id")
        ticket = f"工单{ticket_id}-" if str(ticket_id).isdigit() else ""
        relative_path = (
            Path("screenshots") / self.case_id / f"{ticket}{step_id}-{number:02}.png"
        )
        path = self.output_dir / relative_path
        label = _redact(label or "页面截图")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(path),
                full_page=False,
                mask=[page.locator('input[type="password"]')],
                timeout=5000,
            )
        except Exception as error:
            row.setdefault("screenshot_errors", []).append(_redact(error))
            return None

        screenshots.append({"label": label, "path": relative_path.as_posix()})
        try:
            allure.attach.file(
                str(path),
                name=f"{step_id} {label}",
                attachment_type=allure.attachment_type.PNG,
            )
        except Exception as error:
            row.setdefault("screenshot_errors", []).append(
                f"截图已保存，未能写入 Allure。{_redact(error)}"
            )
        return path

    @contextmanager
    def step(
        self,
        step_id: str,
        page=None,
        screenshot: bool = False,
    ) -> Iterator[dict]:
        row = self.data["steps"][step_id]
        started = time.monotonic()
        with allure.step(f"{step_id} [{row['role']}] {row['action']}"):
            try:
                yield row
            except pytest.skip.Exception as error:
                row["outcome"] = "blocked"
                row["error"] = _redact(error)
                raise
            except (AssertionError, pytest.fail.Exception) as error:
                row["outcome"] = "failed"
                row["error"] = _redact(error) or "页面结果与预期不符"
                raise
            except Exception as error:
                row["outcome"] = "broken"
                row["error"] = _redact(error) or "执行时发生异常"
                raise
            else:
                row["outcome"] = "passed"
            finally:
                row["duration_ms"] = round((time.monotonic() - started) * 1000)
                if "actual" in row:
                    row["actual"] = _redact(row["actual"])
                if page is not None and (screenshot or row["outcome"] in {"failed", "broken"}):
                    label = "失败现场" if row["outcome"] in {"failed", "broken"} else "页面截图"
                    self.capture(step_id, page, label)

    def write(self) -> Path:
        target = self.output_dir / "case-evidence" / f"{self.case_id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_suffix(".tmp")
        pending.write_text(_redact(json.dumps(self.data, ensure_ascii=False, indent=2)), encoding="utf-8")
        pending.replace(target)
        return target


def _html(value: object) -> str:
    return escape(_redact(value))


def _screenshot_links(output: Path, screenshots: list[dict]) -> str:
    links = []
    for screenshot in screenshots:
        relative = Path(screenshot["path"])
        image = (output / relative).resolve()
        if not image.is_relative_to(output) or not image.is_file():
            continue
        url = quote(relative.as_posix(), safe="/")
        links.append(f'<a href="{url}">{_html(screenshot["label"])}</a>')
    return " · ".join(links)


def _step_rows(output: Path, steps: dict) -> str:
    rows = []
    for step_id, step in steps.items():
        outcome = step.get("outcome", "unverified")
        status = _STEP_RESULTS.get(outcome, _STEP_RESULTS["unverified"])
        actual = step.get("actual") or {
            "unverified": "本次未执行到此步骤",
            "passed": "页面结果符合预期",
        }.get(outcome, "执行中断，详情见下方")
        detail = "<br>".join(
            _html(value)
            for value in (actual, step.get("error"), *step.get("screenshot_errors", []))
            if value
        )
        if step.get("http_status"):
            detail += f"<br><small>HTTP {_html(step['http_status'])}</small>"
        defect = str(step.get("defect", ""))
        if re.fullmatch(r"https://usp\.ep-zl\.com/p/app/(?:tasks/\d+|call/ticket/db_\d+)", defect):
            detail += f'<br><a href="{_html(defect)}">已关联生产缺陷</a>'
        if "duration_ms" in step:
            detail += f"<br><small>{_html(step['duration_ms'])} 毫秒</small>"
        links = _screenshot_links(output, step.get("screenshots", []))
        rows.append(
            f"<tr><th scope='row'>{_html(step_id)}</th>"
            f"<td>{_html(step['role'])}</td><td>{_html(step['action'])}</td>"
            f"<td>{_html(step['expected'])}</td><td>{detail}</td>"
            f"<td class='{_html(outcome)}'>{status}</td><td>{links}</td></tr>"
        )
    return "\n".join(rows)


def _case_section(output: Path, case: dict) -> str:
    title, case_id = _html(case["title"]), _html(case["case_id"])
    ticket = _html(case.get("ticket_id") or "未创建")
    context = f"<p>工单号 {ticket} · 运行标识 {_html(case.get('run_id', output.name))}"
    if case.get("cleanup"):
        cleanup = {"failed": "待清理", "closed": "已清理关闭", "not_needed": "业务已关闭", "not_created": "未创建"}
        context += f" · 清理结果 {_html(cleanup.get(case['cleanup'], case['cleanup']))}"
    if case.get("status_before_cleanup"):
        context += f" · 清理前状态 {_html(case['status_before_cleanup'])}"
    if case.get("cleanup_warning"):
        context += f" · {_html(case['cleanup_warning'])}"
    context += "</p>"
    rows = _step_rows(output, case["steps"])
    return (
        f"<section><h2>{title} <small>{case_id}</small></h2>{context}"
        "<div class='table'><table><thead><tr><th>步骤</th><th>角色</th><th>操作</th>"
        "<th>预期结果</th><th>实际结果</th><th>结论</th><th>截图</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div></section>"
    )


def _junit_section(path: Path) -> str:
    if not path.is_file():
        return "<p>本次未生成 pytest 执行记录。请查看运行入口的终端输出。</p>"
    try:
        testcases = ElementTree.parse(path).getroot().iter("testcase")
    except ElementTree.ParseError:
        return "<p>pytest 执行记录读取失败。请查看 junit.xml 和终端输出。</p>"

    rows = []
    for case in testcases:
        name = case.get("name", "")
        base_name = name.split("[", 1)[0]
        title = _TEST_TITLES.get(base_name, name)
        result, message = "通过", ""
        for tag, caption in (
            ("error", "准备或清理异常"),
            ("failure", "未通过"),
            ("skipped", "未执行"),
        ):
            detail = case.find(tag)
            if detail is not None:
                result = caption
                message = detail.get("message") or detail.text or ""
                break
        rows.append(f"<li>{_html(title)} · {result}<br>{_html(message)}</li>")

    content = "".join(rows)
    if not content:
        content = "<li>未收集到用例。请查看 junit.xml 或终端输出。</li>"
    return f"<section><h2>pytest 执行结果</h2><ul>{content}</ul></section>"


def write_summary(
    output_dir: str | Path, *, preflight_error: str = "", title: str = "摇人吧功能工单回归",
) -> Path:
    """Write a browsable Chinese report alongside JUnit and the original screenshots."""
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    sections = []
    if preflight_error:
        sections.append(f"<section><h2>测试未启动</h2><p>{_html(preflight_error)}</p></section>")
    for path in sorted((output / "case-evidence").glob("*.json")):
        case = json.loads(path.read_text(encoding="utf-8"))
        sections.append(_case_section(output, case))
    if not sections:
        sections.append("<p>本次未到达页面操作。下方为用例执行记录。</p>")
    sections.append(_junit_section(output / "junit.xml"))
    if (output / "allure-report" / "index.html").is_file():
        sections.append("<p><a href='allure-report/index.html'>Allure 报告</a></p>")

    destination = output / "summary.html"
    destination.write_text(
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>{_html(title)}</title><style>"
        "body{font:16px/1.55 system-ui,sans-serif;margin:24px;color:#172033;background:#f5f7fa}"
        "section{margin:0 0 24px;padding:16px;background:#fff;border:1px solid #dbe2eb;border-radius:8px}"
        "h1,h2{line-height:1.25}small{color:#475569}.table{overflow:auto}"
        "table{border-collapse:collapse;width:100%;min-width:720px}th,td{padding:8px;text-align:left;"
        "vertical-align:top;border-bottom:1px solid #e2e8f0;overflow-wrap:anywhere}thead{background:#eaf0f7}"
        "tbody th,td:nth-last-child(2){white-space:nowrap}.failed,.broken{color:#9b241c;font-weight:600}"
        ".passed{color:#11663c}.blocked,.unverified{color:#475569}a{color:#124d9b}"
        f"</style></head><body><h1>{_html(title)}</h1>"
        f"{''.join(sections)}</body></html>",
        encoding="utf-8",
    )
    return destination

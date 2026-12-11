"""Record step outcomes and clean data created by the ticket acceptance case."""

import json
from contextlib import contextmanager

import allure

from automation.src.reporting.ticket_return_evidence import ui_failure_code
from automation.src.ui_regression.cleanup import CleanupManager


@contextmanager
def record_step(evidence, key, label, *, complete=True):
    with allure.step(label):
        result = evidence["steps"].setdefault(key, {})
        try:
            yield result
        except AssertionError as error:
            result["outcome"] = "failed"
            if code := ui_failure_code(str(error)):
                result.setdefault("reason", code)
            raise
        except Exception:
            result["outcome"] = "broken"
            raise
        else:
            if complete:
                result["outcome"] = "passed"


def write_evidence(path, evidence):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    pending.replace(path)


def clean_recorded_ticket(runtime, evidence, reporter, ticket_id, title):
    if ticket_id is not None:
        evidence["ticket_id"] = ticket_id
    if ticket_id is None and reporter.conversation_id is None:
        return
    manager = CleanupManager(
        runtime.backend_url,
        u1_username=runtime.u1_username,
        u1_password=runtime.u1_password,
    )
    try:
        with allure.step("独立清理本次测试数据"):
            if ticket_id is not None and evidence["cleanup"] != "not_needed":
                evidence["cleanup"] = "failed"
                result = manager.close_created_ticket(ticket_id, title)
                evidence["cleanup"] = result.outcome
                if result.previous_status:
                    evidence["status_before_cleanup"] = result.previous_status
            if reporter.conversation_id is not None:
                manager.cleanup(conversation_id=reporter.conversation_id)
    finally:
        manager.client.close()

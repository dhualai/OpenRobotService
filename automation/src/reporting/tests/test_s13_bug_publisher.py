"""Keep confirmed S13 failures scoped to one test-site Bug."""

import json

import httpx
import pytest

from automation.src.reporting import s13_bug_publisher as bug
from automation.src.ui_regression.s13_defect import S13_ERROR_DETAIL


ORIGIN = {
    "deployment_commit": "a" * 40,
    "deployment_id": "123",
    "deployment_run_id": "456",
    "deployment_run_attempt": "1",
    "gate_run_id": "789",
    "gate_run_attempt": "2",
}


def observation(scenario, phase, ticket_id):
    return {
        "scenario": scenario, "phase": phase, "ticket_id": ticket_id,
        "http_status": 400, "detail": S13_ERROR_DETAIL,
    }


def evidence():
    return {
        **ORIGIN, "observations": [
            observation("lifecycle", "initial", 11),
            observation("rework", "initial", 12),
            observation("transfer", "initial", 13),
            observation("lifecycle", "recheck", 14),
        ],
    }


class TestSite:
    __test__ = False

    def __init__(self):
        self.calls = []
        self.bugs = []
        self.lookup_error = False
        self.write_error = None

    def respond(self, request):
        assert request.url.host == "usp.ep-zl.com"
        self.calls.append((request.method, request.url.path))
        if request.url.path == "/t/api/auth/login":
            assert request.method == "POST"
            return httpx.Response(200, json={"access_token": "fake-token"})
        assert request.headers["Authorization"] == "Bearer fake-token"
        assert request.url.path == "/t/api/tasks/"
        if request.method == "GET":
            assert request.url.params["project_id"] == bug.PROJECT
            # The live list API returned no Bugs when either filter was sent.
            assert "ticket_type" not in request.url.params and "tag" not in request.url.params
            assert "status" not in request.url.params
            if self.lookup_error:
                return httpx.Response(503)
            title = request.url.params.get("title")
            if title:
                assert title == bug.TITLE and request.url.params["title_op"] == "equals"
                items = [item for item in self.bugs if item.get("title") == title]
            else:
                assert request.url.params["keyword"] == S13_ERROR_DETAIL
                items = self.bugs
            return httpx.Response(200, json={"items": items, "pages": 1})

        payload = json.loads(request.content)
        assert payload["project_id"] == bug.PROJECT
        assert payload["ticket_type"] == "bug"
        assert bug.FINGERPRINT in payload["tags"]
        assert payload["metadata_info"]["automation_defect_fingerprint"] == bug.FINGERPRINT
        assert "fake-token" not in payload["description"]
        assert "mock-password" not in payload["description"]
        assert "首次失败：我要摇人 #11、打回重验 #12、工单转派 #13" in payload["description"]
        assert "同版本复查：新建测试工单 #14" in payload["description"]
        ticket = {**payload, "id": 81}
        if self.write_error != "timed_out_without_commit":
            self.bugs.append(ticket)
        if self.write_error:
            raise httpx.ReadTimeout("test response lost", request=request)
        return httpx.Response(200, json=ticket)

    @property
    def writes(self):
        return self.calls.count(("POST", "/t/api/tasks/"))

    def publish(self, payload, origin=ORIGIN, *, target=bug.TEST_SITE, wait=lambda _: None):
        with httpx.Client(base_url=target, transport=httpx.MockTransport(self.respond)) as client:
            return bug.publish(client, payload, origin, "test-user", "mock-password", wait=wait)


def test_three_cases_file_one_and_reuse_it_after_a_later_deployment():
    site = TestSite()
    decision = site.publish(evidence())
    assert decision == {
        **ORIGIN, "status": "created", "reason": "created", "ticket_id": 81,
        "ticket_url": f"{bug.TEST_SITE}/app/call/ticket/db_81",
        "affected": ["lifecycle", "rework", "transfer"],
    }

    later = {**ORIGIN, "deployment_commit": "b" * 40, "deployment_id": "999"}
    site.bugs[0]["status"] = "closed"
    reused = site.publish({**evidence(), **later}, later)
    assert reused["status"] == "linked"
    assert reused["ticket_id"] == 81
    assert site.writes == 1


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda data: data.update(deployment_id="999"), "origin_mismatch"),
        (lambda data: data["observations"].pop(), "no_matching_recheck"),
        (lambda data: data["observations"][-1].update(ticket_id=11), "no_matching_recheck"),
        (lambda data: data["observations"][-1].update(detail="different"), "no_matching_recheck"),
    ],
)
def test_unconfirmed_evidence_never_logs_in_or_writes(mutate, reason):
    data = evidence()
    mutate(data)
    site = TestSite()

    decision = site.publish(data)

    assert decision["status"] == "not_confirmed"
    assert decision["reason"] == reason
    assert site.calls == []


def test_refuses_a_production_target_before_login():
    site = TestSite()
    decision = site.publish(evidence(), target="https://usp.ep-zl.com/p")
    assert decision["status"] == "failed"
    assert decision["reason"] == "wrong_test_target"
    assert site.calls == []


def test_existing_lookup_failure_stops_before_creation():
    site = TestSite()
    site.lookup_error = True
    decision = site.publish(evidence())
    assert decision["status"] == "failed"
    assert decision["reason"] == "lookup_failed"
    assert site.writes == 0


@pytest.mark.parametrize(
    ("write_error", "status", "reason", "lookups"),
    [
        ("committed_before_timeout", "linked", "recovered", 3),
        ("timed_out_without_commit", "unconfirmed", "create_uncertain", 5),
    ],
)
def test_lost_post_response_is_reconciled_without_a_second_post(write_error, status, reason, lookups):
    site = TestSite()
    site.write_error = write_error
    decision = site.publish(evidence())
    assert decision["status"] == status
    assert decision["reason"] == reason
    assert site.writes == 1
    assert site.calls.count(("GET", "/t/api/tasks/")) == lookups


@pytest.mark.parametrize(
    ("description", "project", "ticket_type", "status"),
    [
        ("最终解决时 complete-step 报错", bug.PROJECT, "bug", "linked"),
        ("最终解决时 next_assignee_id 报错", bug.PROJECT, "bug", "linked"),
        ("关闭工单时 complete-step 报错", bug.PROJECT, "bug", "created"),
        ("最终解决时后端报错", bug.PROJECT, "bug", "created"),
        ("最终解决时 complete-step 报错", "other-project", "bug", "created"),
        ("最终解决时 complete-step 报错", bug.PROJECT, "problem", "created"),
    ],
)
def test_manual_bug_is_linked_only_with_matching_issue_details(description, project, ticket_type, status):
    site = TestSite()
    site.bugs.append({
        "id": 80, "project_id": project, "ticket_type": ticket_type,
        "description": f"{description}「{S13_ERROR_DETAIL}」",
    })

    decision = site.publish(evidence())

    assert decision["status"] == status
    assert decision["ticket_id"] == (80 if status == "linked" else 81)
    assert site.writes == (0 if status == "linked" else 1)


def test_existing_duplicate_candidates_keep_the_oldest_valid_bug():
    site = TestSite()
    issue = {
        "project_id": bug.PROJECT, "title": bug.TITLE, "tags": ["automation-defect", bug.FINGERPRINT],
        "ticket_type": "bug",
    }
    site.bugs.extend([
        {**issue, "id": 83},
        {**issue, "id": 79, "ticket_type": "problem"},
        {**issue, "id": 82},
    ])

    result = site.publish(evidence())

    assert result["status"] == "linked"
    assert result["ticket_id"] == 82
    assert site.writes == 0

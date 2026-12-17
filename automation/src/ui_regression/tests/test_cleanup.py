"""Tests for best-effort test-data cleanup."""

from __future__ import annotations

import json

import httpx
import pytest

from automation.src.ui_regression.cleanup import CleanupManager
from automation.src.ui_regression.db_cleanup import (
    DatabaseCleanupConfig,
    DatabaseCleanupResult,
)


class FakeDatabaseCleanup:
    def __init__(self, result: DatabaseCleanupResult | None = None):
        self.config = DatabaseCleanupConfig(
            host="127.0.0.1",
            port=19402,
            user="cleanup",
            password="secret",
            database="helpdesk_test",
        )
        self.result = result or DatabaseCleanupResult()
        self.filters = []

    def cleanup(self, cleanup_filter, execute=False):
        self.filters.append((cleanup_filter, execute))
        return self.result


def test_cleanup_deletes_ticket_and_conversation():
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/auth/login":
            username = json.loads(request.content)["username"]
            return httpx.Response(200, json={"access_token": f"token-{username}"})
        if request.url.path == "/api/tasks/837":
            assert request.headers["authorization"] == "Bearer token-admin"
            return httpx.Response(204)
        if request.url.path == "/api/call/conversations/11":
            assert request.headers["authorization"] == "Bearer token-u1_auto"
            return httpx.Response(204)
        return httpx.Response(404)

    client = httpx.Client(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handler),
    )
    manager = CleanupManager(
        "http://backend.test",
        admin_username="admin",
        admin_password="admin-pass",
        u1_username="u1_auto",
        u1_password="u1-pass",
        client=client,
    )

    result = manager.cleanup(ticket_id=837, conversation_id=11)

    assert result.ok is True
    assert result.deleted == ["工单", "会话"]
    assert ("DELETE", "/api/tasks/837") in calls
    assert ("DELETE", "/api/call/conversations/11") in calls


def test_cleanup_failure_returns_warning_without_raising():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"access_token": "token"})
        return httpx.Response(500, text="boom")

    client = httpx.Client(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handler),
    )
    manager = CleanupManager(
        "http://backend.test",
        admin_username="admin",
        admin_password="admin-pass",
        client=client,
    )

    result = manager.cleanup(ticket_id=837)

    assert result.ok is False
    assert result.deleted == []
    assert result.warnings[0].resource == "工单"
    assert "HTTP 500" in result.warnings[0].message


def test_cleanup_uses_database_fallback_after_api_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"access_token": "token"})
        if request.url.path == "/api/tasks/837":
            return httpx.Response(500, text="foreign key")
        return httpx.Response(404)

    client = httpx.Client(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handler),
    )
    db_cleanup = FakeDatabaseCleanup(
        DatabaseCleanupResult(
            matched_tasks=[{"id": 837}],
            deleted_rows={"task_comments": 2, "tasks": 1},
        )
    )
    manager = CleanupManager(
        "http://backend.test",
        admin_username="admin",
        admin_password="admin-pass",
        db_cleanup=db_cleanup,
        client=client,
    )

    result = manager.cleanup(ticket_id=837)

    assert result.ok is True
    assert result.deleted == ["工单(数据库补偿)"]
    assert result.database_deleted_rows["tasks"] == 1
    assert db_cleanup.filters[0][0].ticket_id == 837
    assert db_cleanup.filters[0][1] is True


def test_database_fallback_failure_is_a_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"access_token": "token"})
        return httpx.Response(500, text="foreign key")

    client = httpx.Client(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handler),
    )
    manager = CleanupManager(
        "http://backend.test",
        admin_username="admin",
        admin_password="admin-pass",
        db_cleanup=FakeDatabaseCleanup(),
        client=client,
    )

    result = manager.cleanup(ticket_id=837)

    assert result.ok is False
    assert any(
        "数据库补偿" in warning.message
        for warning in result.warnings
    )


def test_cleanup_missing_credentials_is_a_warning():
    manager = CleanupManager("http://backend.test")
    result = manager.cleanup(ticket_id=837, conversation_id=11)

    assert result.ok is False
    assert [warning.resource for warning in result.warnings] == ["工单", "会话"]


def test_close_created_ticket_checks_persisted_status_after_closing_as_creator():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            assert request.url.path == "/t/api/auth/login"
            assert json.loads(request.content)["username"] == "u1"
            return httpx.Response(200, json={"access_token": "creator-token"})
        assert request.headers["authorization"] == "Bearer creator-token"
        if request.method == "PATCH":
            assert request.url.path == "/t/api/tasks/837/status"
            assert json.loads(request.content) == {"status": "closed"}
            return httpx.Response(200)
        assert request.url.path == "/t/api/tasks/837"
        status = "closed" if len(calls) == 4 else "in_progress"
        return httpx.Response(
            200, json={"id": 837, "title": "return case", "project_id": "Leo_test", "status": status},
        )

    with httpx.Client(
        base_url="http://backend.test/t", transport=httpx.MockTransport(handler),
    ) as client:
        manager = CleanupManager("http://backend.test/t", u1_username="u1", u1_password="pw", client=client)
        result = manager.close_created_ticket(837, "return case", expected_project_id="Leo_test")
    assert result.outcome == "closed"
    assert result.previous_status == "in_progress"
    assert calls == [
        ("POST", "/t/api/auth/login"),
        ("GET", "/t/api/tasks/837"),
        ("PATCH", "/t/api/tasks/837/status"),
        ("GET", "/t/api/tasks/837"),
    ]


def test_close_created_ticket_leaves_a_title_mismatch_untouched():
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "creator-token"})
        assert request.method == "GET"
        return httpx.Response(200, json={"id": 837, "title": "different case", "status": "in_progress"})

    with httpx.Client(
        base_url="http://backend.test", transport=httpx.MockTransport(handler),
    ) as client:
        manager = CleanupManager("http://backend.test", u1_username="u1", u1_password="pw", client=client)
        result = manager.close_created_ticket(837, "return case")
    assert result.outcome == "failed"
    assert result.previous_status is None


@pytest.mark.parametrize("project_fields", [{"project_id": "another-project"}, {}])
def test_close_created_ticket_leaves_wrong_or_missing_project_untouched(project_fields):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "creator-token"})
        assert request.method == "GET"
        return httpx.Response(
            200, json={"id": 837, "title": "return case", "status": "in_progress", **project_fields},
        )

    with httpx.Client(
        base_url="http://backend.test", transport=httpx.MockTransport(handler),
    ) as client:
        manager = CleanupManager("http://backend.test", u1_username="u1", u1_password="pw", client=client)
        result = manager.close_created_ticket(837, "return case", expected_project_id="Leo_test")
    assert result.outcome == "failed"
    assert result.previous_status is None


@pytest.mark.parametrize(
    ("readback_project_id", "readback_status"),
    [("Leo_test", "in_progress"), ("another-project", "closed")],
)
def test_close_created_ticket_requires_readback_to_confirm_matching_closed_ticket(
    readback_project_id, readback_status,
):
    patch_sent = False

    def handler(request):
        nonlocal patch_sent
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "creator-token"})
        if request.method == "PATCH":
            patch_sent = True
            return httpx.Response(200)
        assert request.method == "GET"
        return httpx.Response(200, json={
            "id": 837,
            "title": "return case",
            "project_id": readback_project_id if patch_sent else "Leo_test",
            "status": readback_status if patch_sent else "in_progress",
        })

    with httpx.Client(
        base_url="http://backend.test", transport=httpx.MockTransport(handler),
    ) as client:
        manager = CleanupManager("http://backend.test", u1_username="u1", u1_password="pw", client=client)
        result = manager.close_created_ticket(837, "return case", expected_project_id="Leo_test")
    assert patch_sent
    assert result.outcome == "failed"
    assert result.previous_status == "in_progress"

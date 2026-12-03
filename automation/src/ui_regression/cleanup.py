"""Best-effort cleanup for UI regression data."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import allure
import httpx

from .db_cleanup import (
    DatabaseCleanup,
    DatabaseCleanupFilter,
)


@dataclass
class CleanupWarning:
    """One non-fatal cleanup failure."""

    resource: str
    message: str


@dataclass
class CleanupResult:
    """Cleanup outcome that never overrides business test status."""

    deleted: list[str] = field(default_factory=list)
    warnings: list[CleanupWarning] = field(default_factory=list)
    database_deleted_rows: dict[str, int] = field(default_factory=dict)
    ticket_cleaned: bool = False

    @property
    def ok(self) -> bool:
        return not self.warnings


class CleanupManager:
    """Delete test tickets and conversations using authorized test accounts."""

    def __init__(
        self,
        backend_url: str,
        *,
        admin_username: str = "",
        admin_password: str = "",
        u1_username: str = "",
        u1_password: str = "",
        db_cleanup: DatabaseCleanup | None = None,
        client: httpx.Client | None = None,
    ):
        self.client = client or httpx.Client(
            base_url=backend_url.rstrip("/"),
            timeout=30.0,
        )
        self.admin_username = admin_username
        self.admin_password = admin_password
        self.u1_username = u1_username
        self.u1_password = u1_password
        self.db_cleanup = db_cleanup

    def cleanup(
        self,
        *,
        ticket_id: int | None = None,
        conversation_id: int | None = None,
        close_as_reporter: bool = False,
    ) -> CleanupResult:
        result = CleanupResult()
        reporter_ticket_id = ticket_id if close_as_reporter else None

        if ticket_id is not None and not close_as_reporter:
            if not self.admin_username or not self.admin_password:
                result.warnings.append(
                    CleanupWarning("工单", "缺少清理管理员账号，跳过")
                )
            else:
                token = self._login(
                    self.admin_username,
                    self.admin_password,
                    result,
                    "清理管理员",
                )
                if token:
                    result.ticket_cleaned = self._delete(
                        f"/api/tasks/{ticket_id}",
                        token,
                        "工单",
                        result,
                    )
                    if not result.ticket_cleaned:
                        self._database_cleanup(ticket_id, result)

        if conversation_id is not None or reporter_ticket_id is not None:
            if not self.u1_username or not self.u1_password:
                resource = "工单" if reporter_ticket_id is not None else "会话"
                result.warnings.append(CleanupWarning(resource, "缺少 U1 测试账号，跳过"))
            else:
                token = self._login(
                    self.u1_username,
                    self.u1_password,
                    result,
                    "U1",
                )
                if token and reporter_ticket_id is not None:
                    self._close_reporter_ticket(reporter_ticket_id, token, result)
                if token and conversation_id is not None:
                    self._delete(
                        f"/api/call/conversations/{conversation_id}",
                        token,
                        "会话",
                        result,
                    )

        self._attach(result)
        return result

    def _login(
        self,
        username: str,
        password: str,
        result: CleanupResult,
        label: str,
    ) -> str:
        try:
            response = self.client.post(
                "/api/auth/login",
                json={"username": username, "password": password},
            )
        except Exception as exc:  # noqa: BLE001 - cleanup is best effort
            result.warnings.append(CleanupWarning(label, f"登录异常: {exc}"))
            return ""
        if response.status_code != 200:
            result.warnings.append(
                CleanupWarning(label, f"登录失败: HTTP {response.status_code}")
            )
            return ""
        try:
            body = response.json()
        except ValueError:
            body = {}
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            result.warnings.append(CleanupWarning(label, "登录响应缺少 access_token"))
            return ""
        return str(token)

    def _close_reporter_ticket(self, ticket_id: int, token: str, result: CleanupResult) -> None:
        path = f"/api/tasks/{ticket_id}"
        headers = {"Authorization": f"Bearer {token}"}
        try:
            close = self.client.delete(path, headers=headers)
            if close.status_code not in (200, 204, 404):
                result.warnings.append(CleanupWarning("工单", f"关闭失败: HTTP {close.status_code}"))
                return
            readback = self.client.get(path, headers=headers)
        except httpx.HTTPError as exc:
            result.warnings.append(CleanupWarning("工单", f"关闭或回查失败: {type(exc).__name__}"))
            return

        if readback.status_code == 404:
            result.deleted.append("工单(已移除)")
        elif readback.status_code == 200:
            try:
                ticket = readback.json()
            except ValueError:
                ticket = None
            if not isinstance(ticket, dict) or ticket.get("id") != ticket_id or ticket.get("status") != "closed":
                result.warnings.append(CleanupWarning("工单", "未回查到该工单的关闭状态"))
                return
            result.deleted.append("工单(关闭)")
        else:
            result.warnings.append(CleanupWarning("工单", f"回查失败: HTTP {readback.status_code}"))
            return
        result.ticket_cleaned = True

    def _database_cleanup(
        self,
        ticket_id: int,
        result: CleanupResult,
    ) -> None:
        if self.db_cleanup is None:
            return
        config = self.db_cleanup.config
        try:
            cleanup_result = self.db_cleanup.cleanup(
                DatabaseCleanupFilter(
                    ticket_id=ticket_id,
                    title_prefix=config.title_prefix,
                    project_id=config.project_id,
                    created_by=config.created_by,
                    max_age_hours=config.max_age_hours,
                ),
                execute=True,
            )
        except Exception as exc:  # noqa: BLE001 - cleanup is best effort
            result.warnings.append(
                CleanupWarning("工单", f"数据库补偿清理异常: {exc}")
            )
            return

        result.database_deleted_rows = cleanup_result.deleted_rows
        if cleanup_result.deleted_rows.get("tasks", 0) > 0:
            result.ticket_cleaned = True
            result.deleted.append("工单(数据库补偿)")
            result.warnings = [
                warning
                for warning in result.warnings
                if warning.resource != "工单"
            ]
        else:
            result.warnings.append(
                CleanupWarning("工单", "数据库补偿未匹配到可清理工单")
            )

    def _delete(
        self,
        path: str,
        token: str,
        resource: str,
        result: CleanupResult,
    ) -> bool:
        try:
            response = self.client.delete(
                path,
                headers={"Authorization": f"Bearer {token}"},
            )
        except Exception as exc:  # noqa: BLE001 - cleanup is best effort
            result.warnings.append(CleanupWarning(resource, f"删除异常: {exc}"))
            return False
        if response.status_code in (200, 204, 404):
            result.deleted.append(resource)
            return True
        result.warnings.append(
            CleanupWarning(resource, f"删除失败: HTTP {response.status_code}")
        )
        return False

    @staticmethod
    def _attach(result: CleanupResult) -> None:
        payload: dict[str, Any] = {
            "deleted": result.deleted,
            "ticket_cleaned": result.ticket_cleaned,
            "database_deleted_rows": result.database_deleted_rows,
            "warnings": [
                {"resource": item.resource, "message": item.message}
                for item in result.warnings
            ],
        }
        allure.attach(
            json.dumps(payload, ensure_ascii=False, indent=2),
            name="清理结果",
            attachment_type=allure.attachment_type.JSON,
        )

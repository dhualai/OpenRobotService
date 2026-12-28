"""项目对接人以手动选择优先，其他企微字段继续同步。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException, Request

from app.integrations.sources.wecom import adapter
from app.modules.admin.api import projects
from app.modules.admin.api.kb_scope import KB_DEPT_ID
from app.modules.admin.schemas_das.request_models import ProjectUpdate
from app.modules.admin.services import project_service as service_module
from app.services.identity_service import IdentityService


@pytest.mark.parametrize('manual', [True, False])
def test_wecom_sync_preserves_manual_contact_only(monkeypatch, manual):
    project = SimpleNamespace(
        version=1, name='原项目', contact_person='原对接人', contact_person_id='old-id',
        ext_info={'overview': {'ai_summary': '摘要'}},
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.with_for_update.return_value.first.return_value = project
    monkeypatch.setattr(service_module, 'SessionLocal', lambda: db)
    service = service_module.ProjectService()
    monkeypatch.setattr(service, '_convert_to_dict', vars)
    monkeypatch.setattr(service, 'get_project', lambda _: vars(project))
    monkeypatch.setattr(adapter, 'project_service', service)
    grant = MagicMock(return_value=True)
    monkeypatch.setattr(adapter, '_ensure_contact_person_role', grant)
    monkeypatch.setattr(adapter, '_resolve_contact_person_id', lambda _: 'wecom-id')
    source = adapter.WecomProjectAdapter()
    monkeypatch.setattr(source, 'fetch_projects', AsyncMock(return_value=[{
        'values': {'项目编号': 'p1', '项目名称': '同步后的名称', '是否承接': '是', '调度对接人': '企微对接人'},
    }]))

    if manual:
        service.update_project('p1', {'contact_person': '手动选择', 'contact_person_id': 'manual-id'}, manual_contact=True)
        service.update_project('p1', {'ext_info': {'overview': {'ai_summary': '新摘要'}}})

    result = asyncio.run(source.sync_projects())

    assert result['updated'] == 1
    assert project.name == '同步后的名称'
    if manual:
        assert (project.contact_person, project.contact_person_id) == ('手动选择', 'manual-id')
        assert project.ext_info['overview']['ai_summary'] == '新摘要'
        grant.assert_not_called()
    else:
        assert (project.contact_person, project.contact_person_id) == ('企微对接人', 'wecom-id')
        grant.assert_called_once_with('p1', 'wecom-id')


@pytest.mark.parametrize('department,status', [('other', 'active'), (KB_DEPT_ID, 'inactive')])
def test_manual_contact_rejects_ineligible_member(monkeypatch, department, status):
    monkeypatch.setattr(projects, 'get_current_active_user_from_token', AsyncMock(return_value={'id': 'actor'}))
    monkeypatch.setattr(projects.project_service, 'get_project', lambda _: {
        'project_code': 'p1', 'name': '项目', 'contact_person_id': None,
    })
    monkeypatch.setattr(projects.db_manager, 'get_user_by_id', lambda _: {
        'id': 'u1', 'name': '李四', 'department_id': department, 'status': status,
    })
    write = MagicMock()
    monkeypatch.setattr(projects.project_service, 'update_project', write)

    with pytest.raises(HTTPException) as error:
        asyncio.run(projects.update_project(
            Request({'type': 'http', 'headers': []}), 'p1', ProjectUpdate(manual_contact_person_id='u1'), None,
        ))

    assert error.value.status_code == 422
    write.assert_not_called()


@pytest.mark.parametrize('previous_id', [None, 'old-id'])
def test_manual_contact_saves_canonical_member_and_updates_roles(monkeypatch, previous_id):
    actor = {'id': 'actor'}
    request = Request({'type': 'http', 'headers': [(b'authorization', b'Bearer token')]})
    monkeypatch.setattr(projects, 'get_current_active_user_from_token', AsyncMock(return_value=actor))
    monkeypatch.setattr(projects.project_service, 'get_project', lambda _: {
        'project_code': 'p1', 'name': '项目', 'contact_person_id': previous_id,
    })
    users = {
        'u1': {'id': 'u1', 'name': '李四', 'department_id': KB_DEPT_ID, 'status': 'active'},
        'old-id': {'id': 'old-id'},
    }
    monkeypatch.setattr(projects.db_manager, 'get_user_by_id', users.get)
    # 按角色名分别返回 id：项目对接人 → contact-role，调度研发 → dispatch-role
    monkeypatch.setattr(IdentityService, 'get_role_id_by_name', lambda name: {
        '项目对接人': 'contact-role', '调度研发': 'dispatch-role',
    }.get(name))
    assign, remove = AsyncMock(), AsyncMock()
    monkeypatch.setattr(projects.PermissionService, 'assign_role', assign)
    monkeypatch.setattr(projects.PermissionService, 'remove_role', remove)
    saved = {'contact_person': '李四', 'contact_person_id': 'u1'}
    write = MagicMock(return_value=saved)
    notify = MagicMock()
    monkeypatch.setattr(projects.project_service, 'update_project', write)
    monkeypatch.setattr(projects, '_notify_manual_contact', notify)

    result = asyncio.run(projects.update_project(
        request, 'p1', ProjectUpdate(manual_contact_person_id='u1', contact_person='其他名字'), None,
    ))

    assert result == saved
    write.assert_called_once_with('p1', saved, manual_contact=True)
    roles = {'project_id': 'p1', 'role_ids': ['contact-role', 'dispatch-role']}
    assign.assert_awaited_once_with(request, 'token', 'u1', roles, by_user_id=True)
    if previous_id:
        remove.assert_awaited_once_with(request, 'token', previous_id, roles, by_user_id=True)
    else:
        remove.assert_not_awaited()
    notify.assert_called_once_with(saved, actor)

import asyncio
import importlib
import importlib.util
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import Boolean, Column, Integer, MetaData, String, Table, create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.dialects import mysql

from app.core.config import settings
from app.core.db import get_db
from app.models.base import Base
from app.models.identity import UserDB
from app.models.organization import Company, Department
from app.modules.admin.api.auth import get_current_active_user_from_token
from app.modules.admin.api.kb_scope import KB_DEPT_ID, is_kb_viewer
from app.schemas.user import UserCreate, UserUpdate
from app.services.identity_service import IdentityService
from app.services.permission_service import PermissionService, invalidate_user_roles_cache


@pytest.fixture
def sessions(monkeypatch):
    monkeypatch.setattr(settings, 'USP_ORG_REFERENCE_USER_ID', 'anchor')
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    metadata = MetaData()
    for name in ('companies', 'departments', 'users', 'roles', 'permissions', 'role_permissions', 'project', 'user_project_roles'):
        Base.metadata.tables[name].to_metadata(metadata)
    for name in ('job_level', 'timezone_locked'):
        metadata.tables['users'].c[name].type = Integer()
    metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(IdentityService, '_get_db', staticmethod(factory))
    monkeypatch.setattr(IdentityService, 'get_user_by_usp_username', staticmethod(lambda username: None))
    monkeypatch.setattr(PermissionService, '_get_db', staticmethod(factory))
    monkeypatch.setattr('app.services.identity_service._notify_ai_personnel_reload', MagicMock())
    invalidate_user_roles_cache()
    with factory() as session:
        session.add_all([
            Company(id='company-a', name='研发公司', status='approved'),
            Department(id=KB_DEPT_ID, name='智能规划研究院', company_id='company-a', status='approved'),
            Department(id='other-dept', name='其他部门', company_id='company-a', status='approved'),
            UserDB(id='anchor', username='wechat_test', name='董华来', password_hash='test', status='active', company_id='company-a', department_id=KB_DEPT_ID),
        ])
        session.commit()
    yield factory
    invalidate_user_roles_cache()
    engine.dispose()


@pytest.mark.parametrize(('reference_user_id', 'expected_access'), [
    ('anchor', True),
    ('', False),
    ('missing', False),
])
def test_default_usp_access_uses_configured_id_not_login_or_display_name(sessions, monkeypatch, reference_user_id, expected_access):
    monkeypatch.setattr(settings, 'USP_ORG_REFERENCE_USER_ID', reference_user_id)
    with sessions() as session:
        session.add_all([
            UserDB(id='member', username='member', password_hash='test', status='active', company_id='company-a', department_id=KB_DEPT_ID),
            UserDB(id='namesake', username='董华来', name='董华来', password_hash='test', status='active', company_id='company-a', department_id='other-dept'),
        ])
        session.commit()

    for username in ('wechat_test', 'renamed'):
        with sessions() as session:
            session.get(UserDB, 'anchor').username = username
            session.commit()
        assert IdentityService.get_user('member')['usp_product_access'] is expected_access
        assert IdentityService.get_user('董华来')['usp_product_access'] is False


@pytest.mark.parametrize('status', ['active', 'inactive', 'disabled', None])
@pytest.mark.parametrize('department_id', [KB_DEPT_ID, 'other-dept', None])
@pytest.mark.parametrize('override', [None, True, False])
@pytest.mark.parametrize('username', ['viewer', 'admin'])
def test_visibility_policy_requires_an_active_account(status, department_id, override, username):
    from app.core.usp_access import UspOrganization, has_usp_product_access

    actor = {'status': status, 'company_id': 'company-a', 'department_id': department_id, 'usp_product_visible': override,
             'username': username}
    expected = status == 'active' and (
        username == 'admin' or override is True or (override is None and department_id == KB_DEPT_ID)
    )
    org = UspOrganization('company-a', KB_DEPT_ID, '智能规划研究院')
    assert has_usp_product_access(actor, org) is expected
    assert has_usp_product_access(SimpleNamespace(**actor), org) is expected


def test_user_schemas_distinguish_omitted_and_explicit_null_override():
    assert UserCreate(username='new', password='secret').usp_product_visible is None
    assert UserUpdate().model_dump(exclude_unset=True) == {}
    for override in (None, True, False):
        assert UserUpdate(usp_product_visible=override).model_dump(exclude_unset=True) == {'usp_product_visible': override}
    column = UserDB.__table__.c.usp_product_visible
    assert isinstance(column.type, Boolean)
    assert column.nullable is True
    assert column.default is None


def test_identity_and_auth_services_expose_override_and_effective_access(sessions, monkeypatch):
    with sessions() as session:
        session.add(UserDB(id='u1', username='viewer', password_hash='test', status='active', company_id='company-a', department_id=KB_DEPT_ID))
        session.commit()
    from app.core.auth_service import AuthService as CoreAuthService
    from app.modules.admin.services.auth_service import AuthService as AdminAuthService

    for service in (CoreAuthService, AdminAuthService):
        module = importlib.import_module(service.__module__)
        monkeypatch.setattr(module, 'decode_token', lambda token: {'sub': 'viewer', 'usp_product_access': True})
        monkeypatch.setattr(module, 'get_user_with_roles', PermissionService.get_user_with_roles)

    for override, status, expected in ((None, 'active', True), (False, 'active', False), (True, 'active', True), (True, 'inactive', False)):
        assert IdentityService.update_user('u1', usp_product_visible=override, status=status)
        for response in (IdentityService.get_user('viewer'), PermissionService.get_user_with_roles('viewer'),
                         CoreAuthService.get_user_info('stale-token'), AdminAuthService.get_user_info('stale-token')):
            assert response['usp_product_visible'] is override
            assert response['usp_product_access'] is expected
        for service in (CoreAuthService, AdminAuthService):
            assert service.get_user_info('stale-token')['can_submit_usp_baseline'] is (status == 'active')


def test_scoped_dependency_rechecks_persisted_status_override_and_department(sessions):
    from app.modules.admin.api.usp_scope import require_usp_access

    with sessions() as session:
        session.add(UserDB(id='u1', username='viewer', password_hash='test', status='active', company_id='company-a', department_id=KB_DEPT_ID))
        session.commit()
    stale_actor = {'id': 'u1', 'username': 'viewer', 'status': 'active', 'department_id': KB_DEPT_ID,
                   'permissions': ['admin'], 'usp_product_visible': True, 'usp_product_access': True}
    application = FastAPI()

    @application.get('/protected')
    def protected(actor=Depends(require_usp_access)):
        return actor

    def database():
        with sessions() as session:
            yield session

    application.dependency_overrides[get_db] = database
    application.dependency_overrides[get_current_active_user_from_token] = lambda: stale_actor
    with TestClient(application) as client:
        assert client.get('/protected').status_code == 200
        for status, department, override, expected in (
            ('active', KB_DEPT_ID, False, 403), ('active', 'other-dept', None, 403),
            ('active', 'other-dept', True, 200), ('inactive', KB_DEPT_ID, True, 403),
            ('active', KB_DEPT_ID, None, 200),
        ):
            with sessions() as session:
                session.query(UserDB).filter_by(id='u1').update({
                    'status': status, 'department_id': department, 'usp_product_visible': override,
                })
                session.commit()
            response = client.get('/protected')
            assert response.status_code == expected
            if expected == 200:
                assert response.json()['id'] == 'u1'
                assert response.json()['usp_product_visible'] is override
                assert response.json()['usp_product_access'] is True
        with sessions() as session:
            session.query(UserDB).filter_by(id='u1').delete()
            session.commit()
        assert client.get('/protected').status_code == 403
        application.dependency_overrides.pop(get_current_active_user_from_token)
        assert client.get('/protected').status_code == 401


def test_current_auth_and_user_detail_refresh_policy_even_with_cached_roles(sessions, monkeypatch):
    from app.core.auth_service import AuthService as CoreAuthService
    from app.modules.admin.services.auth_service import AuthService as AdminAuthService
    from app.modules.admin.api import users

    with sessions() as session:
        session.add(UserDB(id='fresh', username='fresh-viewer', password_hash='test', status='active', company_id='company-a', department_id=KB_DEPT_ID))
        session.commit()
    cached = PermissionService.get_user_with_roles('fresh-viewer')
    assert cached['usp_product_access'] is True
    monkeypatch.setattr(users, 'get_user_with_roles', PermissionService.get_user_with_roles)
    for service in (CoreAuthService, AdminAuthService):
        module = importlib.import_module(service.__module__)
        monkeypatch.setattr(module, 'decode_token', lambda token: {'sub': 'fresh-viewer'})
        monkeypatch.setattr(module, 'get_user_with_roles', PermissionService.get_user_with_roles)
    for status, department, override in (
        ('active', KB_DEPT_ID, False), ('active', 'other-dept', None), ('inactive', KB_DEPT_ID, True),
    ):
        cached = PermissionService.get_user_with_roles('fresh-viewer')
        with sessions() as session:
            session.query(UserDB).filter_by(id='fresh').update({
                'status': status, 'department_id': department, 'usp_product_visible': override,
            })
            session.commit()
        assert PermissionService.get_user_with_roles('fresh-viewer') is cached
        for service in (CoreAuthService, AdminAuthService):
            response = service.get_user_info('token')
            assert response['usp_product_access'] is False
            assert response['usp_product_visible'] is override
            assert response['status'] == status
        response = asyncio.run(users.get_user_detail('fresh-viewer', {'username': 'fresh-viewer'}))
        assert response.usp_product_access is False
        assert response.usp_product_visible is override
        assert response.status == status


@pytest.mark.parametrize('override', [None, True, False])
def test_create_and_list_include_override_and_effective_policy(sessions, monkeypatch, override):
    from app.modules.admin.api import users

    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'add_user', IdentityService.add_user)
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    monkeypatch.setattr(users, 'UserDB', UserDB)
    monkeypatch.setattr(users.db_manager, 'get_all_users_roles_all_projects', lambda ids: {})
    monkeypatch.setattr(users.db_manager, 'get_all_users_project_role_relations', lambda ids: {})
    monkeypatch.setattr(users, 'get_user_with_roles', PermissionService.get_user_with_roles)
    monkeypatch.setattr(users, 'get_password_hash', lambda password: 'hashed-for-test')
    created = asyncio.run(users.create_user(UserCreate(
        username='new-viewer', password='test-secret', status='active',
        company_id='company-a', department_id=KB_DEPT_ID, usp_product_visible=override,
    ), {'username': 'manager', 'permissions': ['backend:user:base:write']}))
    assert created.usp_product_visible is override
    assert created.usp_product_access is (override is not False)
    assert created.department_id == KB_DEPT_ID
    listed = asyncio.run(users.get_users(0, 100, {'permissions': ['backend:user:base:read']}))
    listed_user = next(user for user in listed if user.username == 'new-viewer')
    assert listed_user.usp_product_visible is override
    assert listed_user.usp_product_access is (override is not False)


def test_usp_override_does_not_grant_global_kb_access(monkeypatch):
    monkeypatch.setenv('KB_PERMISSION_MODE', 'dept')
    actor = {'username': 'external-viewer', 'status': 'active', 'department_id': 'other-dept',
             'usp_product_visible': True, 'usp_product_access': True}
    assert is_kb_viewer(actor) is False


@pytest.mark.parametrize('override', [None, True, False])
def test_only_user_administrators_can_change_override(sessions, monkeypatch, override):
    from app.modules.admin.api import users

    with sessions() as session:
        session.add(UserDB(id='u1', username='viewer', password_hash='test', status='active', department_id='other-dept'))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    payload = UserUpdate(usp_product_visible=override)
    with pytest.raises(HTTPException) as denied:
        asyncio.run(users.update_user('viewer', payload, {'username': 'viewer', 'permissions': []}))
    assert denied.value.status_code == 403
    response = asyncio.run(users.update_user('viewer', payload, {
        'username': 'manager', 'permissions': ['backend:user:base:write'],
    }))
    assert response.usp_product_visible is override
    assert response.usp_product_access is (override is True)
    assert IdentityService.get_user('viewer')['usp_product_visible'] is override
    response = asyncio.run(users.update_user('viewer', UserUpdate(name='Profile edit'), {
        'username': 'viewer', 'permissions': [],
    }))
    assert response.usp_product_visible is override


@pytest.mark.parametrize(('status', 'department', 'changes', 'expected_status', 'expected_department'), [
    ('active', None, {'department_id': 'other-dept'}, 'active', 'other-dept'),
    ('inactive', KB_DEPT_ID, {'status': 'active'}, 'active', KB_DEPT_ID),
    ('active', KB_DEPT_ID, {'department_id': ''}, 'active', None),
    ('active', KB_DEPT_ID, {'status': 'inactive'}, 'inactive', KB_DEPT_ID),
    ('inactive', None, {'status': 'active', 'department_id': 'other-dept'}, 'active', 'other-dept'),
])
def test_self_profile_can_change_department_or_status(sessions, monkeypatch, status, department, changes, expected_status, expected_department):
    from app.modules.admin.api import users

    monkeypatch.setattr(users, 'UserDB', UserDB)
    with sessions() as session:
        session.add(UserDB(id='self', username='self-viewer', password_hash='test', status=status,
                           company_id='company-a', department_id=department))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    response = asyncio.run(users.update_user('self-viewer', UserUpdate(**changes), {'username': 'self-viewer', 'permissions': []}))
    assert response.department_id == expected_department
    assert response.company_id == 'company-a'
    assert response.status == expected_status
    persisted = IdentityService.get_user('self-viewer')
    assert persisted['department_id'] == expected_department
    assert persisted['status'] == expected_status


def test_self_profile_can_change_company_and_department_without_cascading(sessions, monkeypatch):
    from app.modules.admin.api import users

    monkeypatch.setattr(users, 'UserDB', UserDB)
    with sessions() as session:
        session.add_all([
            Company(id='company-b', name='Test Company', status='approved'),
            Department(id='dept-b', name='Test Department', company_id='company-b', status='approved'),
            UserDB(id='self', username='self-viewer', password_hash='test', status='active',
                   company_id='company-a', department_id='other-dept', job_level=2),
        ])
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    collect = MagicMock()
    monkeypatch.setattr(users, '_collect_subordinate_ids', collect)
    response = asyncio.run(users.update_user('self-viewer', UserUpdate(company_id='company-b', department_id='dept-b'),
                                            {'username': 'self-viewer', 'permissions': []}))
    assert (response.company_id, response.department_id) == ('company-b', 'dept-b')
    collect.assert_not_called()


def test_reference_user_cannot_self_change_organization_after_login_rename(sessions, monkeypatch):
    from app.modules.admin.api import users

    monkeypatch.setattr(users, 'UserDB', UserDB)
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    with sessions() as session:
        session.get(UserDB, 'anchor').username = 'renamed'
        session.commit()

    with pytest.raises(HTTPException) as denied:
        asyncio.run(users.update_user('renamed', UserUpdate(department_id='other-dept'),
                                      {'username': 'renamed', 'permissions': []}))
    assert denied.value.status_code == 403
    assert 'USP 授权范围' in denied.value.detail
    assert IdentityService.get_user('renamed')['department_id'] == KB_DEPT_ID


@pytest.mark.parametrize('department_id', [KB_DEPT_ID, 'another-institute'])
def test_self_profile_institute_requires_request_and_preserves_profile(sessions, monkeypatch, department_id):
    from app.modules.admin.api import users

    monkeypatch.setattr(users, 'UserDB', UserDB)
    with sessions() as session:
        if department_id != KB_DEPT_ID:
            session.get(Department, KB_DEPT_ID).name = '原研究院部门'
            session.add(Department(id=department_id, name='智能规划研究院', company_id='company-a', status='approved'))
        session.add(UserDB(id='self', username='self-viewer', password_hash='test', status='active',
                           company_id='company-a', department_id='other-dept'))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    actor = {'id': 'self', 'username': 'self-viewer', 'permissions': []}
    with pytest.raises(HTTPException) as denied:
        asyncio.run(users.update_user('self-viewer', UserUpdate(name='Not saved', department_id=department_id), actor))
    assert denied.value.status_code == 403
    assert '申请' in denied.value.detail
    assert IdentityService.get_user('self-viewer')['name'] is None

    monkeypatch.setattr(PermissionService, 'get_first_user_by_permission', staticmethod(lambda code: 'reviewer'))
    create_ticket = AsyncMock(return_value=SimpleNamespace(id=42))
    monkeypatch.setattr(users.TicketService, 'create_ticket', create_ticket)
    response = asyncio.run(users.request_department_join(users.DepartmentJoinRequest(department_id=department_id), actor, None))
    assert response == {'ticket_id': 42}
    _, ticket, creator_id, _ = create_ticket.await_args.args
    assert creator_id == 'self'
    assert ticket.assigned_to == 'reviewer'
    assert ticket.metadata_info['department_id'] == department_id
    assert IdentityService.get_user('self-viewer')['department_id'] == 'other-dept'


@pytest.mark.parametrize('changes', [
    {'department_id': KB_DEPT_ID},
    {'status': 'inactive'},
    {'name': 'Other user'},
])
def test_self_profile_cannot_update_another_user(sessions, monkeypatch, changes):
    from app.modules.admin.api import users

    with sessions() as session:
        session.add(UserDB(id='target', username='target-viewer', password_hash='test', status='active', department_id='other-dept'))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    with pytest.raises(HTTPException) as denied:
        asyncio.run(users.update_user('target-viewer', UserUpdate(**changes), {'username': 'self-viewer', 'permissions': []}))
    assert denied.value.status_code == 403
    persisted = IdentityService.get_user('target-viewer')
    assert persisted['department_id'] == 'other-dept'
    assert persisted['status'] == 'active'
    assert persisted['name'] is None


@pytest.mark.parametrize('changes', [
    {'permissions': ['admin']},
    {'usp_product_visible': True},
    {'usp_product_visible': False},
    {'usp_product_visible': None},
])
def test_self_profile_cannot_change_user_management_fields(sessions, monkeypatch, changes):
    from app.modules.admin.api import users

    with sessions() as session:
        session.add(UserDB(id='self', username='self-viewer', password_hash='test', status='active', department_id='other-dept'))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    with pytest.raises(HTTPException) as denied:
        asyncio.run(users.update_user('self-viewer', UserUpdate(**changes), {'username': 'self-viewer', 'permissions': []}))
    assert denied.value.status_code == 403
    persisted = IdentityService.get_user('self-viewer')
    assert persisted['permissions'] == ['user']
    assert persisted['usp_product_visible'] is None


@pytest.mark.parametrize('department', ['other-dept', None])
def test_self_profile_can_update_normal_fields_with_unchanged_policy_fields(sessions, monkeypatch, department):
    from app.modules.admin.api import users

    monkeypatch.setattr(users, 'UserDB', UserDB)
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    with sessions() as session:
        session.add(UserDB(id='self', username='self-viewer', password_hash='test', status='active', department_id=department))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    response = asyncio.run(users.update_user('self-viewer', UserUpdate(
        name='Updated name', avatar_resource_id=17, status='active', department_id=department or '',
    ), {'username': 'self-viewer', 'permissions': []}))
    assert response.name == 'Updated name'
    assert response.avatar_resource_id == 17
    assert response.department_id == department
    assert response.usp_product_visible is None


@pytest.mark.parametrize('permissions', [['backend:user:base:write', 'backend:user:org:write'], ['admin']])
def test_user_manager_can_change_another_users_department_status_and_override(sessions, monkeypatch, permissions):
    from app.modules.admin.api import users

    with sessions() as session:
        session.add(UserDB(id='target', username='target-viewer', password_hash='test', status='inactive', department_id='other-dept'))
        session.commit()
    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'update_user', IdentityService.update_user)
    monkeypatch.setattr(users.db_manager, 'get_db', sessions)
    monkeypatch.setattr(users, 'UserDB', UserDB)
    monkeypatch.setattr(users, '_collect_subordinate_ids', lambda db, user_id: [])
    response = asyncio.run(users.update_user('target-viewer', UserUpdate(
        status='active', company_id='company-a', department_id=KB_DEPT_ID, usp_product_visible=None,
    ), {'username': 'manager', 'permissions': permissions}))
    assert response.status == 'active'
    assert response.department_id == KB_DEPT_ID
    assert response.usp_product_access is True
    assert response.can_submit_usp_baseline is True


def test_create_user_route_requires_user_management_permission(sessions, monkeypatch):
    from app.modules.admin.api import users

    monkeypatch.setattr(users.db_manager, 'get_user', IdentityService.get_user)
    monkeypatch.setattr(users.db_manager, 'add_user', IdentityService.add_user)
    monkeypatch.setattr(users, 'get_user_with_roles', PermissionService.get_user_with_roles)
    monkeypatch.setattr(users, 'get_password_hash', lambda password: 'hashed-for-test')
    actor = {'username': 'self-viewer', 'permissions': []}
    application = FastAPI()
    application.include_router(users.router)
    application.dependency_overrides[get_current_active_user_from_token] = lambda: actor
    payload = {'username': 'created-viewer', 'password': 'test-secret', 'status': 'active',
               'department_id': KB_DEPT_ID, 'usp_product_visible': True}
    with TestClient(application) as client:
        assert client.post('/users/', json=payload).status_code == 403
        assert IdentityService.get_user('created-viewer') is None
        actor['permissions'] = ['backend:user:base:write']
        response = client.post('/users/', json=payload)
        assert response.status_code == 200
        assert response.json()['usp_product_access'] is True


def test_nullable_override_migration_is_additive_idempotent_and_non_destructive():
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / 'a9e3c6f108d2_usp_product_visibility.py'
    assert path.exists()
    spec = importlib.util.spec_from_file_location('usp_visibility_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.down_revision == 'f4c27d91a8b0'
    engine = create_engine('sqlite://')
    metadata = MetaData()
    users = Table('users', metadata, Column('id', String(64), primary_key=True), Column('status', String(32)))
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(users.insert(), {'id': 'existing', 'status': 'active'})
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            columns = {column['name']: column for column in inspect(connection).get_columns('users')}
            assert columns['usp_product_visible']['nullable'] is True
            assert columns['usp_product_visible']['default'] is None
            extended = Table('users', MetaData(), autoload_with=connection)
            assert connection.execute(select(extended.c.usp_product_visible)).scalar_one() is None
            connection.execute(extended.update().values(usp_product_visible=False))
            migration.downgrade()
            assert connection.execute(select(extended.c.usp_product_visible)).scalar_one() is False
            assert connection.execute(select(extended.c.status)).scalar_one() == 'active'
            assert inspect(connection).get_table_names() == ['users']
    engine.dispose()


def test_schema_sync_recognizes_override_as_an_automatic_additive_column():
    sync = runpy.run_path(str(Path(__file__).parents[1] / 'scripts' / 'schema_sync.py'))
    metadata = MetaData()
    for name in ('companies', 'departments', 'users'):
        Base.metadata.tables[name].to_metadata(metadata)
    expected = sync['build_expected'](metadata, mysql.dialect())
    actual = {name: {'columns': dict(table['columns']), 'indexes': dict(table['indexes'])}
              for name, table in expected.items()}
    del actual['users']['columns']['usp_product_visible']
    differences = sync['diff_structure'](expected, actual)
    assert [(item['table'], item['column'], item['classification']) for item in differences['missing_columns']] == [
        ('users', 'usp_product_visible', 'AUTOMATIC'),
    ]
    assert expected['users']['columns']['usp_product_visible']['ddl'] == 'BOOL'

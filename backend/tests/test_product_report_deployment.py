import importlib.util
import json
import secrets
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def load_helper():
    specification = importlib.util.spec_from_file_location('report_source_helper', SCRIPTS / 'configure_product_test_report_source.py')
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


def test_offline_configuration_stores_only_token_hash():
    import hashlib

    helper = load_helper()
    token = 'orsr_' + secrets.token_urlsafe(32)
    source = helper.build_source('runner-1', '本地回归', token, ['usp'], False)
    assert source['token_sha256'] == hashlib.sha256(token.encode()).hexdigest()
    assert source['scopes'] == ['versions:read', 'test-reports:write']
    assert source['products'] == ['usp']
    assert token not in json.dumps(source)
    assert helper.build_source('runner-1', '回归', token, ['usp', 'ors'], True)['scopes'][-1] == 'test-reports:read'


@pytest.mark.parametrize('field,value', [('source_id', 'invalid id'), ('name', '  '), ('token', 'weak'), ('products', ['unknown'])])
def test_offline_configuration_rejects_invalid_values_without_echoing_secrets(field, value):
    helper = load_helper()
    arguments = {'source_id': 'runner', 'name': '回归', 'token': 'orsr_' + secrets.token_urlsafe(32), 'products': ['usp'], 'allow_read': False}
    arguments[field] = value
    with pytest.raises(ValueError) as error:
        helper.build_source(**arguments)
    assert arguments['token'] not in str(error.value)


def test_explicit_mysql_ddl_matches_report_model():
    from sqlalchemy.dialects import mysql
    from sqlalchemy.schema import CreateTable
    from app.models.product_test_report import ProductTestReport

    sql = (SCRIPTS / 'create_product_test_reports.sql').read_text(encoding='utf-8')
    compiled = str(CreateTable(ProductTestReport.__table__).compile(dialect=mysql.dialect()))
    for column in ProductTestReport.__table__.columns:
        assert f'{column.name} {column.type.compile(dialect=mysql.dialect())} NOT NULL' in sql
    assert 'CONSTRAINT uq_product_test_report_run UNIQUE (source_id, product, run_id)' in sql
    assert 'INDEX ix_product_test_report_version (product, version_id, started_at)' in sql
    assert 'CREATE TABLE IF NOT EXISTS product_test_reports' in sql
    assert 'utf8mb4_bin' in sql and 'utf8mb4_bin' in compiled
    assert 'DROP ' not in sql.upper() and 'DELETE ' not in sql.upper()


@pytest.mark.parametrize('operation', ['get_object', 'fget_object', 'stat_object', 'presigned_get_object'])
def test_ai_storage_boundary_cannot_read_or_sign_private_reports(operation):
    from unittest.mock import MagicMock
    from ai.core.minio_client import _ReadFallbackMinio

    storage = MagicMock()
    client = _ReadFallbackMinio(storage)
    arguments = ['private-bucket', 'product-test-reports/private/report']
    if operation == 'fget_object':
        arguments.append('must-not-be-created')
    with pytest.raises(ValueError):
        getattr(client, operation)(*arguments)
    assert storage.mock_calls == []

import getpass
import json
import re
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests


@pytest.fixture(params=['product-test-report-api.md', 'product-test-report-ai-guide.md'])
def report_document(request):
    return (Path(__file__).resolve().parents[2] / 'docs' / request.param).read_text(encoding='utf-8')


@pytest.fixture
def report_client(report_document, monkeypatch, tmp_path):
    document = report_document
    script = re.search(r'```python\n(.*?)```', document, re.S).group(1)
    manifest = json.loads(next(block for block in re.findall(r'```json\n(.*?)```', document, re.S) if '"schema_version"' in block))
    manifest_path = tmp_path / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest), encoding='utf-8')
    for name, value in {
        'ORS_REPORT_API_READY': '1', 'ORS_REPORT_API_BASE': 'https://example.test/t/api',
        'ORS_REPORT_USERNAME': 'alice', 'ORS_REPORT_PRODUCT': 'ors',
        'ORS_REPORT_VERSION_ID': '1.1.2', 'ORS_REPORT_MANIFEST': str(manifest_path),
    }.items():
        monkeypatch.setenv(name, value)
    password = secrets.token_urlsafe(32)
    credential = secrets.token_urlsafe(32)
    monkeypatch.setattr(getpass, 'getpass', lambda prompt: password)
    return SimpleNamespace(script=script, password=password, credential=credential, manifest=manifest, manifest_path=manifest_path)


def test_document_client_logs_in_as_person_then_uploads_real_artifact(report_client, monkeypatch, capsys):
    report_client.manifest['artifacts'] = [{'key': 'full', 'filename': 'report.md', 'kind': 'full_report'}]
    report_client.manifest_path.write_text(json.dumps(report_client.manifest), encoding='utf-8')
    (report_client.manifest_path.parent / 'report.md').write_bytes(b'# real report')
    calls = []

    def post(url, **arguments):
        assert arguments['allow_redirects'] is False
        calls.append(url)
        if url.endswith('/auth/login'):
            assert arguments['json'] == {'username': 'alice', 'password': report_client.password}
            return SimpleNamespace(status_code=200, json=lambda: {'access_token': report_client.credential, 'token_type': 'bearer'})
        assert url == 'https://example.test/t/api/admin/ors/versions/1.1.2/test-reports'
        assert arguments['headers'] == {'Authorization': f'Bearer {report_client.credential}'}
        assert json.loads(arguments['files'][0][1][1]) == report_client.manifest
        assert arguments['files'][1][1][1].read() == b'# real report'
        return SimpleNamespace(status_code=201, json=lambda: {
            'report_id': 'saved-report', 'run_id': report_client.manifest['run_id'], 'product': 'ors',
            'status': 'passed', 'summary': {'passed': len(report_client.manifest['cases'])}, 'replayed': False,
            'uploaded_by_id': 'user-1', 'uploaded_by_username': 'alice', 'uploaded_by_name': '张工',
        })

    monkeypatch.setattr(requests, 'post', post)
    exec(compile(report_client.script, '<report-upload-example>', 'exec'), {})
    output = capsys.readouterr().out
    assert len(calls) == 2
    assert json.loads(output)['uploaded_by_id'] == 'user-1'
    assert report_client.password not in output
    assert report_client.credential not in output


@pytest.mark.parametrize('status', [401, 429, 503])
def test_document_client_stops_on_failed_login_without_uploading(report_client, monkeypatch, status):
    calls = []

    def post(url, **arguments):
        calls.append(url)
        return SimpleNamespace(status_code=status)

    monkeypatch.setattr(requests, 'post', post)
    with pytest.raises(SystemExit) as failure:
        exec(compile(report_client.script, '<report-upload-example>', 'exec'), {})
    assert calls == ['https://example.test/t/api/auth/login']
    assert str(status) in str(failure.value)
    assert report_client.password not in str(failure.value)


def test_document_client_rejects_production_before_requesting_password(report_client, monkeypatch):
    monkeypatch.setenv('ORS_REPORT_API_BASE', 'https://example.test/p/api')

    def forbidden(*arguments, **keywords):
        pytest.fail('Production upload attempted authentication or a network request')

    monkeypatch.setattr(getpass, 'getpass', forbidden)
    monkeypatch.setattr(requests, 'post', forbidden)
    with pytest.raises(SystemExit, match='不允许生产上传'):
        exec(compile(report_client.script, '<report-upload-example>', 'exec'), {})


def test_document_client_does_not_fall_back_to_echoing_password(report_client, monkeypatch):
    import warnings

    def insecure_prompt(prompt):
        warnings.warn('Input is not hidden', getpass.GetPassWarning)
        pytest.fail('Insecure password prompt continued')

    def forbidden(*arguments, **keywords):
        pytest.fail('Client made a request without safely obtaining password')

    monkeypatch.setattr(getpass, 'getpass', insecure_prompt)
    monkeypatch.setattr(requests, 'post', forbidden)
    with pytest.raises(SystemExit, match='无法安全输入密码'):
        exec(compile(report_client.script, '<report-upload-example>', 'exec'), {})


def test_document_manifest_matches_report_schema(report_document):
    from app.modules.admin.schemas.product_test_reports import ReportManifest

    blocks = re.findall(r'```json\n(.*?)```', report_document, re.S)
    for block in blocks:
        value = json.loads(block)
        if 'schema_version' in value:
            parsed = ReportManifest.model_validate_json(block)
            assert len(parsed.cases) == parsed.expected_case_count

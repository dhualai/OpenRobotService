import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import deploy as deployment


def test_ai_artifact_keeps_plugin_center_runtime_after_staging(tmp_path, monkeypatch):
    checkout = Path(deployment.__file__).resolve().parents[1]
    source = tmp_path / 'source'
    for relative in ('ai/api/plugin_center.py', 'ai/core/logging.py'):
        target = source / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(checkout / relative, target)
    plugin_source = source / 'plugin_agent'
    shutil.copytree(checkout / 'plugin_agent', plugin_source,
                    ignore=shutil.ignore_patterns('.env', '.env.*', '__pycache__', 'runs'))
    (plugin_source / '.env').write_text('must not ship')
    (plugin_source / 'agent' / '.env').write_text('must not ship')
    (plugin_source / 'runs').mkdir()
    (plugin_source / 'runs' / 'local.json').write_text('{}')
    (source / 'ai' / 'tests').mkdir()
    (source / 'ai' / 'tests' / 'test_local.py').touch()
    artifacts = tmp_path / 'artifacts'
    deployment.build_artifacts(source, ['ai'], 'test', 'build:test', artifacts)
    staging = tmp_path / 'stage'
    staging.mkdir()
    monkeypatch.setattr(deployment, 'tempfile', SimpleNamespace(mkdtemp=lambda **kwargs: str(staging)))
    staged = deployment.stage_artifacts(artifacts, 'test')
    repacked, _ = deployment.component_artifact('ai', staged, out_path=str(tmp_path / 'repacked.tar.gz'))
    installed = tmp_path / 'installed'
    with tarfile.open(repacked) as archive:
        members = archive.getnames()
        assert 'plugin_agent/templates/PluginTemplate/tests/test_plugin.py' in members
        assert 'plugin_agent/.env' not in members
        assert 'plugin_agent/agent/.env' not in members
        assert not any(name.startswith('plugin_agent/runs/') for name in members)
        assert './tests/test_local.py' not in members
        archive.extractall(installed / 'ai', filter='data')

    (installed / 'ai' / '.env').write_text('PLUGIN_AGENT_LLM_MODEL=deployment-smoke-model\n')
    environment = {**os.environ, 'PLUGIN_CENTER_DEMO_DIR': str(tmp_path / 'demo')}
    environment.pop('PLUGIN_AGENT_LLM_MODEL', None)
    subprocess.run([sys.executable, '-E', '-P', '-B', '-c', '''
import sys
sys.path.insert(0, sys.argv[1])
from ai.api import plugin_center
from ai.plugin_agent.agent.config import load_llm_settings, skill_version
assert plugin_center._CATALOG_PATH.is_file()
assert plugin_center._example_summaries()
assert skill_version()
assert load_llm_settings().model == 'deployment-smoke-model'
''', str(installed)], cwd=installed, env=environment, check=True, timeout=30)


def test_ai_artifact_rejects_missing_plugin_center_runtime(tmp_path):
    api_dir = tmp_path / 'ai' / 'api'
    api_dir.mkdir(parents=True)
    (api_dir / 'plugin_center.py').touch()
    output = tmp_path / 'ai_code.tar.gz'
    with pytest.raises(RuntimeError, match='AI 插件中心运行文件缺失'):
        deployment.component_artifact('ai', tmp_path, out_path=output)
    assert not output.exists()

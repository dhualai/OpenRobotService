# -*- coding: utf-8 -*-
"""智库（doc-service）部署前迁移版本门禁 / 自动迁移的回归测试。

- deploy.py 侧编排全部 mock 远端执行，不连接服务器；
- kb_schema_sync.py 用临时伪造的 app 包跑子进程，验证 check/sync 退出码与标记输出。
"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import deploy as deployment

KB_HELPER = Path(__file__).resolve().parents[2] / "doc-service" / "scripts" / "kb_schema_sync.py"


@pytest.fixture
def cfg():
    return deployment.SshConfig("", "", 22, "", "", local=True)


def _make_kb_tree(root: Path, with_helper: bool = True, with_dist: bool = True):
    server = root / "doc-service" / "server"
    (server / "app").mkdir(parents=True)
    (server / "app" / "__init__.py").write_text("", encoding="utf-8")
    (server / "alembic" / "versions").mkdir(parents=True)
    (server / "alembic" / "versions" / "0001_init.py").write_text("", encoding="utf-8")
    (server / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    (server / "pyproject.toml").write_text("[project]\nname='topo-portal'\n", encoding="utf-8")
    if with_helper:
        scripts = root / "doc-service" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "kb_schema_sync.py").write_text("# kb schema helper\n", encoding="utf-8")
    if with_dist:
        dist = root / "doc-service" / "web" / "dist"
        dist.mkdir(parents=True)
        (dist / "index.html").write_text("ok", encoding="utf-8")
    return server


def test_kb_build_bundles_schema_helper(tmp_path):
    source = tmp_path / "source"
    _make_kb_tree(source)
    artifact_dir = tmp_path / "artifacts"
    deployment.build_artifacts(
        source, ["kb"], "test", "build:test", artifact_dir, skip_build=True,
    )
    helper = artifact_dir / "deploy" / "kb_schema_sync.py"
    assert helper.read_bytes() == (source / "doc-service" / "scripts" / "kb_schema_sync.py").read_bytes()


def test_kb_build_rejects_missing_helper_before_packaging(tmp_path, monkeypatch):
    source = tmp_path / "source"
    _make_kb_tree(source, with_helper=False)
    package = Mock()
    monkeypatch.setattr(deployment, "component_artifact", package)
    with pytest.raises(RuntimeError, match="缺少智库迁移校验脚本"):
        deployment.build_artifacts(
            source, ["kb"], "test", "build:test", tmp_path / "artifacts", skip_build=True,
        )
    package.assert_not_called()


def test_stage_artifacts_restores_kb_helper(tmp_path, monkeypatch):
    source = tmp_path / "source"
    _make_kb_tree(source)
    artifact_dir = tmp_path / "artifacts"
    deployment.build_artifacts(
        source, ["kb"], "test", "build:test", artifact_dir, skip_build=True,
    )
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(deployment, "tempfile", SimpleNamespace(mkdtemp=lambda **kwargs: str(stage)))
    monkeypatch.setattr(deployment, "__file__", str(tmp_path / "runner" / "deploy.py"))
    staged = deployment.stage_artifacts(artifact_dir, "test")
    helper = staged / "doc-service" / "scripts" / "kb_schema_sync.py"
    assert helper.read_bytes() == (artifact_dir / "deploy" / "kb_schema_sync.py").read_bytes()


def test_kb_schema_helper_resolution_prefers_staged_copy(tmp_path, monkeypatch):
    helper = tmp_path / "doc-service" / "scripts" / "kb_schema_sync.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("staged", encoding="utf-8")
    monkeypatch.setattr(deployment, "__file__", str(tmp_path / "runner" / "deploy.py"))
    assert deployment._kb_schema_sync_script(tmp_path) == helper


def test_kb_schema_helper_resolution_falls_back_to_script_dir(tmp_path, monkeypatch):
    script_dir = tmp_path / "deploy"
    script_dir.mkdir()
    helper = script_dir / "kb_schema_sync.py"
    helper.write_text("cached", encoding="utf-8")
    monkeypatch.setattr(deployment, "__file__", str(script_dir / "deploy.py"))
    assert deployment._kb_schema_sync_script(tmp_path) == helper


@pytest.mark.parametrize("mode,applied", [("check", "0"), ("sync", "1")])
def test_deploy_kb_schema_sync_check_and_sync(tmp_path, cfg, monkeypatch, mode, applied):
    stage = tmp_path / "stage"
    _make_kb_tree(stage)
    send_file = Mock()
    remote = Mock(return_value=(
        "KB_SCHEMA_DATABASE=helpdesk_test\n"
        "KB_SCHEMA_CURRENT=0018_draft_comments\n"
        "KB_SCHEMA_HEAD=0018_draft_comments\n"
        "KB_SCHEMA_STATE=ok\n"
        f"KB_SCHEMA_APPLIED={applied}\n"
        "KB_SCHEMA_EXIT=0\n"
    ))
    monkeypatch.setattr(deployment, "send_file", send_file)
    monkeypatch.setattr(deployment, "run_remote_script", remote)

    summary = deployment.deploy_kb_schema_sync(
        cfg, stage, deployment.get_env_config("test"), mode,
    )
    expected_server = str(stage / "doc-service" / "server")
    send_file.assert_called_once_with(
        cfg, str(stage / "doc-service" / "scripts" / "kb_schema_sync.py"),
        "tmp/ors_kb_schema_sync.py",
    )
    command = remote.call_args.args[1]
    assert f"--server-root {expected_server}" in command or f"--server-root '{expected_server}'" in command
    assert f"--mode {mode}" in command
    assert "KB_SERVER=/data/apps/TestOpenRobotService/kb-portal/server" in command
    assert 'PY="$KB_SERVER/.venv/bin/python"' in command
    assert "helpdesk_test" in summary
    assert "0018_draft_comments" in summary
    assert "状态=一致" in summary
    assert f"已迁移={applied}" in summary


def test_deploy_kb_schema_sync_blocks_when_behind(tmp_path, cfg, monkeypatch):
    stage = tmp_path / "stage"
    _make_kb_tree(stage)
    monkeypatch.setattr(deployment, "send_file", Mock())
    monkeypatch.setattr(deployment, "run_remote_script", Mock(return_value=(
        "KB_SCHEMA_DATABASE=helpdesk_test\n"
        "KB_SCHEMA_CURRENT=未初始化\n"
        "KB_SCHEMA_HEAD=0018_draft_comments\n"
        "KB_SCHEMA_STATE=behind\n"
        "KB_SCHEMA_APPLIED=0\n"
        "KB_SCHEMA_EXIT=2\n"
    )))
    with pytest.raises(RuntimeError, match="库结构落后于代码") as exc:
        deployment.deploy_kb_schema_sync(cfg, stage, deployment.get_env_config("prod"), "check")
    assert "helpdesk_test" in str(exc.value)
    assert "未初始化" in str(exc.value)


def test_deploy_kb_schema_sync_missing_venv_is_explicit_error(tmp_path, cfg, monkeypatch):
    stage = tmp_path / "stage"
    _make_kb_tree(stage)
    monkeypatch.setattr(deployment, "send_file", Mock())
    monkeypatch.setattr(deployment, "run_remote_script",
                        Mock(return_value="KB_SCHEMA_EXIT=3\n"))
    with pytest.raises(RuntimeError, match="找不到智库虚拟环境解释器"):
        deployment.deploy_kb_schema_sync(cfg, stage, deployment.get_env_config("test"), "check")


def test_deploy_kb_schema_sync_execution_failure_is_explicit(tmp_path, cfg, monkeypatch):
    stage = tmp_path / "stage"
    _make_kb_tree(stage)
    monkeypatch.setattr(deployment, "send_file", Mock())
    monkeypatch.setattr(deployment, "run_remote_script",
                        Mock(return_value="KB_SCHEMA_EXIT=1\n"))
    with pytest.raises(RuntimeError, match="执行失败"):
        deployment.deploy_kb_schema_sync(cfg, stage, deployment.get_env_config("test"), "sync")


def test_main_cli_runs_kb_schema_gate_before_deploys_and_combines_summary(tmp_path, monkeypatch, capsys):
    _make_kb_tree(tmp_path)
    backend_helper = tmp_path / "backend" / "scripts" / "schema_sync.py"
    backend_helper.parent.mkdir(parents=True)
    backend_helper.write_text("# backend schema helper\n", encoding="utf-8")
    cfg = deployment.SshConfig("", "", 22, "", "", local=True)
    calls = []
    monkeypatch.setattr(deployment, "build_ssh_config", lambda args: cfg)
    monkeypatch.setattr(deployment, "test_command", lambda command: True)
    monkeypatch.setattr(deployment, "create_backup",
                        lambda *a, **k: calls.append("backup") or "20261219-000000-abcdef")
    monkeypatch.setattr(deployment, "deploy_schema_sync",
                        lambda *a: calls.append("backend_schema") or "库=helpdesk_test 缺列=0")
    monkeypatch.setattr(deployment, "deploy_kb_schema_sync",
                        lambda *a: calls.append(("kb_schema", a[-1]))
                        or "智库库=helpdesk_test 当前=0018_draft_comments 目标=0018_draft_comments 状态=一致 已迁移=1")
    monkeypatch.setattr(deployment, "deploy_dependency_check",
                        lambda *a, **k: calls.append("dependency"))
    monkeypatch.setattr(deployment, "deploy_backend", lambda *a: calls.append("deploy_backend"))
    monkeypatch.setattr(deployment, "deploy_kb", lambda *a: calls.append("deploy_kb"))

    args = deployment.build_parser().parse_args([
        "--project-path", str(tmp_path), "-c", "backend,kb",
        "--local", "--yes", "--schema-mode", "sync",
    ])
    assert deployment.main_cli(args) == 0
    assert calls == [
        "backup", "backend_schema", ("kb_schema", "sync"),
        "dependency", "deploy_backend", "deploy_kb",
    ]
    out = capsys.readouterr().out
    assert "DEPLOY_SCHEMA_SUMMARY=后端[库=helpdesk_test 缺列=0]；智库[智库库=helpdesk_test" in out


def _write_fake_kb_app(server_root: Path, env_dir: Path):
    (env_dir).mkdir(parents=True)
    (env_dir / ".env").write_text("DATABASE_URL=mysql+pymysql://u:p@127.0.0.1/helpdesk_test\n",
                                  encoding="utf-8")
    (server_root / "alembic").mkdir(parents=True)
    (server_root / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    (server_root / "app" / "infra").mkdir(parents=True)
    (server_root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (server_root / "app" / "infra" / "__init__.py").write_text("", encoding="utf-8")
    (server_root / "app" / "settings.py").write_text(
        "from pathlib import Path\n"
        "class _S:\n"
        "    database_url = 'mysql+pymysql://u:p@127.0.0.1/helpdesk_test'\n"
        "def get_settings():\n"
        "    assert Path('.env').is_file()\n"
        "    return _S()\n",
        encoding="utf-8",
    )
    (server_root / "app" / "infra" / "db.py").write_text(
        "class _U:\n"
        "    database = 'helpdesk_test'\n"
        "class _E:\n"
        "    url = _U()\n"
        "    def dispose(self):\n"
        "        pass\n"
        "def create_db_engine(url):\n"
        "    return _E()\n",
        encoding="utf-8",
    )
    (server_root / "app" / "infra" / "schema.py").write_text(
        "import os, pathlib\n"
        "_STATE = pathlib.Path(os.environ['FAKE_KB_STATE_FILE'])\n"
        "def schema_state(engine):\n"
        "    current, head, state = _STATE.read_text(encoding='utf-8').split(',')\n"
        "    return current or None, head, state\n"
        "def apply_schema(engine):\n"
        "    _STATE.write_text('0018_draft_comments,0018_draft_comments,ok', encoding='utf-8')\n",
        encoding="utf-8",
    )


def _run_kb_helper(tmp_path, mode, initial_state):
    server_root = tmp_path / "new_server"
    env_dir = tmp_path / "existing_server"
    if not server_root.exists():
        _write_fake_kb_app(server_root, env_dir)
    state_file = tmp_path / "state.txt"
    state_file.write_text(initial_state, encoding="utf-8")
    env = {**os.environ, "FAKE_KB_STATE_FILE": str(state_file),
           "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    proc = subprocess.run(
        [sys.executable, str(KB_HELPER), "--server-root", str(server_root),
         "--env-dir", str(env_dir), "--mode", mode],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=30,
    )
    return proc, state_file.read_text(encoding="utf-8")


def test_helper_check_reports_behind_without_touching_db(tmp_path):
    proc, state = _run_kb_helper(tmp_path, "check", ",0018_draft_comments,behind")
    assert proc.returncode == 2, proc.stderr
    assert "KB_SCHEMA_STATE=behind" in proc.stdout
    assert "KB_SCHEMA_CURRENT=未初始化" in proc.stdout
    assert "落后于代码" in proc.stdout
    assert state == ",0018_draft_comments,behind"


def test_helper_sync_applies_migration_and_rechecks(tmp_path):
    proc, state = _run_kb_helper(tmp_path, "sync", ",0018_draft_comments,behind")
    assert proc.returncode == 0, proc.stderr
    assert "KB_SCHEMA_APPLIED=1" in proc.stdout
    assert "KB_SCHEMA_STATE=ok" in proc.stdout
    assert "KB_SCHEMA_DATABASE=helpdesk_test" in proc.stdout
    assert state == "0018_draft_comments,0018_draft_comments,ok"


def test_helper_check_ok_and_sync_noop(tmp_path):
    proc, state = _run_kb_helper(tmp_path, "check", "0018_draft_comments,0018_draft_comments,ok")
    assert proc.returncode == 0, proc.stderr
    assert "KB_SCHEMA_STATE=ok" in proc.stdout
    assert state == "0018_draft_comments,0018_draft_comments,ok"
    proc2, _ = _run_kb_helper(tmp_path, "sync", "0018_draft_comments,0018_draft_comments,ok")
    assert proc2.returncode == 0, proc2.stderr
    assert "KB_SCHEMA_APPLIED=0" in proc2.stdout

import tarfile

import deploy as deployment
from deploy import SshConfig


def _make_doc_service(root):
    server = root / "doc-service" / "server"
    (server / "app" / "api").mkdir(parents=True)
    (server / "app" / "__init__.py").write_text("", encoding="utf-8")
    (server / "app" / "api" / "v1.py").write_text("x = 1\n", encoding="utf-8")
    (server / "alembic" / "versions").mkdir(parents=True)
    (server / "alembic" / "versions" / "0001_init.py").write_text("", encoding="utf-8")
    (server / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    (server / "pyproject.toml").write_text("[project]\nname='topo-portal'\n", encoding="utf-8")
    (server / ".venv" / "bin").mkdir(parents=True)
    (server / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (server / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (server / "tests").mkdir()
    (server / "tests" / "test_x.py").write_text("", encoding="utf-8")
    web = root / "doc-service" / "web"
    (web / "dist" / "assets").mkdir(parents=True)
    (web / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    (web / "dist" / "assets" / "app.js").write_text("", encoding="utf-8")
    (web / "node_modules" / "pkg").mkdir(parents=True)
    (web / "node_modules" / "pkg" / "index.js").write_text("", encoding="utf-8")
    scripts = root / "doc-service" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "kb_schema_sync.py").write_text("# kb schema helper\n", encoding="utf-8")


def test_parse_components_includes_kb_in_all():
    assert deployment.parse_components(["all"]) == ["frontend", "backend", "ai", "kb"]
    assert deployment.parse_components(["kb"]) == ["kb"]
    assert deployment.parse_components(["backend,kb"]) == ["backend", "kb"]


def test_env_config_has_kb_paths_and_bases():
    test = deployment.get_env_config("test")
    assert test["KbRemote"] == "/data/apps/TestOpenRobotService/kb-portal"
    assert test["SupKb"] == "test-open-robot-kb"
    assert test["KbBase"] == "/t/app/kb/"
    prod = deployment.get_env_config("prod")
    assert prod["KbRemote"] == "/data/apps/OpenRobotService/kb-portal"
    assert prod["SupKb"] == "openrobot-kb"
    assert prod["KbBase"] == "/p/app/kb/"


def test_kb_artifact_only_packages_server_code_and_web_dist(tmp_path):
    _make_doc_service(tmp_path)
    out = tmp_path / "kb_portal.tar.gz"
    tarball, tar_name = deployment.component_artifact("kb", tmp_path, out_path=str(out))
    assert tar_name == deployment.KB_TAR
    with tarfile.open(tarball, "r:gz") as tar:
        names = set(tar.getnames())
    assert "server/app/__init__.py" in names
    assert "server/alembic/versions/0001_init.py" in names
    assert "server/alembic.ini" in names
    assert "server/pyproject.toml" in names
    assert "web/dist/index.html" in names
    assert not any(".venv" in name for name in names)
    assert "server/.env" not in names
    assert not any("node_modules" in name for name in names)
    assert not any(name.startswith("server/tests") for name in names)


def test_build_kb_artifacts_skips_web_build_and_writes_meta(tmp_path):
    _make_doc_service(tmp_path)
    artifact_dir = tmp_path / "artifacts"
    deployment.build_artifacts(
        tmp_path, ["kb"], "test", "build:test", artifact_dir, skip_build=True,
    )
    assert (artifact_dir / deployment.KB_TAR).is_file()
    meta = (artifact_dir / "BUILD_META.json").read_text(encoding="utf-8")
    assert '"components": [\n    "kb"\n  ]' in meta
    assert '"kb"' in meta


def test_build_kb_web_uses_environment_base(monkeypatch, tmp_path):
    web = tmp_path / "doc-service" / "web"
    (web / "node_modules").mkdir(parents=True)
    (web / "dist").mkdir()
    calls = []
    monkeypatch.setattr(
        deployment, "_run",
        lambda cmd, cwd=None, input_bytes=None: calls.append((cmd, cwd)) or 0,
    )
    deployment._build_kb_web(tmp_path, deployment.get_env_config("prod"), False, False)
    assert calls == [("VITE_BASE=/p/app/kb/ npm run build", str(web))]


def test_deploy_kb_preserves_runtime_files_and_restarts_supervisor(monkeypatch, tmp_path):
    (tmp_path / "doc-service" / "web" / "dist").mkdir(parents=True)
    commands = []
    restarts = []
    monkeypatch.setattr(deployment, "_build_kb_web", lambda *args: None)
    monkeypatch.setattr(
        deployment, "component_artifact",
        lambda *args, **kwargs: (tmp_path / "kb_portal.tar.gz", deployment.KB_TAR),
    )
    monkeypatch.setattr(deployment, "send_tarball", lambda cfg, tarball, name: "~/tmp/kb_portal.tar.gz")
    monkeypatch.setattr(
        deployment, "invoke_remote_cmd",
        lambda cfg, cmd: commands.append(cmd) or "KB_UPLOAD_DONE",
    )
    monkeypatch.setattr(deployment, "restart_supervisor", lambda cfg, service: restarts.append(service))
    cfg = SshConfig("", "", 22, "", "", local=True)
    deployment.deploy_kb(cfg, tmp_path, deployment.get_env_config("test"), skip_build=True)
    assert restarts == ["test-open-robot-kb"]
    cmd = commands[0]
    assert 'KB="/data/apps/TestOpenRobotService/kb-portal"' in cmd
    assert 'rm -rf "$KB/server/app"' in cmd
    assert 'cp -rf "$HOME/tmp/_ors_extract/kb/web/dist/." "$KB/web-dist/"' in cmd
    assert ".venv" not in cmd and ".env" not in cmd


def test_backup_and_rollback_include_kb(monkeypatch):
    env = deployment.get_env_config("test")
    script = deployment._backup_script("test", env, ["kb"], "20261217-120000-abcdef")
    assert 'KB="/data/apps/TestOpenRobotService/kb-portal"' in script
    assert 'tar -czf "$BK/kb.tar.gz" -C "$KB"' in script
    assert "web-dist" in script
    assert ".venv" not in script

    scripts = []
    restarts = []
    monkeypatch.setattr(
        deployment, "run_remote_script",
        lambda cfg, script, label="": scripts.append(script) or "ROLLBACK_APPLIED kb\n",
    )
    monkeypatch.setattr(deployment, "restart_supervisor", lambda cfg, service: restarts.append(service))
    cfg = SshConfig("", "", 22, "", "", local=True)
    deployment.rollback_to_backup(cfg, "test", env, "20261217-120000-abcdef")
    assert 'rm -rf "$KB/server/app" "$KB/web-dist"' in scripts[0]
    assert 'tar -xzf "$BK/kb.tar.gz" -C "$KB"' in scripts[0]
    assert restarts == ["test-open-robot-kb"]

# -*- coding: utf-8 -*-
"""import ↔ requirements 依赖声明审计（deploy/import_audit.py）的回归测试。

全部使用临时仓库构造，不依赖当前环境真实安装（real_map 由用例显式传入）。
"""
import json
import subprocess
import sys
from pathlib import Path

import import_audit as audit


def make_repo(tmp_path, backend_req="fastapi>=0.139.1\n", ai_req="",
              app_py="import fastapi\n", ai_py=""):
    root = tmp_path / "repo"
    (root / "backend" / "app").mkdir(parents=True)
    (root / "ai").mkdir(parents=True)
    (root / "backend" / "requirements.txt").write_text(backend_req, encoding="utf-8")
    (root / "ai" / "requirements.txt").write_text(ai_req, encoding="utf-8")
    (root / "backend" / "app" / "x.py").write_text(app_py, encoding="utf-8")
    (root / "ai" / "y.py").write_text(ai_py, encoding="utf-8")
    return root


def load_declared(root):
    declared = set()
    for rel in audit.REQUIREMENTS_FILES:
        declared |= audit.parse_requirements(root / rel)
    return declared


def test_missing_package_detected(tmp_path):
    root = make_repo(tmp_path)
    findings = audit.audit_imports(root, load_declared(root), {})
    tops = {f["import"] for f in findings}
    # fastapi 已声明不报；ai/y.py 无 import 不报
    assert "fastapi" not in tops
    assert tops == set()


def test_undeclared_import_reported_with_location(tmp_path):
    root = make_repo(tmp_path, app_py="import fastapi\nimport somepkg\n")
    findings = audit.audit_imports(root, load_declared(root), {})
    assert [(f["path"], f["line"], f["import"]) for f in findings] == [
        ("backend/app/x.py", 2, "somepkg")]


def test_alias_mapping_covers_jwt(tmp_path):
    root = make_repo(tmp_path, ai_req="PyJWT>=2.13.0\n",
                     ai_py="import jwt\n")
    findings = audit.audit_imports(root, load_declared(root), {})
    assert findings == []


def test_alias_mapping_flags_missing_paho(tmp_path):
    root = make_repo(tmp_path, ai_py="import paho.mqtt.client as mqtt\n")
    findings = audit.audit_imports(root, load_declared(root), {})
    assert len(findings) == 1 and findings[0]["import"] == "paho"


def test_allow_marker_skips(tmp_path):
    root = make_repo(tmp_path,
                     app_py="import somepkg  # import-audit: allow\n")
    findings = audit.audit_imports(root, load_declared(root), {})
    assert findings == []


def test_stdlib_relative_and_repo_packages_skipped(tmp_path):
    root = make_repo(tmp_path, app_py=(
        "import logging\n"
        "import os.path\n"
        "from app.modules.call import schemas\n"
        "from . import sibling\n"
        "from app import settings\n"
        "from plugin_agent.agent.catalog import Catalog\n"
    ))
    findings = audit.audit_imports(root, load_declared(root), {})
    assert findings == []


def test_usp_standalone_imports_are_scoped(tmp_path):
    """只允许现场脚本的特殊导入，服务端同名依赖仍要审计。"""
    server = Path(audit.__file__).resolve().parents[1] / "ai/agents/AiTaskPlatform/server_pull"
    root = make_repo(tmp_path, ai_py="import ray\nimport remote_exec\n")
    for name in ("usp_cli.py", "ray_actor_status_remote.py"):
        (root / "ai" / name).write_bytes((server / name).read_bytes())
    findings = audit.audit_imports(root, load_declared(root), {})
    assert [(f["path"], f["import"]) for f in findings] == [
        ("ai/y.py", "ray"), ("ai/y.py", "remote_exec"),
    ]


def test_usp_archive_runs_without_site_packages(tmp_path):
    cli = Path(audit.__file__).resolve().parents[1] / "ai/agents/AiTaskPlatform/server_pull/usp_cli.py"
    archive = tmp_path / "usp.pyz"
    for args in ([cli, "--pack", archive], [archive, "--help"]):
        subprocess.run([sys.executable, "-E", "-S", *args], cwd=tmp_path, check=True,
                       capture_output=True, timeout=30)


def test_skipped_directories_not_scanned(tmp_path):
    root = make_repo(tmp_path)
    (root / "ai" / "scripts").mkdir(parents=True)
    (root / "ai" / "tests").mkdir(parents=True)
    (root / "backend" / "scripts").mkdir(parents=True)
    (root / "ai" / "scripts" / "local_tool.py").write_text(
        "import somepkg\n", encoding="utf-8")
    (root / "ai" / "tests" / "test_x.py").write_text(
        "import somepkg\n", encoding="utf-8")
    (root / "backend" / "scripts" / "helper.py").write_text(
        "import somepkg\n", encoding="utf-8")
    findings = audit.audit_imports(root, load_declared(root), {})
    assert findings == []


def test_real_env_mapping_relaxes_when_declared(tmp_path):
    """环境真实映射（top_level.txt）参与判定：装了且声明了 → 不报。"""
    root = make_repo(tmp_path, ai_py="import weirdname\n")
    real_map = {"some-dist": {"weirdname"}}
    declared = load_declared(root) | {"some-dist"}
    findings = audit.audit_imports(root, declared, real_map)
    assert findings == []


def test_check_missing_import_lines(tmp_path):
    declared = {"fastapi"}
    lines = [
        ("backend/app/a.py", 3, "import fastapi"),
        ("backend/app/b.py", 1, "import jwt as pyjwt"),
        ("ai/c.py", 7, "import logging"),
    ]
    findings = audit.check_missing_import_lines(lines, declared, {})
    assert [(f["path"], f["import"]) for f in findings] == [
        ("backend/app/b.py", "jwt")]


def test_cli_check_exit_code(tmp_path):
    root = make_repo(tmp_path, app_py="import somepkg\n")
    proc = subprocess.run(
        [sys.executable, str(Path(audit.__file__)), "--root", str(root), "--check"],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert proc.returncode == 1 and "未声明 import" in proc.stdout


def test_cli_json_output(tmp_path):
    root = make_repo(tmp_path, app_py="import somepkg\n")
    proc = subprocess.run(
        [sys.executable, str(Path(audit.__file__)), "--root", str(root), "--json"],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    data = json.loads(proc.stdout)
    assert data["findings"][0]["import"] == "somepkg"

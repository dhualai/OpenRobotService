# -*- coding: utf-8 -*-
"""部署前依赖一致性门禁（deploy_dependency_check）的回归测试。

全部 mock 远端执行、不连接服务器，仅校验编排逻辑与错误分类。
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import deploy as deployment


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "ai").mkdir(parents=True)
    (root / "backend").mkdir(parents=True)
    (root / "ai" / "requirements.txt").write_text("fastapi>=0.139.1\n", encoding="utf-8")
    (root / "backend" / "requirements.txt").write_text("fastapi>=0.139.1\n", encoding="utf-8")
    return root


@pytest.fixture
def cfg():
    return deployment.SshConfig(
        host="127.0.0.1", user="tester", port=22, identity="", sudo_password="",
        dry_run=False, no_sudo=True, remote_tmp="~/tmp", local=True,
    )


def _probe_output(total=3, missing=0, missing_list="无"):
    return (
        f"DEP_TOTAL={total}\nDEP_MISSING={missing}\nDEP_MISSING_LIST={missing_list}\n"
    )


@pytest.fixture
def remote(monkeypatch):
    """记录远端的 send_file / run_remote_script / invoke_remote_cmd 调用。"""
    calls = {"sent": [], "scripts": [], "cmds": []}

    def fake_send(cfg, local_path, remote_path):
        calls["sent"].append((local_path, remote_path))

    def fake_script(cfg, script, *, label="远程脚本"):
        calls["scripts"].append(script)
        # 默认返回「全部齐备」的探测输出；测试可按需替换
        return _probe_output()

    def fake_cmd(cfg, command, *, sudo=False):
        calls["cmds"].append(command)

    monkeypatch.setattr(deployment, "send_file", fake_send)
    monkeypatch.setattr(deployment, "run_remote_script", fake_script)
    monkeypatch.setattr(deployment, "invoke_remote_cmd", fake_cmd)
    monkeypatch.setattr(deployment, "write_step", lambda *a, **k: None)
    monkeypatch.setattr(deployment, "write_info", lambda *a, **k: None)
    monkeypatch.setattr(deployment, "write_ok", lambda *a, **k: None)
    monkeypatch.setattr(deployment, "write_err", lambda *a, **k: None)
    return calls


def test_all_dependencies_ok_returns_summary(cfg, repo, remote):
    summary = deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                                 "check", ["ai", "backend"])
    assert "ai 缺=0/3" in summary and "backend 缺=0/3" in summary
    # 两个目标各投递一次 requirements、跑一次探测；check 模式不执行安装
    assert len(remote["sent"]) == 2
    assert len(remote["scripts"]) == 2
    assert remote["cmds"] == []


def test_check_mode_aborts_on_missing_package(cfg, repo, remote, monkeypatch):
    monkeypatch.setattr(
        deployment, "run_remote_script",
        lambda cfg, script, *, label="远程脚本": _probe_output(missing=2, missing_list="pyjwt(未安装),rich(未安装)"),
    )
    with pytest.raises(RuntimeError, match="依赖落后于代码"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                           "check", ["ai"])
    assert remote["cmds"] == []


def test_sync_mode_installs_missing_then_rechecks(cfg, repo, remote, monkeypatch):
    outputs = [_probe_output(missing=1, missing_list="pyjwt(未安装)"), _probe_output(missing=0)]
    monkeypatch.setattr(deployment, "run_remote_script",
                        lambda cfg, script, *, label="远程脚本": outputs.pop(0))
    summary = deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                                 "sync", ["ai"])
    assert "ai 缺=0/3" in summary
    assert len(remote["cmds"]) == 1
    cmd = remote["cmds"][0]
    assert "--no-deps" in cmd and "pip install" in cmd
    assert "--ignore-installed" in cmd
    assert "/opt/ai/bin/python" in cmd
    assert "pyjwt" in cmd
    assert "requirements" not in cmd


def test_sync_mode_never_upgrades_version_mismatch(cfg, repo, remote, monkeypatch):
    """sync 只补「未安装」；「版本不符」绝不自动升级，转人工中止（rich 案例）。"""
    outputs = [
        _probe_output(missing=2, missing_list="colorlog(未安装),rich==13.9.4(需>=15.0.0)"),
        _probe_output(missing=1, missing_list="rich==13.9.4(需>=15.0.0)"),
    ]
    monkeypatch.setattr(deployment, "run_remote_script",
                        lambda cfg, script, *, label="远程脚本": outputs.pop(0))
    with pytest.raises(RuntimeError, match="版本与声明不符"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                           "sync", ["ai"])
    assert len(remote["cmds"]) == 1
    cmd = remote["cmds"][0]
    # 补装命令只含未安装包，绝不出现版本不符的包名
    assert "colorlog" in cmd
    assert "rich" not in cmd


def test_split_missing_classifies_uninstalled_and_mismatch():
    un, mis = deployment._split_missing("colorlog(未安装),rich==13.9.4(需>=15.0.0) ...")
    assert un == ["colorlog"] and mis == ["rich==13.9.4(需>=15.0.0)"]
    assert deployment._split_missing("无") == ([], [])
    assert deployment._split_missing("a;rm -rf /(未安装)") == ([], [])


def test_sync_mode_fails_when_packages_still_missing(cfg, repo, remote, monkeypatch):
    monkeypatch.setattr(
        deployment, "run_remote_script",
        lambda cfg, script, *, label="远程脚本": _probe_output(missing=1, missing_list="pyjwt(未安装)"),
    )
    with pytest.raises(RuntimeError, match="依赖自动补齐失败"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                           "sync", ["ai"])
    assert len(remote["cmds"]) == 1


def test_missing_python_interpreter_aborts(cfg, repo, remote, monkeypatch):
    monkeypatch.setattr(deployment, "run_remote_script",
                        lambda cfg, script, *, label="远程脚本": "DEP_PY_MISSING=/opt/gone/bin/python\n")
    with pytest.raises(RuntimeError, match="解释器不存在"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/gone", "SchemaPython": "/opt/be/bin/python"},
                                           "check", ["ai"])


def test_probe_error_aborts(cfg, repo, remote, monkeypatch):
    monkeypatch.setattr(deployment, "run_remote_script",
                        lambda cfg, script, *, label="远程脚本": "DEP_PROBE_ERROR=packaging 不可用: boom\n")
    with pytest.raises(RuntimeError, match="探测脚本不可用"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                           "check", ["ai"])


def test_missing_requirements_file_aborts(cfg, repo, remote):
    (repo / "ai" / "requirements.txt").unlink()
    with pytest.raises(RuntimeError, match="缺少声明文件"):
        deployment.deploy_dependency_check(cfg, repo, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                           "check", ["ai"])


def test_probe_script_contains_expected_checks():
    script = deployment._REQUIREMENT_PROBE
    assert "importlib" in script or "from importlib import metadata" in script
    assert "DEP_MISSING_LIST=" in script
    assert "DEP_TOTAL=" in script
    # 探测脚本里的依赖缺失判定基于 dist-info（不依赖 pip）
    assert "metadata.version" in script


def test_from_artifacts_stage_carries_backend_requirements(tmp_path, monkeypatch, remote):
    """--from-artifacts 不 checkout 源码：后端产物必须带上 requirements.txt 供依赖门禁读取。"""
    source = tmp_path / "repo"
    (source / "backend" / "app").mkdir(parents=True)
    (source / "backend" / "main.py").write_text("", encoding="utf-8")
    (source / "backend" / "requirements.txt").write_text("fastapi>=0.139.1\n", encoding="utf-8")
    (source / "backend" / "scripts").mkdir()
    (source / "backend" / "scripts" / "schema_sync.py").write_text("print('schema')\n", encoding="utf-8")
    artifact_dir = tmp_path / "artifacts"
    deployment.build_artifacts(source, ["backend"], "test", "build:test", artifact_dir)
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr(deployment, "tempfile", SimpleNamespace(mkdtemp=lambda **kwargs: str(stage)))
    staged = deployment.stage_artifacts(artifact_dir, "test")
    assert (staged / "backend" / "requirements.txt").read_text(encoding="utf-8") == "fastapi>=0.139.1\n"
    cfg = deployment.SshConfig(
        host="127.0.0.1", user="tester", port=22, identity="", sudo_password="",
        dry_run=False, no_sudo=True, remote_tmp="~/tmp", local=True,
    )
    deployment.deploy_dependency_check(cfg, staged, {"CondaEnv": "/opt/ai", "SchemaPython": "/opt/be/bin/python"},
                                       "check", ["backend"])
    sent_paths = [p for p, _ in remote["sent"]]
    assert str(staged / "backend" / "requirements.txt") in sent_paths

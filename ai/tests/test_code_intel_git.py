# -*- coding: utf-8 -*-
"""代码智识 git 集成测试：用 git fast-import 构造小型版本化仓库验证真实检索链路。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from ai.core.code_intel.facts_index import build_facts_index
from ai.core.code_intel.manifest_builder import ManifestBuilder
from ai.core.code_intel.service import (
    CodeIntelService,
    clear_runtime_caches,
)

pytestmark = pytest.mark.asyncio


def _git(args, cwd, timeout=60):
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or b"").decode("utf-8", "replace")[:400])
    return proc.stdout


def _build_fixture_repo(root: Path):
    """一条仓库 Base，三个版本（2.7.3 / 2.8.0 / 补丁 2.8.0.1）。"""
    repo = root / "repos" / "Base"
    repo.mkdir(parents=True)
    _git(["init", "-q", "-b", "main"], repo)

    def blob(content: str) -> bytes:
        return content.encode("utf-8")

    def emit_file(stream: list[bytes], path: str, content: str):
        data = blob(content)
        stream.append(f"M 100644 inline {path}\n".encode())
        stream.append(f"data {len(data)}\n".encode())
        stream.append(data)
        stream.append(b"\n")

    def emit_commit(
        stream: list[bytes], mark: int, msg: str, files: dict[str, str], from_mark: int | None = None
    ):
        stream.append(b"commit refs/heads/main\n")
        stream.append(f"mark :{mark}\n".encode())
        stream.append(f"author Test <test@example.com> {1700000000 + mark * 100} +0000\n".encode())
        stream.append(f"committer Test <test@example.com> {1700000000 + mark * 100} +0000\n".encode())
        m = msg.encode("utf-8")
        stream.append(f"data {len(m)}\n".encode())
        stream.append(m + b"\n")
        if from_mark:
            stream.append(f"from :{from_mark}\n".encode())
        for path, content in files.items():
            emit_file(stream, path, content)
        stream.append(b"\n")

    def emit_tag(stream: list[bytes], tag: str, mark: int):
        stream.append(f"reset refs/tags/{tag}\n".encode())
        stream.append(f"from :{mark}\n\n".encode())

    stream: list[bytes] = []
    emit_commit(
        stream,
        1,
        "feat: 初始化版本",
        {
            "src/error_codes.py": (
                "from enum import Enum\n\n"
                "class ErrorCode(Enum):\n"
                "    DEVICE_POINT_BIND_MAP = 20050  # 外设绑定了地图点位 无法删除\n"
                "    ACTION_TEMPLATE_BIND_PERIPHERAL_DEVICE = 20104  # 动作模板被通用外设绑定\n"
            ),
            "src/service.py": (
                "DEFAULT_TIMEOUT = 30  # 默认超时秒数\n\n"
                "def handle_delete(device):\n"
                "    # 外设删除校验\n"
                "    if device.point_bound:\n"
                "        raise ErrorCode.DEVICE_POINT_BIND_MAP\n"
                "    return True\n"
            ),
            "src/adapter.py": ('def convert_edge(edge):\n    edge["avoidMap"] = 31\n    return edge\n'),
            "requirements.txt": "USP-Core==1.6.5\nrequests==2.32.0\n",
            ".env": "SECRET_TOKEN=supersecretvalue123\n",
            "logs/app.log": "error 20050 supersecretvalue123\n",
            "secrets.json": '{"token": "supersecretvalue123"}\n',
            "dist/bundle.js": "console.log('20050 supersecretvalue123');\n",
        },
    )
    emit_tag(stream, "v2.7.3", 1)

    emit_commit(
        stream,
        2,
        "feat: 新增 avoidMap 调整与超时默认值",
        {
            "src/adapter.py": ('def convert_edge(edge):\n    edge["avoidMap"] = 25\n    return edge\n'),
            "src/service.py": (
                "DEFAULT_TIMEOUT = 60  # 默认超时秒数\n\n"
                "def handle_delete(device):\n"
                "    # 外设删除校验\n"
                "    if device.point_bound:\n"
                "        raise ErrorCode.DEVICE_POINT_BIND_MAP\n"
                "    return True\n"
            ),
        },
        from_mark=1,
    )
    emit_tag(stream, "v2.8.0", 2)

    emit_commit(
        stream,
        3,
        "fix: 修复外设删除超时",
        {
            "src/service.py": (
                "DEFAULT_TIMEOUT = 90  # 默认超时秒数\n\n"
                "def handle_delete(device):\n"
                "    # 修复外设删除超时校验\n"
                "    if device.point_bound:\n"
                "        raise ErrorCode.DEVICE_POINT_BIND_MAP\n"
                "    return True\n"
            ),
        },
        from_mark=2,
    )
    emit_tag(stream, "v2.8.0.1", 3)

    marks_path = root / "marks.txt"
    _git(
        ["fast-import", "--quiet", f"--export-marks={marks_path}"],
        repo,
        timeout=60,
    ) if False else None
    # fast-import reads stdin
    proc = subprocess.run(
        ["git", "fast-import", "--quiet", f"--export-marks={marks_path}"],
        cwd=str(repo),
        input=b"".join(stream),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or b"").decode("utf-8", "replace")[:400])
    marks = {}
    for line in marks_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].startswith(":"):
            marks[int(parts[0][1:])] = parts[1]
    return repo, marks


@pytest.fixture(scope="module")
def git_fixture(tmp_path_factory):
    root = tmp_path_factory.mktemp("code_intel_git")
    repo, marks = _build_fixture_repo(root)
    commits = {1: marks[1], 2: marks[2], 3: marks[3]}
    manifest_path = root / "manifest.json"
    manifest_data = {
        "2.7.3": {
            "type": "release",
            "repos": {
                "Base": {"tag": "v2.7.3", "commit": commits[1]},
            },
        },
        "2.8.0": {
            "type": "release",
            "repos": {
                "Base": {"tag": "v2.8.0", "commit": commits[2]},
            },
        },
        "2.8.0.1": {
            "type": "patch",
            "based_on": "2.8.0",
            "inferred": True,
            "inferred_summary": "根据 v2.8.0..v2.8.0.1 提交自动推断：Base（fix: 修复外设删除超时）",
            "repos": {"Base": {"tag": "v2.8.0.1", "commit": commits[3]}},
        },
    }
    manifest_path.write_text(json.dumps(manifest_data, ensure_ascii=False), encoding="utf-8")
    old_env = {
        k: os.environ.get(k)
        for k in (
            "CODE_INTEL_HOME",
            "CODE_INTEL_TOOL_TIMEOUT_S",
            "CODE_INTEL_BUDGET_SECONDS",
            "CODE_INTEL_MAX_CODE_CALLS",
            "CODE_INTEL_FACTS_INDEX",
        )
    }
    os.environ["CODE_INTEL_HOME"] = str(root)
    os.environ["CODE_INTEL_TOOL_TIMEOUT_S"] = "20"
    os.environ["CODE_INTEL_BUDGET_SECONDS"] = "60"
    os.environ["CODE_INTEL_MAX_CODE_CALLS"] = "4"
    clear_runtime_caches()
    yield {"root": root, "repo": repo, "marks": marks, "manifest": manifest_path, "commits": commits}
    clear_runtime_caches()
    for k, v in old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture
def svc(git_fixture):
    clear_runtime_caches()
    return CodeIntelService(
        repos_dir=git_fixture["root"] / "repos",
        manifest_path=git_fixture["manifest"],
        facts_index_path=git_fixture["root"] / "no_facts_index.json",
    )


async def test_build_manifest_from_fixture_repo(git_fixture):
    root = git_fixture["root"]
    builder = ManifestBuilder(root / "repos", max_workers=2, compute_patch_changes=True)
    manifest, report = builder.build()
    assert "2.7.3" in manifest and "2.8.0" in manifest and "2.8.0.1" in manifest
    assert manifest["2.8.0.1"]["type"] == "patch" and manifest["2.8.0.1"]["inferred"] is True
    assert "修复外设删除超时" in manifest["2.8.0.1"]["inferred_summary"]
    base_patch = manifest["2.8.0.1"]["repos"]["Base"]
    assert base_patch["tag"] == "v2.8.0.1"
    assert base_patch["commit"] == git_fixture["commits"][3]
    assert base_patch["changes"]["commit_count"] == 1
    assert any("修复外设删除超时" in c["subject"] for c in base_patch["changes"]["commits"])
    assert report["latest_release"] == "2.8.0"
    # 缺 Core 仓库时映射缺失应进入异常报告而不是静默
    assert report["missing_repos"]
    assert any(i["repo"] == "Base" and i["core_version"] == "1.6.5" for i in report["core_version_misses"])


async def test_search_code_versioned_and_excludes_secrets(svc):
    r_old = svc.search_code("avoidMap", repo="Base", version="2.7.3", timeout_s=20)
    assert r_old["internal_only"] is True
    assert r_old["version"] == "2.7.3"
    assert r_old["results"], r_old.get("errors")
    assert any("avoidMap" in x["snippet"] and "31" in x["snippet"] for x in r_old["results"])
    r_new = svc.search_code("avoidMap", repo="Base", version="2.8.0", timeout_s=20)
    assert any("avoidMap" in x["snippet"] and "25" in x["snippet"] for x in r_new["results"])
    # 最新正式版默认（未传 version）
    r_latest = svc.search_code("DEFAULT_TIMEOUT", repo="Base", timeout_s=20)
    assert r_latest["assumed_latest"] is True and r_latest["version"] == "2.8.0"
    # 补丁版：使用补丁 commit
    r_patch = svc.search_code("DEFAULT_TIMEOUT", repo="Base", version="2.8.0.1", timeout_s=20)
    assert any("90" in x["snippet"] for x in r_patch["results"])
    # 敏感文件内容绝不进入结果（.env / log / secrets / dist 都被排除）
    r_secret = svc.search_code("supersecretvalue123", repo="Base", version="2.7.3", timeout_s=20)
    assert r_secret["results"] == []
    # 结果缓存：同查询二次命中缓存
    r_again = svc.search_code("avoidMap", repo="Base", version="2.7.3", timeout_s=20)
    assert r_again.get("cached") is True


async def test_read_code_and_exclusions(svc):
    r = svc.read_code("2.8.0", "Base", "src/service.py", 1, 4, timeout_s=20)
    assert "DEFAULT_TIMEOUT = 60" in r["snippet"]
    assert r["internal_only"] is True
    r2 = svc.read_code("2.8.0", "Base", "src/service.py", 4, 6, timeout_s=20)
    assert r2["symbol"] == "handle_delete"
    bad = svc.read_code("2.8.0", "Base", ".env", 1, 2, timeout_s=20)
    assert bad["error"] == "excluded_path"
    bad2 = svc.read_code("2.8.0", "Base", "../secret.py", 1, 2, timeout_s=20)
    assert bad2["error"] == "invalid_path"


async def test_lookup_fact_error_code_and_domain(svc):
    r = svc.lookup_fact("error_code", "20050", version="2.7.3", repo="Base", timeout_s=20)
    assert r["internal_only"] is True
    assert r["facts"], r.get("notes")
    fact = next(f for f in r["facts"] if str(f.get("value")) == "20050")
    assert fact["key"] == "DEVICE_POINT_BIND_MAP"
    assert fact["kind"] == "error_code"
    assert "外设绑定" in fact.get("label", "")
    # domain 是模型提示：猜错（enum 查 20050）时不返回空，而是放宽并标注
    r_enum = svc.lookup_fact("enum", "20050", version="2.7.3", repo="Base", timeout_s=20)
    assert any(str(f.get("value")) == "20050" for f in r_enum["facts"])
    assert any("已放宽" in n for n in r_enum.get("notes") or [])


async def test_search_version_diff_release_and_patch(svc):
    r = svc.search_version_diff("2.7.3", "2.8.0", "avoidMap", repo="Base", timeout_s=20)
    assert r["internal_only"] is True
    assert r["matched"] is True
    assert r["total_commits"] >= 1
    assert r["changes"] and r["changes"][0]["repo"] == "Base"
    blob = json.dumps(r["changes"], ensure_ascii=False)
    assert "avoidMap" in blob
    # 补丁版本：自动推断标记 + 变更内容
    rp = svc.search_version_diff("2.8.0", "2.8.0.1", "外设删除 超时", repo="Base", timeout_s=20)
    assert rp["inferred"] is True
    assert rp["type"] == "patch" and rp["based_on"] == "2.8.0"
    assert rp["matched"] is True
    assert rp["changes"]
    assert "DEFAULT_TIMEOUT" in json.dumps(rp["changes"], ensure_ascii=False)
    # 缺省 from_version：补丁自动取 based_on
    rp2 = svc.search_version_diff(None, "2.8.0.1", "", repo="Base", timeout_s=20)
    assert rp2["from_version"] == "2.8.0"
    # 未知版本返回明确错误
    bad = svc.search_version_diff("9.9.9", "2.8.0", "", repo="Base", timeout_s=20)
    assert bad["error"] in ("unknown_version", "unknown_from_version")


async def test_facts_index_build_and_lookup(git_fixture, tmp_path):
    clear_runtime_caches()
    idx_path = tmp_path / "facts_index.json"
    payload = build_facts_index(
        manifest_path=git_fixture["manifest"],
        repos_dir=git_fixture["root"] / "repos",
        out_path=idx_path,
        versions=["2.7.3"],
    )
    assert idx_path.exists()
    facts = payload["versions"]["2.7.3"]["facts"]
    assert any(f.get("key") == "DEVICE_POINT_BIND_MAP" and str(f.get("value")) == "20050" for f in facts)
    assert not any("supersecretvalue123" in json.dumps(f, ensure_ascii=False) for f in facts)
    svc = CodeIntelService(
        repos_dir=git_fixture["root"] / "repos",
        manifest_path=git_fixture["manifest"],
        facts_index_path=idx_path,
    )
    r = svc.lookup_fact("error_code", "20050", version="2.7.3", repo="Base", timeout_s=20)
    assert r["source"] == "facts_index"
    assert any(str(f.get("value")) == "20050" for f in r["facts"])

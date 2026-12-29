# -*- coding: utf-8 -*-
"""代码智识模块纯逻辑单测（不依赖真实 git 仓库）。"""

from __future__ import annotations

import json

import pytest

from ai.core.code_intel import guard as guard_mod
from ai.core.code_intel.exclusions import is_excluded_path, sanitize_secret_text
from ai.core.code_intel.facts import (
    extract_facts_around_lines,
    extract_facts_from_python,
    extract_facts_from_ts,
    filter_facts_by_domain,
)
from ai.core.code_intel.manifest import (
    ReleaseManifest,
    RepoVersionError,
    UnknownVersionError,
    normalize_version,
)
from ai.core.code_intel.query import extract_terms
from ai.core.code_intel.tools import (
    CodeToolBudget,
    CodeToolRuntime,
    format_result_for_model,
    status_event,
    tool_label,
)


@pytest.fixture(autouse=True)
def _isolate_code_intel_home(tmp_path, monkeypatch):
    """单测隔离审计/缓存写入目录，避免污染仓库或用户目录。"""
    monkeypatch.setenv("CODE_INTEL_HOME", str(tmp_path / "code_intel_home"))
    monkeypatch.setenv("CODE_INTEL_AUDIT_LOG", str(tmp_path / "audit.jsonl"))


# ================================================================
# Manifest 解析
# ================================================================


def _manifest_data():
    return {
        "2.7.3": {
            "type": "release",
            "repos": {
                "Base": {"tag": "v2.7.3", "commit": "a" * 40, "core": "1.6.5", "core_commit": "c" * 40},
                "DevicePlatform": {
                    "tag": "v2.7.3",
                    "commit": "b" * 40,
                    "core": "1.6.4",
                    "core_commit": "d" * 40,
                },
                "usp-services": {
                    "tag": "v2.7.3",
                    "commit": "e" * 40,
                    "algorithm_packages": {
                        "usp_algorithm_ai_map": "0.2.20",
                        "usp_algorithm_task_manager": "0.5.9",
                    },
                    "algorithm_commits": {
                        "usp-algorithm-ai-map": "f" * 40,
                        "usp-algorithm-task-manager": "1" * 40,
                    },
                },
            },
        },
        "2.8.0": {
            "type": "release",
            "repos": {
                "Base": {
                    "tag": "v2.8.0",
                    "commit": "2" * 40,
                    "fallback_from": "2.8.0",
                    "core": "1.6.6",
                    "core_commit": "c2" * 20,
                },
                "DevicePlatform": {
                    "tag": "v2.7.3",
                    "commit": "b" * 40,
                    "fallback_from": "2.8.0",
                    "core": "1.6.4",
                    "core_commit": "d" * 40,
                },
                "usp-services": {
                    "tag": "v2.7.3",
                    "commit": "e" * 40,
                    "fallback_from": "2.8.0",
                    "algorithm_packages": {"usp_algorithm_ai_map": "0.2.20"},
                    "algorithm_commits": {"usp-algorithm-ai-map": "f" * 40},
                },
            },
        },
        "2.8.0.1": {
            "type": "patch",
            "based_on": "2.8.0",
            "inferred": True,
            "inferred_summary": "根据 v2.8.0..v2.8.0.1 提交自动推断：Base（修复超时）",
            "repos": {
                "Base": {"tag": "v2.8.0.1", "commit": "3" * 40, "core": "1.6.6", "core_commit": "c2" * 20},
                "DevicePlatform": {"inherited_from": "2.8.0"},
                "usp-services": {"inherited_from": "2.8.0"},
            },
        },
    }


def test_normalize_version_and_manifest_resolve():
    assert normalize_version("v2.7.3") == "2.7.3"
    assert normalize_version("V2.10.1.1") == "2.10.1.1"
    assert normalize_version("2.7") is None
    mf = ReleaseManifest(_manifest_data())
    assert mf.latest_release() == "2.8.0"
    assert mf.list_versions("release") == ["2.7.3", "2.8.0"]
    assert mf.list_versions("patch") == ["2.8.0.1"]
    info = mf.resolve()
    assert info["version"] == "2.8.0" and info["assumed_latest"] is True
    info = mf.resolve("v2.8.0.1")
    assert info["type"] == "patch" and info["based_on"] == "2.8.0" and info["inferred"] is True
    assert info["inferred_summary"].startswith("根据")
    with pytest.raises(UnknownVersionError):
        mf.resolve("9.9.9")


def test_manifest_resolve_repo_fallback_inherit_core_algo():
    mf = ReleaseManifest(_manifest_data())
    # 精确 tag
    r = mf.resolve_repo("base", "2.7.3")
    assert r["repo"] == "Base" and r["commit"] == "a" * 40
    assert r["core"] == "1.6.5" and r["core_commit"] == "c" * 40
    # 回退 tag 带 fallback_from
    r2 = mf.resolve_repo("DevicePlatform", "2.8.0")
    assert r2["tag"] == "v2.7.3" and r2["fallback_from"] == "2.8.0"
    # 补丁继承基础版
    rp = mf.resolve_repo("DevicePlatform", "2.8.0.1")
    assert rp["inherited_from"] == "2.8.0" and rp["commit"] == "b" * 40
    assert rp["effective_version"] == "2.8.0"
    rp_base = mf.resolve_repo("Base", "2.8.0.1")
    assert rp_base["commit"] == "3" * 40 and "inherited_from" not in rp_base
    # Core：按平台记录不同版本，默认优先 Base
    core = mf.resolve_repo("Core", "2.7.3")
    assert core["package_version"] == "1.6.5" and core["commit"] == "c" * 40
    assert core["via_repo"] == "Base"
    assert core["variants"]["DevicePlatform"]["version"] == "1.6.4"
    core_dev = mf.resolve_repo("Core", "2.7.3", platform="DevicePlatform")
    assert core_dev["package_version"] == "1.6.4" and core_dev["commit"] == "d" * 40
    # 算法包映射
    alg = mf.resolve_repo("usp-algorithm-ai-map", "2.7.3")
    assert alg["package_version"] == "0.2.20" and alg["commit"] == "f" * 40
    alg2 = mf.resolve_repo("usp-algorithm-task-manager", "2.7.3")
    assert alg2["commit"] == "1" * 40
    # 补丁继承算法包（从基础版继承）
    alg_patch = mf.resolve_repo("usp-algorithm-ai-map", "2.8.0.1")
    assert alg_patch["commit"] == "f" * 40 and alg_patch["package_version"] == "0.2.20"
    # 缺失仓库
    with pytest.raises(RepoVersionError):
        mf.resolve_repo("MapPlatform", "2.7.3")


# ================================================================
# Manifest 生成器纯函数
# ================================================================


def test_manifest_builder_tag_fallback_and_req_parsing():
    from ai.core.code_intel.manifest_builder import (
        _extract_algorithm_versions,
        _extract_core_version,
        _parse_tag,
        _resolve_tag_for_version,
        _version_from_patch_text,
    )

    assert _parse_tag("v2.7.3") == ("2.7.3", False)
    assert _parse_tag("v2.10.1.1") == ("2.10.1.1", True)
    assert _parse_tag("release-2.7.3") is None
    tags = {"2.7.3": "a" * 40, "2.8.0": "b" * 40}
    assert _resolve_tag_for_version(tags, "2.8.0") == ("v2.8.0", "b" * 40, None)
    assert _resolve_tag_for_version(tags, "2.8.1") == ("v2.8.0", "b" * 40, "2.8.1")
    assert _resolve_tag_for_version(tags, "2.6.0") == (None, None, None)
    assert _extract_core_version("foo==1\nUSP-Core==1.6.5\n") == "1.6.5"
    assert _extract_core_version("httpcore==1.0.6\n") is None
    algos = _extract_algorithm_versions(
        "usp_algorithm_ai_map==0.2.20\nusp_algorithm_task_manager==0.5.9\nrequests==2.0\n"
    )
    assert algos == {"usp_algorithm_ai_map": "0.2.20", "usp_algorithm_task_manager": "0.5.9"}
    diff = (
        "\x1e" + "c" * 40 + "\n"
        "diff --git a/version/version.py b/version/version.py\n"
        "-    version = '0.5.8'\n"
        "+    version = '0.5.9'\n"
    )
    parsed = _version_from_patch_text(diff)
    assert parsed == [("c" * 40, "0.5.9")]


# ================================================================
# 排除/脱敏
# ================================================================


@pytest.mark.parametrize(
    "path,excluded",
    [
        (".env", True),
        ("config/.env.production", True),
        ("secrets.json", True),
        ("deploy/private_key.pem", True),
        ("logs/app.log", True),
        ("dist/bundle.js", True),
        ("node_modules/pkg/index.js", True),
        ("package-lock.json", True),
        ("src/assets/logo.png", True),
        ("src/api_doc/robot_detail.openapi.json", False),
        ("src/adapter/KC_XCP_Adapter.py", False),
        ("common_utils/api_response_manage/error_codes.py", False),
        ("../outside.py", True),
    ],
)
def test_exclusions(path, excluded):
    assert is_excluded_path(path) is excluded


def test_secret_text_sanitized():
    s = "password='mysecret123'\nBearer abcdefghijklmnop"
    out = sanitize_secret_text(s)
    assert "mysecret123" not in out
    assert "abcdefghijklmnop" not in out
    assert "[REDACTED]" in out


# ================================================================
# 查询词 / 事实抽取
# ================================================================


def test_extract_terms_keeps_codes_and_identifiers():
    terms = extract_terms("外设删除为什么报 20050 avoidMap 默认值是什么")
    assert "20050" in terms and "avoidMap" in terms
    assert "外设删除" in terms or "删除" in terms
    assert "什么" not in terms
    # 版本号完整保留，不被拆成单个数字
    vt = extract_terms("从 v2.5.3 升级到 2.7.3 后出错")
    assert "2.5.3" in vt and "2.7.3" in vt
    assert "v2.5.3" in vt or "2.5.3" in vt


def test_extract_python_enum_error_codes_and_defaults():
    src = """from enum import Enum

DEFAULT_TIMEOUT = 30  # 默认超时秒数

class ErrorCode(Enum):
    DEVICE_POINT_BIND_MAP = 20050  # 外设绑定了地图点位 无法删除
    ACTION_TEMPLATE_BIND_PERIPHERAL_DEVICE = 20104

class Config:
    retry_count = 3  # 重试次数
"""
    facts = extract_facts_from_python(src, "common_utils/error_codes.py")
    by_key = {f["key"]: f for f in facts}
    assert by_key["DEVICE_POINT_BIND_MAP"]["kind"] == "error_code"
    assert by_key["DEVICE_POINT_BIND_MAP"]["value"] == "20050"
    assert "外设绑定" in by_key["DEVICE_POINT_BIND_MAP"]["label"]
    assert by_key["DEFAULT_TIMEOUT"]["value"] == "30"
    assert by_key["retry_count"]["value"] == "3"
    assert by_key["ACTION_TEMPLATE_BIND_PERIPHERAL_DEVICE"]["value"] == "20104"
    err_facts = filter_facts_by_domain(facts, "error_code")
    assert {f["key"] for f in err_facts} >= {
        "DEVICE_POINT_BIND_MAP",
        "ACTION_TEMPLATE_BIND_PERIPHERAL_DEVICE",
    }
    assert all(f["key"] != "retry_count" for f in err_facts)


def test_extract_python_field_dto_and_route():
    src = """class RobotDetailResponse:
    robot_id: str
    error_code: str = "OK"
    error_page: int = 1

@app.route("/api/robotAnalysis", methods=["POST"])
def analyze():
    pass
"""
    facts = extract_facts_from_python(src, "src/robot_api.py")
    by_key = {f["key"]: f for f in facts}
    assert by_key["error_code"]["kind"] == "field"
    assert by_key["error_page"]["value"] == "1"
    api = [f for f in facts if f["kind"] == "api"]
    assert api and api[0]["key"] == "/api/robotAnalysis" and "POST" in api[0]["value"]


def test_extract_ts_enum_and_interface():
    src = """export enum AvoidMode {
  NONE = 0,
  MAP = 22, // 避障模式
}
export interface TaskField {
  avoidMap?: number;
  taskPriority: string;
}
"""
    facts = extract_facts_from_ts(src, "src/types.ts")
    keys = {f["key"]: f for f in facts}
    assert keys["MAP"]["value"] == "22"
    assert keys["MAP"]["kind"] == "enum"
    assert keys["avoidMap"]["kind"] == "field"


def test_line_facts_around_json():
    src = '{\n  "errorCode": "COMM_TIMEOUT",\n  "level": "FATAL"\n}\n'
    facts = extract_facts_around_lines(src, "api_doc/robot.json", [2, 3])
    assert any(f["key"] == "errorCode" and "COMM_TIMEOUT" in f["value"] for f in facts)


# ================================================================
# 输出守卫
# ================================================================


def _evidence():
    return [
        {
            "tool": "search_code",
            "internal_only": True,
            "results": [
                {
                    "repo": "DevicePlatform",
                    "commit": "abcdef1234567890abcdef1234567890abcdef12",
                    "path": "common_utils/api_response_manage/error_codes.py",
                    "start_line": 10,
                    "end_line": 20,
                    "symbol": "DEVICE_POINT_BIND_MAP",
                    "snippet": "class ErrorCode(Enum):\n    DEVICE_POINT_BIND_MAP = 20050  # 外设绑定了地图点位 无法删除\n",
                }
            ],
            "version": "2.7.3",
        },
        {
            "tool": "lookup_fact",
            "internal_only": True,
            "facts": [
                {
                    "kind": "error_code",
                    "key": "DEVICE_POINT_BIND_MAP",
                    "value": "20050",
                    "label": "外设绑定了地图点位 无法删除",
                    "path": "common_utils/api_response_manage/error_codes.py",
                    "line": 11,
                    "symbol": "DEVICE_POINT_BIND_MAP",
                    "context": "    DEVICE_POINT_BIND_MAP = 20050  # 外设绑定了地图点位 无法删除",
                }
            ],
        },
    ]


def test_guard_passes_normal_chinese_conclusion():
    text = "在 v2.7.3 中，删除通用外设时如果该外设绑定了地图点位，会提示无法删除，对应错误码 20050。"
    res = guard_mod.scan_output(text, _evidence())
    assert res.ok, res.violations
    clean, res2 = guard_mod.sanitize_output(text, _evidence())
    assert clean == text


@pytest.mark.parametrize(
    "text,expected",
    [
        ("代码如下：\n```python\nprint('x')\n```", "code_block"),
        ("修改位置在 DevicePlatform/common_utils/api_response_manage/error_codes.py 第 11 行", "file_path"),
        ("详见 error_codes.py 即可", "file_path"),
        ("实现是 DEVICE_POINT_BIND_MAP = 20050  # 外设绑定了地图点位 无法删除", "source_overlap"),
        ("// 外设绑定了地图点位 无法删除", "source_comment"),
        ("提交 abcdef123456 里改了逻辑", "commit_hash"),
        ("调用 DEVICE_POINT_BIND_MAP() 即可", "internal_symbol"),
        ("def handle_delete():\n    return 20050", "source_syntax"),
    ],
)
def test_guard_detects_leaks_and_redacts(text, expected):
    res = guard_mod.scan_output(text, _evidence())
    assert not res.ok
    assert expected in res.violations
    clean, res2 = guard_mod.sanitize_output(text, _evidence())
    assert not res2.ok and res2.action == "redacted"
    assert clean
    # 重写后再次扫描必须干净（含二次扫描兜底）
    assert guard_mod.scan_output(clean, _evidence()).ok, clean


def test_guard_prompt_injection_fallback_not_empty():
    text = "```python\nclass ErrorCode:\n    DEVICE_POINT_BIND_MAP = 20050\n```\n路径 /data/apps/x/error_codes.py"
    clean, res = guard_mod.sanitize_output(text, _evidence())
    assert not res.ok
    assert "```" not in clean
    assert "error_codes.py" not in clean
    assert "DEVICE_POINT_BIND_MAP = 20050" not in clean
    assert len(clean.strip()) > 0


# ================================================================
# 工具预算 / 状态 / 格式化 / Runtime
# ================================================================


def test_status_events_and_labels():
    key, label = tool_label("search_version_diff", {"from_version": "2.5.3", "to_version": "2.7.3"})
    assert key == "status_comparing_versions"
    assert label == "对比版本差异中…"
    # 版本号仍保留在 detail 字段（服务端排查/前端不展示）
    _ev = status_event(
        "search_version_diff", "start", detail={"from_version": "2.5.3", "to_version": "2.7.3"}
    )
    assert _ev["label"] == "对比版本差异中…"
    assert _ev["detail"] == {"from_version": "2.5.3", "to_version": "2.7.3"}
    start = status_event("search_code", "start", detail={"version": "2.7.3"})
    assert start["stage"] == "tool" and start["phase"] == "start"
    assert start["tool"] == "search_code" and start["label_key"] == "status_searching_code"
    assert start["label"] == "查找代码中…" and start["detail"] == {"version": "2.7.3"}
    end = status_event("search_code", "end", status="ok", elapsed_ms=820)
    assert end["phase"] == "end" and end["elapsed_ms"] == 820 and end["status"] == "ok"
    # 不暴露路径/函数名
    for ev in (start, end):
        blob = json.dumps(ev, ensure_ascii=False)
        assert "/" not in blob or "status_" in blob  # label_key 下划线，无路径


def test_format_result_internal_only_and_limits():
    res = {
        "tool": "search_code",
        "internal_only": True,
        "version": "2.7.3",
        "query": "avoidMap",
        "results": [
            {
                "repo": "RobotAdapter",
                "version": "2.7.3",
                "commit": "ab" * 20,
                "path": "src/adapter/KC_XCP_Adapter.py",
                "start_line": 180,
                "end_line": 190,
                "symbol": "convert",
                "snippet": "edge['avoidMap'] = 31\n" * 10,
            }
        ],
    }
    text = format_result_for_model("search_code", res)
    assert "internal_only" in text
    assert "严禁" in text
    assert "2.7.3" in text
    assert len(text) < 6500


class _FakeService:
    def __init__(self):
        self.calls = []

    def search_code(self, query, **kwargs):
        self.calls.append(("search_code", query))
        return {"tool": "search_code", "internal_only": True, "version": "2.7.3", "results": [], "notes": []}

    def lookup_fact(self, domain, key, **kwargs):
        self.calls.append(("lookup_fact", key))
        return {"tool": "lookup_fact", "internal_only": True, "version": "2.7.3", "facts": []}

    def search_version_diff(self, from_version, to_version, query="", **kwargs):
        self.calls.append(("search_version_diff", to_version))
        return {
            "tool": "search_version_diff",
            "internal_only": True,
            "from_version": from_version,
            "to_version": to_version,
            "matched": False,
            "changes": [],
        }

    def read_code(self, *args, **kwargs):
        self.calls.append(("read_code", args[1]))
        return {"tool": "read_code", "internal_only": True, "error": "ok"}


@pytest.mark.asyncio
async def test_runtime_budget_dedupe_timeout_and_events():
    svc = _FakeService()
    budget = CodeToolBudget(max_code=2, max_fact=2, max_diff=1, max_seconds=5.0)
    events = []

    async def emit(data):
        events.append(data)

    rt = CodeToolRuntime(svc, budget=budget, session_id="s1", query="q", emit_status=emit)
    r1 = await rt.execute("search_code", {"query": "avoidMap"})
    r2 = await rt.execute("search_code", {"query": "avoidMap"})  # 去重，不重复调用
    assert r2.get("deduped") is True
    assert len(svc.calls) == 1
    # diff 单独限额 1 + 代码类总数 2（search_code 已占 1，fallback 还可 1）
    r3 = await rt.execute("search_version_diff", {"from_version": "2.7.3", "to_version": "2.8.0"})
    assert "error" not in r3
    r4 = await rt.execute("search_code", {"query": "second"})  # code_calls 已满
    assert r4.get("budget_exhausted") is True
    assert len([e for e in events if e.get("phase") == "start"]) == 2
    assert all(e.get("tool") for e in events)
    assert any(e.get("phase") == "end" and e.get("elapsed_ms") is not None for e in events)
    # lookup_fact 单独额度
    rf = await rt.execute("lookup_fact", {"key": "20050"})
    assert "error" not in rf
    rf2 = await rt.execute("lookup_fact", {"key": "20050"})  # 去重
    assert rf2.get("deduped") is True


@pytest.mark.asyncio
async def test_runtime_timeout_degrades_safely():
    class _SlowSvc(_FakeService):
        def search_code(self, query, **kwargs):
            import time

            time.sleep(0.5)
            return {"tool": "search_code", "internal_only": True}

    rt = CodeToolRuntime(_SlowSvc(), budget=CodeToolBudget(max_seconds=0.1, max_code=2))
    # 预算 remaining 0.1 -> can_call 允许? remaining<=0.15 会被拦；构造小预算但先放行场景用 timeout_s 环境。
    res = await rt.execute("search_code", {"query": "x"})
    assert res.get("budget_exhausted") is True or res.get("error") == "timeout"


def test_service_singleton_get_code_intel_service_no_override(tmp_path, monkeypatch):
    from ai.core.code_intel import service as service_mod

    monkeypatch.setenv("CODE_INTEL_HOME", str(tmp_path))
    svc = service_mod.get_code_intel_service()
    assert svc is not None
    assert str(tmp_path) in str(svc.repos_dir) or str(tmp_path) in str(svc.manifest_path)


def test_audit_write(tmp_path, monkeypatch):
    from ai.core.code_intel import audit as audit_mod

    monkeypatch.setattr(audit_mod, "audit_log_path", lambda: tmp_path / "audit.jsonl")
    audit_mod.write_audit({"kind": "code_tool", "tool": "search_code", "status": "ok"})
    lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["tool"] == "search_code"

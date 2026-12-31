"""插件开发 Agent 的工具集与状态管理。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import skill as skill_mod
from .catalog import Catalog
from .config import TEMPLATE_DIR, skill_version
from .packager import package_plugin as _package
from .smoke import run_smoke
from .validator import validate_plugin as _validate
from .verification import verify_against_environment
from .workspace import Workspace

MAX_OBSERVATION_CHARS = 12000


@dataclass
class RunState:
    requirement: str
    workspace: Workspace
    model: str
    scaffolded: bool = False
    validation_ok: bool = False
    smoke_ok: bool = False
    verification_ok: bool = False
    packaged_ok: bool = False
    finished: bool = False
    finish_summary: str = ""
    last_validation: Optional[Dict[str, Any]] = None
    last_smoke: Optional[Dict[str, Any]] = None
    last_verification: Optional[Dict[str, Any]] = None
    last_package: Optional[Dict[str, Any]] = None
    tool_events: List[Dict[str, Any]] = field(default_factory=list)

    def mark_files_changed(self) -> None:
        self.validation_ok = False
        self.smoke_ok = False
        self.verification_ok = False
        self.last_verification = None
        self.packaged_ok = False


def _truncate(text: str, limit: int = MAX_OBSERVATION_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...（已截断，共 {len(text)} 字符）"


def _dumps(obj: Any) -> str:
    return _truncate(json.dumps(obj, ensure_ascii=False, default=str))


TOOL_SPECS: List[Dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_interfaces",
            "description": (
                "检索当前目标 USP 版本目录中的接口（按 USP 版本快照 + 业务模块组织）。"
                "返回匹配接口的精简列表（id、名称、module、method、path、since_version、status、摘要、是否危险）。"
                "可按 query 搜名称/描述/路径/字段；可选 module 限定模块。开发前先检索，再对候选调用 get_interface 看完整字段。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索词，如「库位 空满 状态」「创建任务」「任务回调」「机器人 电量 坐标」"},
                    "module": {"type": "string", "description": "可选：限定模块名（见运行时注入的模块列表）"},
                    "limit": {"type": "integer", "description": "返回数量，默认 6", "default": 6},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_interface",
            "description": "获取某个接口在当前 USP 版本目录中的完整定义：所属模块、请求参数、请求示例、响应字段、响应示例、注意事项、错误码、危险标记、since_version/status。参数 id 可传接口目录 id（如 task.create）、路径或中文名。",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "接口目录 id / path / 名称"}},
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_skill_reference",
            "description": "读取 Skill 参考文档全文。可选：manifest_schema.md（manifest 字段）、plugin_contract.md（插件运行契约与冒烟场景）、interface_catalog_guide.md（接口目录注意事项与危险接口）。",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "参考文档文件名，如 manifest_schema.md"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "scaffold_plugin",
            "description": "用 PluginTemplate 在当前插件工作区生成脚手架（manifest.json / plugin.py / usp_client.py / config.example.json / README.md / tests/）。只能调用一次，需在工作区为空时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "plugin_id": {"type": "string", "description": "插件 id（小写字母/数字/-/_，3-40 位），须与工作区目录名一致"},
                    "name": {"type": "string", "description": "中文名称"},
                    "description": {"type": "string", "description": "一句话需求描述"},
                    "plugin_type": {"type": "string", "enum": ["service", "hook"], "description": "插件类型，默认 service"},
                },
                "required": ["plugin_id", "name", "description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "列出当前插件目录下的文件（相对路径与大小）。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读取插件目录内某个文件的内容。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "相对插件目录的路径，如 plugin.py"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "写入（覆盖）插件目录内的文件；自动创建父目录。注意：任何 write_file 之后，之前的 validate_plugin / smoke_test / package_plugin 结果作废，需要重新校验。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对插件目录的路径，如 plugin.py 或 tests/test_rules.py"},
                    "content": {"type": "string", "description": "完整文件内容"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "validate_plugin",
            "description": "校验插件：目录结构、manifest 必填字段、接口目录一致性（manifest 声明与代码里的接口路径）、危险接口红线、config_schema、Python 语法、运行插件自带 pytest。返回 ok/errors/warnings/checks。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "smoke_test",
            "description": (
                "启动本地 Mock USP 并连续调用 run_once 若干轮验证行为。"
                "Mock 对当前目录中的所有已登记接口都可用：常用任务/库位接口有内置有状态 mock（Mock 库位：storage-01 为 FULL，storage-02/03/04 为 EMPTY；创建的任务保持 SCHEDULING；支持创建/查询/取消任务等），"
                "其他模块接口按接口目录里的 response_example 返回示例响应（无示例时返回成功信封）。"
                "scenario=auto（默认）：目录里同时有库位查询和创建任务接口时跑 full_empty_trigger 搬运断言，否则跑 basic 通用检查；"
                "full_empty_trigger 断言：连续 2 轮恰好创建 1 条 pick(FULL)→drop(EMPTY) 任务且不重复；basic 只做运行/接口/返回码检查。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "scenario": {"type": "string", "enum": ["auto", "full_empty_trigger", "basic"], "default": "auto"},
                    "cycles": {"type": "integer", "default": 2, "description": "连续调用 run_once 的轮数"},
                    "config_overrides": {"type": "object", "description": "临时覆盖 config.example.json 的字段（可选）"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_in_environment",
            "description": (
                "登录配置好的 USP 验证环境并校验版本：读取验证环境版本与当前目标 USP 版本比对。"
                "验证环境未配置或登录失败会返回 ok=false；版本不一致会返回 version_match=false 与说明。"
                "生成交付前必须调用并通过（validate_plugin → smoke_test → verify_in_environment → package_plugin → finish），"
                "结果会写入交付报告 verification_env。"
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "package_plugin",
            "description": "在 validate_plugin、smoke_test、verify_in_environment 都通过后打包插件：生成 dist/<id>-<version>.zip 与 dist/delivery_report.json。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "结束任务（必须已完成 validate_plugin、smoke_test、verify_in_environment 且都 ok，并调用过 package_plugin）。summary 用简洁中文说明交付内容、目标版本与验证环境验证结果。",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string", "description": "交付总结（中文）"}},
                "required": ["summary"],
            },
        },
    },
]


def _compact_validation(report: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ok": report.get("ok"),
        "errors": report.get("errors", []),
        "warnings": report.get("warnings", []),
        "checks": [
            {"name": c.get("name"), "ok": c.get("ok"), "detail": (c.get("detail") or "")[:1200]}
            for c in report.get("checks", [])
        ],
    }


def _compact_smoke(report: Dict[str, Any]) -> Dict[str, Any]:
    out = {
        "ok": report.get("ok"),
        "scenario": report.get("scenario"),
        "cycles_requested": report.get("cycles_requested"),
        "checks": report.get("checks", []),
        "tasks_created": report.get("tasks_created", []),
        "requests_summary": report.get("requests_summary", []),
        "errors": report.get("errors", []),
    }
    if report.get("cycle_summaries") is not None:
        out["cycle_summaries"] = report.get("cycle_summaries")
    if report.get("plugin_stderr"):
        out["plugin_stderr_tail"] = report["plugin_stderr"][-1500:]
    if report.get("plugin_stdout"):
        out["plugin_stdout_tail"] = report["plugin_stdout"][-800:]
    return out


class Toolbox:
    def __init__(self, state: RunState, catalog: Optional[Catalog] = None):
        self.state = state
        self.catalog = catalog or Catalog()
        self.skill_version = skill_version()

    # ---------- dispatch ----------
    def dispatch(self, name: str, arguments: Dict[str, Any]) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        handler = getattr(self, f"_tool_{name}", None)
        try:
            if handler is None:
                result: Any = {"ok": False, "error": f"未知工具: {name}"}
            else:
                result = handler(args)
        except Exception as exc:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        payload = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        self.state.tool_events.append({"tool": name, "args": args, "result_chars": len(payload)})
        return _truncate(payload)

    # ---------- individual tools ----------
    def _tool_search_interfaces(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or "")
        module = str(args.get("module") or "").strip() or None
        limit = int(args.get("limit") or 6)
        matches = self.catalog.search(query, limit=max(1, min(limit, 20)), module=module)
        return {
            "ok": True,
            "query": query,
            "module": module,
            "count": len(matches),
            "results": matches,
            "hint": "对候选接口调用 get_interface(id) 查看完整字段/示例/注意事项",
        }

    def _tool_get_interface(self, args: Dict[str, Any]) -> Dict[str, Any]:
        ref = str(args.get("id") or "").strip()
        entry = self.catalog.get(ref)
        if not entry:
            return {
                "ok": False,
                "error": f"接口目录中找不到: {ref}",
                "available_ids": [i["id"] for i in self.catalog.interfaces],
            }
        return {"ok": True, "interface": entry}

    def _tool_read_skill_reference(self, args: Dict[str, Any]) -> Dict[str, Any]:
        name = str(args.get("name") or "")
        text = skill_mod.read_reference(name)
        return {"ok": True, "name": name, "content": text}

    def _tool_scaffold_plugin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        files = self.state.workspace.scaffold(
            plugin_id=str(args.get("plugin_id") or ""),
            name=str(args.get("name") or ""),
            description=str(args.get("description") or ""),
            plugin_type=str(args.get("plugin_type") or "service"),
            skill_version=self.skill_version,
            model=self.state.model,
            template_dir=TEMPLATE_DIR,
            usp_version=self.catalog.usp_version,
            catalog_version=self.catalog.catalog_version,
        )
        self.state.scaffolded = True
        self.state.mark_files_changed()
        return {"ok": True, "files": files, "next": "阅读模板文件，修改 manifest.json / plugin.py / config.example.json / README.md / tests"}

    def _tool_list_files(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "files": self.state.workspace.list_entries()}

    def _tool_read_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = str(args.get("path") or "")
        content = self.state.workspace.read_file(path)
        return {"ok": True, "path": path, "content": content}

    def _tool_write_file(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = str(args.get("path") or "")
        content = args.get("content")
        if not isinstance(content, str):
            return {"ok": False, "error": "content 必须是字符串"}
        n = self.state.workspace.write_file(path, content)
        self.state.mark_files_changed()
        return {
            "ok": True, "path": path, "chars": n,
            "note": "文件已写入；之前的校验/冒烟/打包结果已作废，请重新 validate_plugin → smoke_test → package_plugin",
        }

    def _tool_validate_plugin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.state.workspace.is_scaffolded():
            return {"ok": False, "error": "尚未 scaffold_plugin（工作区无 manifest.json）"}
        report = _validate(self.state.workspace.root, catalog=self.catalog, skill_version=self.skill_version)
        self.state.last_validation = report
        self.state.validation_ok = bool(report.get("ok"))
        if self.state.validation_ok:
            self.state.smoke_ok = False
            self.state.packaged_ok = False
        return _compact_validation(report)

    def _tool_smoke_test(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.state.workspace.is_scaffolded():
            return {"ok": False, "error": "尚未 scaffold_plugin（工作区无 manifest.json）"}
        scenario = str(args.get("scenario") or "auto")
        if scenario not in ("auto", "full_empty_trigger", "basic"):
            return {"ok": False, "error": f"未知 scenario: {scenario}（可选 auto / full_empty_trigger / basic）"}
        cycles = int(args.get("cycles") or 2)
        overrides = args.get("config_overrides") if isinstance(args.get("config_overrides"), dict) else None
        report = run_smoke(
            self.state.workspace.root, cycles=cycles, scenario=scenario,
            config_overrides=overrides, catalog=self.catalog,
        )
        self.state.last_smoke = report
        self.state.smoke_ok = bool(report.get("ok"))
        if self.state.smoke_ok:
            self.state.packaged_ok = False
        return _compact_smoke(report)

    def _tool_verify_in_environment(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.state.workspace.is_scaffolded():
            return {"ok": False, "error": "尚未 scaffold_plugin（工作区无 manifest.json）"}
        report = verify_against_environment(self.catalog.usp_version)
        self.state.last_verification = report
        self.state.verification_ok = bool(report.get("ok"))
        return report

    def _tool_package_plugin(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not self.state.validation_ok:
            return {"ok": False, "error": "尚未通过 validate_plugin（或文件已变更需重新校验），不能打包"}
        if not self.state.smoke_ok:
            return {"ok": False, "error": "尚未通过 smoke_test（或文件已变更需重新冒烟），不能打包"}
        if not self.state.verification_ok:
            return {"ok": False, "error": "尚未通过 verify_in_environment（验证环境验证），不能打包；请先调用 verify_in_environment"}
        report = _package(
            self.state.workspace,
            requirement=self.state.requirement,
            skill_version=self.skill_version,
            model=self.state.model,
            validation=self.state.last_validation or {},
            smoke=self.state.last_smoke or {},
            verification=self.state.last_verification or {},
        )
        self.state.last_package = report
        self.state.packaged_ok = True
        return {
            "ok": True,
            "plugin_id": report["plugin_id"],
            "version": report["version"],
            "package": report["package"],
            "delivery_report": report["delivery_report_path"],
            "files": [f["path"] for f in report["files"]],
        }

    def _tool_finish(self, args: Dict[str, Any]) -> Dict[str, Any]:
        missing = []
        if not self.state.validation_ok:
            missing.append("validate_plugin 未通过")
        if not self.state.smoke_ok:
            missing.append("smoke_test 未通过")
        if not self.state.verification_ok:
            missing.append("verify_in_environment 未通过")
        if not self.state.packaged_ok:
            missing.append("尚未 package_plugin")
        if missing:
            return {
                "ok": False,
                "error": "还不能结束：" + "；".join(missing),
                "next": "请先完成 validate_plugin → smoke_test → verify_in_environment → package_plugin 后再调用 finish",
            }
        summary = str(args.get("summary") or "").strip()
        if not summary:
            return {"ok": False, "error": "finish 需要提供 summary"}
        self.state.finish_summary = summary
        self.state.finished = True
        return {"ok": True, "finished": True, "summary": summary}

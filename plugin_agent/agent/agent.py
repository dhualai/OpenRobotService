"""插件开发 Agent 工具循环。"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from . import skill as skill_mod
from .catalog import Catalog
from .config import RUNS_DIR, skill_version
from .llm import LLMClient
from .tools import TOOL_SPECS, RunState, Toolbox
from .workspace import Workspace


def _build_system_prompt(catalog: Catalog, workspace_root: Path, model: str) -> str:
    skill_text = skill_mod.load_skill_text()
    stats = catalog.stats()
    module_summary = "、".join(f"{m['name']}({m['interfaces']})" for m in stats.get("modules") or []) or "无"
    runtime = f"""

---

## 运行环境信息（由 Agent 运行时注入）

- 当前插件工作区（也是插件目录）：`{workspace_root}`；目录名 = 插件 id（`manifest.json` 的 `id` 必须与目录名一致）。
- 当前 Skill 版本：`{skill_mod.current_version()}`；当前目标 USP 版本目录：`{catalog.usp_version}`（catalog_version `{catalog.catalog_version}`），共 {stats['interfaces']} 个可用接口，分布在 {stats['module_count']} 个模块：{module_summary}（USP 提供 {stats['usp_provides']} 个、客户回调 {stats['customer_provides']} 个；危险接口 {stats['danger_count']} 个；废弃接口 {stats['deprecated_interfaces']} 个）。
- 只能使用当前版本目录中存在的接口（status=removed 的接口不在检索范围内）；优先避免废弃接口，必须使用时按 replaced_by/notes 处理；接口的 since_version/status/notes 是兼容性依据，manifest.usp_compat 记录目标版本与最低兼容版本。
- 可用工具：search_interfaces / get_interface / read_skill_reference / scaffold_plugin / list_files / read_file / write_file / validate_plugin / smoke_test / verify_in_environment / package_plugin / finish。
- 验证环境：Skill 强制要求在 Mock 冒烟后调用 verify_in_environment（登录 USP 验证环境校验版本）；交付报告会记录 verification_env。
- 不要臆造接口路径或字段；接口信息必须来自 search_interfaces / get_interface。发现需求文字与接口目录冲突时，以接口目录为准并写进 README 的假设说明。
- 结束时必须调用 finish 工具；若调用被拒绝，按返回的提示补齐步骤（validate_plugin → smoke_test → package_plugin）。
"""
    return skill_text + runtime


@dataclass
class AgentResult:
    ok: bool
    finished: bool
    summary: str
    steps: int
    out_dir: str
    package: Optional[Dict[str, Any]] = None
    reason: str = ""


class PluginDevAgent:
    def __init__(
        self,
        llm: Optional[LLMClient] = None,
        catalog: Optional[Catalog] = None,
        *,
        max_steps: int = 45,
        verbose: bool = True,
        trace_dir: Optional[Path] = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.llm = llm or LLMClient()
        self.catalog = catalog or Catalog()
        self.max_steps = max_steps
        self.verbose = verbose
        self.trace_dir = Path(trace_dir or RUNS_DIR)
        self.on_event = on_event

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(msg, flush=True)

    def _emit(self, event: Dict[str, Any]) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(event)
        except Exception:  # noqa: BLE001 - 事件回调失败不影响开发流程
            pass

    def _summarize_result(self, name: str, raw: str) -> str:
        try:
            data = json.loads(raw)
        except Exception:
            return raw[:160].replace("\n", " ")
        if not isinstance(data, dict):
            return str(data)[:160]
        if data.get("ok") is False:
            return "失败: " + str(data.get("error") or "")[:200]
        if name == "search_interfaces":
            ids = [r.get("id") for r in data.get("results", [])]
            return f"命中 {len(ids)} 个: {ids}"
        if name == "get_interface":
            itf = data.get("interface") or {}
            return f"{itf.get('id')} {itf.get('method')} {itf.get('path')}"
        if name == "validate_plugin":
            return f"ok={data.get('ok')} errors={len(data.get('errors') or [])}"
        if name == "smoke_test":
            return f"ok={data.get('ok')} tasks_created={len(data.get('tasks_created') or [])}"
        if name == "package_plugin":
            return f"package={data.get('package', {}).get('filename')}"
        if name == "finish":
            return f"finished={data.get('finished')}"
        if name == "write_file":
            return f"{data.get('path')} ({data.get('chars')} chars)"
        if name == "read_file":
            return f"{data.get('path')} ({len(data.get('content') or '')} chars)"
        return json.dumps(data, ensure_ascii=False)[:160]

    def run(self, requirement: str, out_dir: str | Path) -> AgentResult:
        out_dir_path = Path(out_dir).resolve()
        workspace = Workspace(out_dir_path)
        state = RunState(requirement=requirement, workspace=workspace, model=self.llm.model)
        toolbox = Toolbox(state, catalog=self.catalog)

        system_prompt = _build_system_prompt(self.catalog, out_dir_path, self.llm.model)
        user_msg = f"""## 本次需求

{requirement}

请按 Skill 的强制工作流完成插件开发：查接口 → scaffold_plugin → 写代码/配置/测试 → validate_plugin → smoke_test → package_plugin → finish。
注意：插件 id 必须等于目录名 `{out_dir_path.name}`。"""

        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ]
        trace: List[Dict[str, Any]] = []
        started = time.time()
        steps_used = 0

        for step in range(1, self.max_steps + 1):
            steps_used = step
            self._log(f"\n[step {step}/{self.max_steps}] 调用 LLM ({self.llm.model}) ...")
            response = self.llm.chat(messages, TOOL_SPECS)
            content = (response.get("content") or "").strip()
            tool_calls = response.get("tool_calls") or []
            if content:
                self._log(f"  LLM: {content[:240].replace(chr(10), ' ')}")
                self._emit({"type": "llm", "step": step, "content": content[:300]})

            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": response.get("content") or ""}
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            messages.append(assistant_msg)
            trace.append({
                "step": step,
                "content": content[:800],
                "tool_calls": [
                    {"name": tc.get("function", {}).get("name"),
                     "arguments": (tc.get("function", {}).get("arguments") or "")[:500]}
                    for tc in tool_calls
                ],
            })

            if not tool_calls:
                nudge = "请继续调用工具推进任务（按 Skill 工作流）；全部完成后调用 finish。不要只输出文本。"
                messages.append({"role": "user", "content": nudge})
                continue

            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                raw_args = fn.get("arguments") or "{}"
                args: Dict[str, Any] = {}
                try:
                    args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
                    if not isinstance(args, dict):
                        raise ValueError("arguments 必须是 JSON 对象")
                except Exception as exc:  # noqa: BLE001
                    args = {}
                    result = json.dumps({"ok": False, "error": f"工具参数不是合法 JSON: {exc}"}, ensure_ascii=False)
                else:
                    result = toolbox.dispatch(name, args)
                brief = self._summarize_result(name, result)
                self._log(f"  -> {name}({_short_args(args)}) : {brief}")
                self._emit({"type": "tool", "step": step, "name": name, "brief": brief[:300]})
                if trace:
                    trace[-1].setdefault("results", []).append({"name": name, "brief": brief[:400]})
                messages.append({"role": "tool", "tool_call_id": tc.get("id"), "content": result})

            if state.finished:
                break
            # 防止同一轮多个 finish 之后继续调用
            if len(messages) > 120:
                # 历史裁剪：保留 system + 最近 80 条（尽量不破坏 tool 配对）
                messages = [messages[0]] + messages[-80:]
                # 确保不以孤立 tool 消息开头
                while len(messages) > 1 and messages[1].get("role") == "tool":
                    messages.pop(1)

        elapsed = round(time.time() - started, 1)
        package = state.last_package or {}
        result = AgentResult(
            ok=state.finished,
            finished=state.finished,
            summary=state.finish_summary,
            steps=steps_used,
            out_dir=str(out_dir_path),
            package=package or None,
            reason="" if state.finished else (
                "步数用尽仍未 finish" if steps_used >= self.max_steps else "未完成 finish"
            ),
        )
        self._save_trace(requirement, result, trace, elapsed, state)
        self._emit({"type": "done", "ok": result.ok, "steps": result.steps,
                    "elapsed": elapsed, "summary": result.summary[:500]})
        return result

    def _save_trace(self, requirement: str, result: AgentResult, trace: List[Dict[str, Any]],
                    elapsed: float, state: RunState) -> None:
        try:
            self.trace_dir.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            slug = Path(result.out_dir).name
            path = self.trace_dir / f"{slug}_{ts}.json"
            payload = {
                "requirement": requirement,
                "out_dir": result.out_dir,
                "model": self.llm.model,
                "skill_version": skill_version(),
                "usp_version": self.catalog.usp_version,
                "catalog_version": self.catalog.catalog_version,
                "ok": result.ok,
                "finished": result.finished,
                "summary": result.summary,
                "steps": result.steps,
                "elapsed_seconds": elapsed,
                "validation_ok": state.validation_ok,
                "smoke_ok": state.smoke_ok,
                "package": (result.package or {}).get("package"),
                "trace": trace,
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self._log(f"\n[agent] trace 已保存: {path}")
        except Exception as exc:  # noqa: BLE001
            self._log(f"[agent] trace 保存失败: {exc}")


def _short_args(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    items = []
    for k, v in args.items():
        s = str(v).replace("\n", " ")
        if len(s) > 60:
            s = s[:57] + "..."
        items.append(f"{k}={s!r}")
    return ", ".join(items)

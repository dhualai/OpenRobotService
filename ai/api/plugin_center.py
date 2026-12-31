"""USP 插件中心 demo API（在线插件开发 / 插件目录 / 开发任务 / 产物下载）。

基于仓库根的 plugin_agent（按 USP 版本/模块组织的接口目录 · Skill 0.4.0 · PluginTemplate · Mock USP 冒烟）真实调用 LLM
执行「规格生成 → 确认开发（工具环写代码/校验/冒烟/打包）→ 下载产物」。任务状态在本进程内存 + 临时目录，
供 /plugins 演示页轮询。
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ai.core.logging import get_logger

logger = get_logger()

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_PLUGIN_ROOT = _REPO_ROOT / "ai" / "plugin_agent"
if _PLUGIN_ROOT.is_dir():
    from ai.plugin_agent.agent.agent import PluginDevAgent
    from ai.plugin_agent.agent.catalog import Catalog
    from ai.plugin_agent.agent.catalog_store import list_versions, load_snapshot, version_key
    from ai.plugin_agent.agent.llm import LLMClient
    from ai.plugin_agent.agent.verification import default_target_version, load_verify_env_config
else:
    _PLUGIN_ROOT = _REPO_ROOT / "plugin_agent"
    from plugin_agent.agent.agent import PluginDevAgent
    from plugin_agent.agent.catalog import Catalog
    from plugin_agent.agent.catalog_store import list_versions, load_snapshot, version_key
    from plugin_agent.agent.llm import LLMClient
    from plugin_agent.agent.verification import default_target_version, load_verify_env_config

PLUGIN_CENTER_PERMISSION = "frontend:admin:plugin-center:show"
PLUGIN_CENTER_SUPERUSERS = {"胡健楠", "风味茄子"}


def _require_plugin_center_user(request: Request) -> Dict[str, Any]:
    """校验登录态 + USP 插件中心内部权限（admin / 权限码 / 智能规划研究院部门 / 超管名单）。

    nginx 把 /api/ai/* 直接转发到 AI 服务、没有网关鉴权，所以这里必须自己校验 Bearer JWT；
    /develop 会触发 LLM 生成代码 + 写文件 + 执行 pytest/打包，未鉴权等于开放远程任务执行与刷 LLM。
    """
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(status_code=401, detail="未登录或缺少令牌")
    try:
        from app.core.security import decode_token  # 惰性：与 ai.api.router 同源验签
        payload = decode_token(token)
    except Exception as exc:  # noqa: BLE001
        logger.error(f"[plugin-center] decode_token 失败: {exc}")
        raise HTTPException(status_code=503, detail="鉴权服务暂不可用") from exc
    if not payload:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    username = (payload.get("sub") or "").strip()
    if not username:
        raise HTTPException(status_code=401, detail="无效的登录令牌")
    try:
        from app.core.database import get_user_with_roles
        user = get_user_with_roles(username) or {}
    except Exception as exc:  # noqa: BLE001
        logger.error(f"[plugin-center] 读取用户权限失败: {exc}")
        raise HTTPException(status_code=503, detail="权限校验服务暂不可用") from exc
    if not user:
        raise HTTPException(status_code=403, detail="无 USP 插件中心权限")
    perms = set(user.get("permissions") or [])
    names = {
        str(user.get("name") or "").strip(),
        str(user.get("username") or "").strip(),
        username,
    }
    if not (
        "admin" in perms
        or PLUGIN_CENTER_PERMISSION in perms
        or bool(names & PLUGIN_CENTER_SUPERUSERS)
    ):
        raise HTTPException(status_code=403, detail="仅部门内部成员可使用 USP 插件中心")
    return {
        "username": str(user.get("username") or username),
        "name": str(user.get("name") or ""),
        "is_admin": "admin" in perms,
    }


def _audit(actor: Dict[str, Any], action: str, **fields: Any) -> None:
    """USP 插件中心 demo 调用审计（谁、何时、做了什么；requirement 只记摘要）。"""
    extra = " ".join(f"{k}={str(v)[:120]!r}" for k, v in fields.items())
    logger.info(f"[plugin-center][audit] user={actor.get('username')} action={action} {extra}".strip())


router = APIRouter(
    prefix="/api/ai/plugin-center",
    tags=["插件中心 demo"],
    dependencies=[Depends(_require_plugin_center_user)],
)

DEMO_ROOT = Path(
    os.getenv("PLUGIN_CENTER_DEMO_DIR")
    or (Path(tempfile.gettempdir()) / "openrobot_plugin_center_demo")
)
DEMO_ROOT.mkdir(parents=True, exist_ok=True)
_CATALOG_PATH = _PLUGIN_ROOT / "demo_catalog.json"
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")

_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_MAX_CONCURRENT_JOBS = 2
_ACTIVE_JOBS = 0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slugify(text: str, fallback: str) -> str:
    raw = (text or "").strip().lower()
    raw = _SLUG_RE.sub("-", raw).strip("-_")
    if not raw or not re.match(r"^[a-z0-9]", raw):
        raw = fallback
    raw = raw[:40].strip("-_")
    if len(raw) < 3:
        raw = f"{fallback}-{(text or 'plugin')[:0]}".strip("-")
    if not re.match(r"^[a-z0-9][a-z0-9_-]{2,39}$", raw):
        raw = fallback
    return raw


def _extract_json_object(text: str) -> Optional[dict]:
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        data = json.loads(s)
        return data if isinstance(data, dict) else None
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(s[start:end + 1])
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None


def _interface_brief(catalog: Catalog) -> List[Dict[str, Any]]:
    return [
        {
            "id": it["id"],
            "name": it["name"],
            "method": it["method"],
            "path": it.get("path"),
            "summary": it.get("summary", ""),
            "source_doc": it.get("source_doc"),
            "danger": bool(it.get("danger")),
        }
        for it in catalog.interfaces
    ]


def _default_usp_version() -> str:
    return default_target_version()


def _catalog_or_400(version: Optional[str] = None) -> Catalog:
    target = (version or "").strip() or _default_usp_version()
    try:
        return Catalog(version=target)
    except Exception as exc:  # noqa: BLE001
        available = ", ".join(list_versions(Catalog().versions_dir)) or "无"
        raise HTTPException(status_code=400, detail=f"USP 版本接口目录不存在: {target}（可用版本: {available}）") from exc


def _fallback_spec(requirement: str, catalog: Catalog) -> Dict[str, Any]:
    hits = catalog.search(requirement, limit=3)
    ids = [h["id"] for h in hits] or ([catalog.interfaces[0]["id"]] if catalog.interfaces else [])
    return {
        "plugin_id": _slugify("", f"plugin-demo-{uuid.uuid4().hex[:6]}"),
        "name": (requirement.strip().splitlines()[0][:24] or "演示插件"),
        "summary": requirement.strip()[:120],
        "interfaces": ids,
        "usp_version": catalog.usp_version,
        "catalog_version": catalog.catalog_version,
        "config_items": ["usp_base_url", "轮询间隔（秒）", "业务相关参数"],
        "idempotency": "查询在途状态/复用业务单号幂等，避免重复创建",
        "acceptance": "连续两轮状态不变时幂等运行，且只调用当前版本目录中登记的接口",
        "assumptions": "按当前 USP 版本接口目录中登记的接口与字段实现；现场未明确的参数全部放配置",
        "llm_used": False,
    }


def build_spec(requirement: str, catalog: Optional[Catalog] = None) -> Dict[str, Any]:
    """用 LLM + 当前 USP 版本目录生成《需求规格卡》（LLM 不可用时退化为目录检索）。"""
    catalog = catalog or Catalog()
    hits = catalog.search(requirement, limit=12)
    candidate = [catalog.by_id[h["id"]] for h in hits if h.get("id") in catalog.by_id]
    if not candidate:
        candidate = list(catalog.interfaces[:20])
    catalog_lines = "\n".join(
        f"- {it['id']} | {it.get('module', '')} | {it['name']} | {it.get('method')} {it.get('path') or '(客户提供)'} | {it.get('summary', '')}"
        for it in candidate
    )
    system_prompt = (
        f"你是 USP 插件开发 Agent 的需求分析助手。当前目标 USP 版本为 {catalog.usp_version}（接口目录版本 {catalog.catalog_version}）。"
        "根据用户需求和下面检索出的候选接口，输出一个 JSON 对象，不要输出任何解释或 markdown 代码块。\n"
        "JSON 字段：\n"
        '- "plugin_id": 小写字母/数字/-/_，3-40 位，以字母或数字开头（例如 door-offline-monitor）\n'
        '- "name": 中文插件名（不超过 20 字）\n'
        '- "summary": 一句话需求说明\n'
        '- "interfaces": 数组，从候选接口中选择 1-5 个最相关的接口 id（必须存在于候选中）\n'
        '- "config_items": 字符串数组，列出可配置项（3-5 项）\n'
        '- "idempotency": 幂等/去重策略（一句话）\n'
        '- "acceptance": 验收场景（一句话）\n'
        '- "assumptions": 假设与边界（一句话）\n'
        "约束：只使用候选中存在的接口 id；优先选择最直接的接口并避免危险/废弃接口。\n\n"
        f"候选接口：\n{catalog_lines}"
    )
    spec: Dict[str, Any]
    try:
        llm = LLMClient()
        resp = llm.chat(
            [{"role": "system", "content": system_prompt},
             {"role": "user", "content": requirement}],
            temperature=0.1,
            max_tokens=1200,
        )
        data = _extract_json_object(resp.get("content") or "")
        if not data:
            raise ValueError("LLM 未返回合法 JSON")
        if_ids = [str(x) for x in (data.get("interfaces") or []) if isinstance(x, str)]
        valid_ids = [x for x in if_ids if x in catalog.by_id][:5]
        if not valid_ids:
            valid_ids = [h["id"] for h in catalog.search(requirement, limit=3)] or ([catalog.interfaces[0]["id"]] if catalog.interfaces else [])
        spec = {
            "plugin_id": _slugify(str(data.get("plugin_id") or ""), f"plugin-demo-{uuid.uuid4().hex[:6]}"),
            "name": str(data.get("name") or requirement.strip()[:16] or "演示插件")[:30],
            "summary": str(data.get("summary") or requirement.strip())[:200],
            "interfaces": valid_ids,
            "usp_version": catalog.usp_version,
            "catalog_version": catalog.catalog_version,
            "config_items": [str(x)[:60] for x in (data.get("config_items") or [])][:6] or ["usp_base_url", "轮询间隔（秒）"],
            "idempotency": str(data.get("idempotency") or "查询在途状态去重，避免重复创建")[:160],
            "acceptance": str(data.get("acceptance") or "连续两轮状态不变时幂等运行")[:160],
            "assumptions": str(data.get("assumptions") or "现场未明确的参数全部放配置")[:160],
            "llm_used": True,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[plugin-center] 规格生成 LLM 失败，退化为目录检索: {exc}")
        spec = _fallback_spec(requirement, catalog)
    spec["interface_details"] = [
        {
            "id": i, "name": catalog.by_id[i]["name"], "module": catalog.by_id[i].get("module"),
            "method": catalog.by_id[i]["method"], "path": catalog.by_id[i].get("path"),
            "summary": catalog.by_id[i].get("summary", ""),
            "source_doc": catalog.by_id[i].get("source_doc"),
            "since_version": catalog.by_id[i].get("since_version"),
            "status": catalog.by_id[i].get("status"),
        }
        for i in spec["interfaces"] if i in catalog.by_id
    ]
    return spec


def _append_event(job_id: str, event: Dict[str, Any]) -> None:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return
        ev = {"ts": time.time(), **event}
        job["events"].append(ev)
        job["updated_at"] = _now_iso()


def _run_job(job_id: str, requirement: str, spec: Dict[str, Any], plugin_id: str,
             plugin_dir: Path, job_dir: Path, usp_version: str) -> None:
    global _ACTIVE_JOBS
    try:
        spec_for_agent = {k: v for k, v in spec.items() if k not in ("interface_details", "llm_used")}
        prompt = (
            f"{requirement}\n\n"
            "## 已确认的需求规格（必须遵守）\n"
            f"{json.dumps(spec_for_agent, ensure_ascii=False, indent=2)}\n\n"
            f"## 目标 USP 版本\n{usp_version}\n\n"
            f"插件 id 必须使用 `{plugin_id}`（等于目录名）。"
        )

        def on_event(ev: Dict[str, Any]) -> None:
            _append_event(job_id, ev)

        _append_event(job_id, {"type": "status", "text": "已创建开发任务，启动插件开发 Agent…"})
        llm = LLMClient()
        max_steps = int(os.getenv("PLUGIN_CENTER_DEMO_MAX_STEPS", "45"))
        catalog = Catalog(version=usp_version)
        agent = PluginDevAgent(
            llm=llm,
            catalog=catalog,
            max_steps=max_steps,
            verbose=False,
            trace_dir=job_dir / "runs",
            on_event=on_event,
        )
        result = agent.run(prompt, plugin_dir)
        if not result.ok:
            raise RuntimeError(result.reason or "Agent 未完成开发（未调用 finish）")

        report_path = plugin_dir / "dist" / "delivery_report.json"
        report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
        pkg = report.get("package") or {}
        zip_path = plugin_dir / pkg.get("path", "") if pkg.get("path") else None
        if zip_path is None or not zip_path.is_file():
            zip_candidates = list((plugin_dir / "dist").glob("*.zip"))
            zip_path = zip_candidates[0] if zip_candidates else None

        payload = {
            "plugin_id": report.get("plugin_id") or plugin_id,
            "name": report.get("name") or spec.get("name"),
            "version": report.get("version") or "0.1.0",
            "summary": result.summary,
            "usp_version": report.get("usp_version") or usp_version,
            "verification_env": report.get("verification_env") or {},
            "interfaces": report.get("interfaces") or [],
            "package": {
                "filename": pkg.get("filename") or (zip_path.name if zip_path else None),
                "bytes": pkg.get("bytes") or (zip_path.stat().st_size if zip_path else 0),
                "sha256": pkg.get("sha256"),
            },
            "validation": {
                "ok": bool((report.get("validation") or {}).get("ok")),
                "checks": (report.get("validation") or {}).get("checks", []),
                "errors": (report.get("validation") or {}).get("errors", []),
            },
            "smoke": {
                "ok": bool((report.get("smoke") or {}).get("ok")),
                "checks": (report.get("smoke") or {}).get("checks", []),
                "tasks_created": (report.get("smoke") or {}).get("tasks_created", []),
            },
            "files": [f.get("path") for f in report.get("files", [])],
            "skill_version": report.get("skill_version"),
            "model": llm.model,
            "steps": result.steps,
        }
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = "succeeded"
                job["result"] = payload
                job["updated_at"] = _now_iso()
        _append_event(job_id, {"type": "status", "text": "开发完成，产物已打包"})
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"[plugin-center] job {job_id} failed: {exc}")
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job:
                job["status"] = "failed"
                job["error"] = f"{type(exc).__name__}: {exc}"
                job["updated_at"] = _now_iso()
        _append_event(job_id, {"type": "status", "text": f"开发失败：{exc}"})
    finally:
        with _JOBS_LOCK:
            _ACTIVE_JOBS = max(0, _ACTIVE_JOBS - 1)


class SpecRequest(BaseModel):
    requirement: str = Field(..., min_length=4, max_length=4000)
    usp_version: Optional[str] = Field(None, description="目标 USP 版本（默认取验证环境版本）")


class DevelopRequest(BaseModel):
    requirement: str = Field(..., min_length=4, max_length=4000)
    spec: Optional[Dict[str, Any]] = None
    usp_version: Optional[str] = Field(None, description="目标 USP 版本（默认取规格或验证环境版本）")


@router.get("/versions")
def get_versions() -> Dict[str, Any]:
    """可选 USP 版本目录 + 验证环境信息（默认版本 = 验证环境版本）。"""
    cfg = load_verify_env_config()
    versions_dir = Catalog().versions_dir
    default_version = _default_usp_version()
    items: List[Dict[str, Any]] = []
    for version in list_versions(versions_dir):
        try:
            snapshot = load_snapshot(versions_dir, version)
        except Exception:  # noqa: BLE001
            snapshot = {}
        interfaces = [i for i in (snapshot.get("interfaces") or []) if i.get("status") != "removed"]
        modules = snapshot.get("modules") or []
        items.append({
            "version": version,
            "label": (
                "验证环境版本" if version == cfg.usp_version
                else ("示例 / 回归版本" if version == "2.11.2" else "可选版本")
            ),
            "is_verification_env": version == cfg.usp_version,
            "is_default": version == default_version,
            "interfaces": len(interfaces),
            "modules": modules,
            "note": snapshot.get("note") or "",
        })
    items.sort(key=lambda x: version_key(x["version"]), reverse=True)
    return {
        "items": items,
        "default_version": default_version,
        "verification_env": {
            **cfg.public_dict(),
            "configured": cfg.configured,
        },
    }


@router.get("/catalog")
def get_catalog() -> Dict[str, Any]:
    """插件中心目录：使用现有示例插件目录（UspPlugins 5 个参考插件）。"""
    try:
        items = json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            items = []
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[plugin-center] 读取插件目录失败: {exc}")
        items = []
    return {"items": items, "source": "UspPlugins 示例插件目录（内置）"}


@router.post("/spec")
def create_spec(req: SpecRequest, actor: Dict[str, Any] = Depends(_require_plugin_center_user)) -> Dict[str, Any]:
    """分析需求并生成《需求规格卡》（真实调用 LLM + 指定 USP 版本接口目录）。"""
    requirement = req.requirement.strip()
    catalog = _catalog_or_400(req.usp_version)
    spec = build_spec(requirement, catalog=catalog)
    _audit(actor, "spec", requirement=requirement[:80], plugin_id=spec.get("plugin_id"),
           usp_version=catalog.usp_version, llm_used=spec.get("llm_used"))
    return {"ok": True, "spec": spec}


@router.post("/develop")
def start_develop(req: DevelopRequest, actor: Dict[str, Any] = Depends(_require_plugin_center_user)) -> Dict[str, Any]:
    """确认规格后启动真实插件开发 Agent（后台线程执行，返回 job_id 供轮询）。"""
    global _ACTIVE_JOBS
    requirement = req.requirement.strip()
    requested_version = req.usp_version or (
        req.spec.get("usp_version") if isinstance(req.spec, dict) and req.spec else None
    )
    catalog = _catalog_or_400(requested_version)
    if isinstance(req.spec, dict) and req.spec.get("plugin_id"):
        spec = dict(req.spec)
    else:
        spec = build_spec(requirement, catalog=catalog)
    spec["usp_version"] = catalog.usp_version
    plugin_id = _slugify(str(spec.get("plugin_id") or ""), f"plugin-demo-{uuid.uuid4().hex[:6]}")
    # 避免同 id 目录冲突：job 独立子目录，plugin_id 仍保持与 manifest 一致的固定值
    job_id = uuid.uuid4().hex[:10]
    job_dir = DEMO_ROOT / job_id
    plugin_dir = job_dir / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)

    with _JOBS_LOCK:
        if _ACTIVE_JOBS >= _MAX_CONCURRENT_JOBS:
            raise HTTPException(status_code=429, detail="当前已有开发任务在运行，请稍后再试")
        _ACTIVE_JOBS += 1
        _JOBS[job_id] = {
            "id": job_id,
            "status": "running",
            "requirement": requirement,
            "spec": spec,
            "plugin_id": plugin_id,
            "usp_version": catalog.usp_version,
            "created_by": actor.get("username"),
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "events": [{"ts": time.time(), "type": "status", "text": "任务已创建"}],
            "error": None,
            "result": None,
        }
    _audit(actor, "develop", requirement=requirement[:80], plugin_id=plugin_id,
           usp_version=catalog.usp_version, job_id=job_id)
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, requirement, spec, plugin_id, plugin_dir, job_dir, catalog.usp_version),
        daemon=True,
    )
    thread.start()
    return {"ok": True, "job_id": job_id, "plugin_id": plugin_id, "status": "running"}


def _example_summaries() -> List[Dict[str, Any]]:
    """把 plugin_agent/examples 下已跑通的示例插件作为「我的插件」内置示例返回。"""
    out: List[Dict[str, Any]] = []
    examples_dir = _PLUGIN_ROOT / "examples"
    if not examples_dir.is_dir():
        return out
    for report_path in sorted(examples_dir.glob("*/dist/delivery_report.json")):
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        plugin_id = report.get("plugin_id") or report_path.parent.parent.name
        zip_path = report_path.parent / ((report.get("package") or {}).get("filename") or f"{plugin_id}.zip")
        if not zip_path.is_file():
            zips = list(report_path.parent.glob("*.zip"))
            zip_path = zips[0] if zips else None
        out.append({
            "id": f"example-{plugin_id}",
            "status": "succeeded",
            "requirement": report.get("requirement") or "",
            "plugin_id": plugin_id,
            "name": report.get("name"),
            "version": report.get("version"),
            "usp_version": report.get("usp_version"),
            "created_at": report.get("generated_at") or "",
            "updated_at": report.get("generated_at") or "",
            "error": None,
            "package": {
                "filename": zip_path.name if zip_path else None,
                "bytes": zip_path.stat().st_size if zip_path else 0,
                "sha256": (report.get("package") or {}).get("sha256"),
            },
            "example": True,
        })
    return out


@router.get("/jobs")
def list_jobs() -> Dict[str, Any]:
    with _JOBS_LOCK:
        jobs = [
            {
                "id": j["id"],
                "status": j["status"],
                "requirement": j["requirement"][:120],
                "plugin_id": (j.get("result") or {}).get("plugin_id") or j.get("plugin_id"),
                "name": (j.get("result") or {}).get("name") or (j.get("spec") or {}).get("name"),
                "version": (j.get("result") or {}).get("version"),
                "usp_version": (j.get("result") or {}).get("usp_version") or j.get("usp_version"),
                "created_at": j["created_at"],
                "updated_at": j["updated_at"],
                "error": j.get("error"),
                "package": (j.get("result") or {}).get("package"),
            }
            for j in sorted(_JOBS.values(), key=lambda x: x["created_at"], reverse=True)
        ]
    return {"items": jobs + _example_summaries()}


@router.get("/jobs/{job_id}")
def get_job(job_id: str) -> Dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="任务不存在或已过期")
        return json.loads(json.dumps(job, ensure_ascii=False, default=str))


def _job_dir(job_id: str) -> Path:
    return DEMO_ROOT / job_id


@router.get("/jobs/{job_id}/package")
def download_package(job_id: str, actor: Dict[str, Any] = Depends(_require_plugin_center_user)):
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    if job.get("status") != "succeeded":
        raise HTTPException(status_code=409, detail="插件尚未开发完成")
    result = job.get("result") or {}
    filename = (result.get("package") or {}).get("filename") or ""
    job_dir = _job_dir(job_id)
    candidates = list(job_dir.rglob("*.zip")) if job_dir.exists() else []
    target = next((p for p in candidates if p.name == filename), candidates[0] if candidates else None)
    if target is None or not target.is_file():
        raise HTTPException(status_code=404, detail="插件包不存在")
    _audit(actor, "download_package", job_id=job_id, filename=target.name)
    return FileResponse(path=str(target), media_type="application/zip", filename=target.name)


@router.get("/jobs/{job_id}/report")
def get_report(job_id: str, actor: Dict[str, Any] = Depends(_require_plugin_center_user)) -> Dict[str, Any]:
    job_dir = _job_dir(job_id)
    reports = list(job_dir.rglob("delivery_report.json")) if job_dir.exists() else []
    if not reports:
        raise HTTPException(status_code=404, detail="交付报告不存在")
    return json.loads(reports[0].read_text(encoding="utf-8"))

@router.get("/examples/{plugin_id}/package")
def download_example_package(plugin_id: str, actor: Dict[str, Any] = Depends(_require_plugin_center_user)):
    """下载 plugin_agent/examples 下示例插件的 zip 交付包。"""
    examples_dir = _PLUGIN_ROOT / "examples"
    target = None
    if examples_dir.is_dir():
        for d in examples_dir.iterdir():
            dist = d / "dist"
            if not dist.is_dir():
                continue
            if d.name == plugin_id:
                zips = list(dist.glob("*.zip"))
                if zips:
                    target = zips[0]
                    break
            manifest = d / "manifest.json"
            if manifest.is_file():
                try:
                    if json.loads(manifest.read_text(encoding="utf-8")).get("id") == plugin_id:
                        zips = list(dist.glob("*.zip"))
                        if zips:
                            target = zips[0]
                            break
                except Exception:  # noqa: BLE001
                    pass
    if target is None or not target.is_file():
        raise HTTPException(status_code=404, detail="示例插件包不存在")
    _audit(actor, "download_example_package", plugin_id=plugin_id, filename=target.name)
    return FileResponse(path=str(target), media_type="application/zip", filename=target.name)

"""插件校验：目录结构 / manifest / 接口目录一致性 / 危险接口红线 / 语法 / pytest。"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .catalog import Catalog, _normalize_path
from .catalog_store import compare_versions, parse_version
from .config import skill_version as current_skill_version
from .workspace import PLUGIN_ID_RE

REQUIRED_FILES = ["manifest.json", "plugin.py", "usp_client.py", "config.example.json", "README.md"]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+([\-+][0-9A-Za-z.\-]+)?$")
DB_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+(pymysql|MySQLdb|mysql|sqlalchemy|psycopg2?|sqlite3)\b", re.M)


def _interface_path_literal_re(catalog: Catalog) -> re.Pattern:
    """按当前目录里出现的路径一级前缀动态扫描接口字面量（适配任意内部模块路径）。"""
    prefixes = catalog.path_prefixes()
    if not prefixes:
        return re.compile(r"(?!)")
    alt = "|".join(re.escape(p) for p in prefixes)
    return re.compile(rf"""['"](/(?:{alt})/[^'"\s]*)['"]""", re.IGNORECASE)


def validate_plugin(
    plugin_dir: str | Path,
    *,
    catalog: Optional[Catalog] = None,
    skill_version: Optional[str] = None,
    run_tests: bool = True,
    pytest_timeout: float = 120.0,
) -> Dict[str, Any]:
    plugin_dir = Path(plugin_dir).resolve()
    catalog = catalog or Catalog()
    skill_version = skill_version or current_skill_version()

    checks: List[Dict[str, Any]] = []
    errors: List[str] = []
    warnings: List[str] = []

    def fail(name: str, msg: str) -> None:
        checks.append({"name": name, "ok": False, "detail": msg})
        errors.append(msg)

    def ok(name: str, msg: str = "") -> None:
        checks.append({"name": name, "ok": True, "detail": msg})

    report: Dict[str, Any] = {
        "ok": False, "errors": errors, "warnings": warnings, "checks": checks, "manifest": None,
        "catalog": {
            "usp_version": catalog.usp_version,
            "catalog_version": catalog.catalog_version,
            "modules": catalog.module_names(),
        },
    }

    # ---------- 1. 目录结构 ----------
    if not plugin_dir.exists() or not plugin_dir.is_dir():
        fail("structure", f"插件目录不存在: {plugin_dir}")
        return report
    missing = [f for f in REQUIRED_FILES if not (plugin_dir / f).is_file()]
    if missing:
        fail("structure", f"缺少必需文件: {', '.join(missing)}")
    test_files = sorted((plugin_dir / "tests").glob("test_*.py")) if (plugin_dir / "tests").is_dir() else []
    if not test_files:
        fail("structure", "缺少 tests/test_*.py（至少 1 个测试文件）")
    if not missing and test_files:
        ok("structure", "目录结构完整")

    # ---------- 2. manifest ----------
    manifest: Optional[Dict[str, Any]] = None
    manifest_path = plugin_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("manifest.json 必须是 JSON 对象")
        except Exception as exc:  # noqa: BLE001
            fail("manifest_json", f"manifest.json 解析失败: {exc}")
            manifest = None
    else:
        fail("manifest_json", "缺少 manifest.json")

    if manifest is not None:
        report["manifest"] = manifest
        m_errs: List[str] = []
        m_warns: List[str] = []

        pid = manifest.get("id")
        if not isinstance(pid, str) or not PLUGIN_ID_RE.match(pid):
            m_errs.append("manifest.id 非法（小写字母/数字/-/_，3-40 位）")
        elif pid != plugin_dir.name:
            m_errs.append(f"manifest.id({pid}) 必须与插件目录名({plugin_dir.name})一致")
        if not manifest.get("name"):
            m_errs.append("manifest.name 必填")
        if not isinstance(manifest.get("version"), str) or not SEMVER_RE.match(manifest["version"]):
            m_errs.append("manifest.version 必须是 x.y.z 形式")
        if manifest.get("type") not in ("service", "hook"):
            m_errs.append("manifest.type 目前仅支持 service / hook")
        elif manifest.get("type") == "service" and manifest.get("entry") != "plugin:run_once":
            m_errs.append("service 插件 manifest.entry 必须为 plugin:run_once")
        if not manifest.get("description"):
            m_errs.append("manifest.description 必填")

        compat = manifest.get("usp_compat")
        if not isinstance(compat, dict):
            m_errs.append("manifest.usp_compat 必须是对象")
            compat = {}
        else:
            usp_v = compat.get("usp_version")
            if not isinstance(usp_v, str) or not usp_v.strip():
                m_errs.append("manifest.usp_compat.usp_version 必填（如 2.11.2）")
            else:
                try:
                    parse_version(usp_v)
                    if catalog.usp_version and compare_versions(usp_v, catalog.usp_version) > 0:
                        m_errs.append(
                            f"manifest.usp_compat.usp_version({usp_v}) 不能高于目标 USP 目录版本({catalog.usp_version})"
                        )
                except ValueError as exc:
                    m_errs.append(f"manifest.usp_compat.usp_version 非法: {exc}")
            min_v = compat.get("min_usp_version")
            if not isinstance(min_v, str) or not min_v.strip():
                m_errs.append("manifest.usp_compat.min_usp_version 必填（插件最低兼容的 USP 版本）")
            else:
                try:
                    parse_version(min_v)
                    if catalog.usp_version and compare_versions(min_v, catalog.usp_version) > 0:
                        m_errs.append(
                            f"manifest.usp_compat.min_usp_version({min_v}) 高于目标 USP 目录版本({catalog.usp_version})"
                        )
                except ValueError as exc:
                    m_errs.append(f"manifest.usp_compat.min_usp_version 非法: {exc}")
            cat_v = compat.get("catalog_version")
            if not isinstance(cat_v, str) or not cat_v.strip():
                m_errs.append("manifest.usp_compat.catalog_version 必填（接口目录 schema 版本）")
            elif catalog.catalog_version and cat_v != catalog.catalog_version:
                m_warns.append(
                    f"manifest.usp_compat.catalog_version={cat_v!r} 与当前目录 {catalog.catalog_version!r} 不一致"
                )

        gen = manifest.get("generated_by")
        if not isinstance(gen, dict):
            m_errs.append("manifest.generated_by 必填")
        else:
            if gen.get("skill_version") != skill_version:
                m_errs.append(
                    f"manifest.generated_by.skill_version 应为当前 Skill 版本 {skill_version}，实际 {gen.get('skill_version')!r}"
                )
            if not gen.get("agent"):
                m_errs.append("manifest.generated_by.agent 必填")
            if not gen.get("model") or gen.get("model") == "unknown":
                m_warns.append("manifest.generated_by.model 未记录实际模型")

        if not isinstance(manifest.get("config_schema"), dict):
            m_errs.append("manifest.config_schema 必须是 JSON Schema 对象")
        if not isinstance(manifest.get("permissions"), list) or not manifest.get("permissions"):
            m_errs.append("manifest.permissions 必须是非空数组")

        ack_danger = bool(manifest.get("acknowledged_danger", False))
        declared_ids: set[str] = set()
        interfaces = manifest.get("interfaces")
        if not isinstance(interfaces, list) or not interfaces:
            m_errs.append("manifest.interfaces 必须是非空数组（声明用到的接口目录 id）")
        else:
            for i, item in enumerate(interfaces):
                if not isinstance(item, dict) or not item.get("id"):
                    m_errs.append(f"manifest.interfaces[{i}] 缺少 id")
                    continue
                entry = catalog.by_id.get(item["id"])
                if not entry:
                    removed = catalog.removed_by_id.get(item["id"])
                    if removed:
                        m_errs.append(f"manifest.interfaces[{i}].id={item['id']!r} 在当前版本 {catalog.usp_version} 已移除")
                    else:
                        m_errs.append(f"manifest.interfaces[{i}].id={item['id']!r} 不在接口目录中")
                    continue
                declared_ids.add(item["id"])
                if item.get("method") and str(item["method"]).upper() != str(entry.get("method", "")).upper():
                    m_errs.append(
                        f"manifest.interfaces[{i}] {item['id']} method={item['method']} 与接口目录 {entry.get('method')} 不一致"
                    )
                if item.get("path") and _normalize_path(item["path"]) != _normalize_path(entry.get("path")):
                    m_errs.append(
                        f"manifest.interfaces[{i}] {item['id']} path={item['path']} 与接口目录 {entry.get('path')} 不一致"
                    )
                if entry.get("danger") and not ack_danger:
                    m_errs.append(
                        f"接口 {item['id']} 标记为危险接口，需在 manifest 顶层设置 acknowledged_danger=true 并说明风险"
                    )
        # 废弃接口提醒
        for iid in sorted(declared_ids):
            entry = catalog.by_id.get(iid) or {}
            if entry.get("status") == "deprecated":
                replaced = entry.get("replaced_by") or ""
                m_warns.append(
                    f"接口 {iid} 已废弃" + (f"，建议改用 {replaced}" if replaced else "")
                )

        # config.example.json 与 config_schema 一致性
        cfg_path = plugin_dir / "config.example.json"
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                if not isinstance(cfg, dict):
                    raise ValueError("必须是 JSON 对象")
                props = ((manifest.get("config_schema") or {}).get("properties") or {})
                if isinstance(props, dict):
                    for key in cfg.keys():
                        if key not in props:
                            m_errs.append(f"config.example.json 字段 {key!r} 未在 manifest.config_schema.properties 中声明")
                if "usp_base_url" not in cfg:
                    m_errs.append("config.example.json 缺少 usp_base_url")
            except Exception as exc:  # noqa: BLE001
                m_errs.append(f"config.example.json 解析失败: {exc}")

        # 代码静态检查：语法、接口字面量、DB 直连
        py_files = [p for p in plugin_dir.rglob("*.py") if "__pycache__" not in p.parts and ".pytest_cache" not in p.parts]
        path_literal_re = _interface_path_literal_re(catalog)
        syntax_errors: List[str] = []
        used_paths: Dict[str, str] = {}
        db_violations: List[str] = []
        for p in py_files:
            src = p.read_text(encoding="utf-8", errors="replace")
            rel = p.relative_to(plugin_dir).as_posix()
            try:
                ast.parse(src, filename=rel)
            except SyntaxError as exc:
                syntax_errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
            for m in path_literal_re.finditer(src):
                used_paths.setdefault(m.group(1).split("?", 1)[0], rel)
            if DB_IMPORT_RE.search(src):
                db_violations.append(rel)
        if syntax_errors:
            m_errs.append("Python 语法错误: " + "; ".join(syntax_errors[:5]))
        else:
            ok("python_syntax", f"{len(py_files)} 个 .py 文件语法通过")
        if db_violations:
            m_errs.append(f"禁止直连数据库（只允许通过接口目录中的 HTTP 接口）: {', '.join(sorted(set(db_violations)))}")

        for path, rel in sorted(used_paths.items()):
            candidates = catalog.path_candidates(path)
            if not candidates:
                m_errs.append(f"代码 {rel} 使用了接口目录中不存在的路径: {path}")
                continue
            declared_here = [c for c in candidates if c["id"] in declared_ids]
            if not declared_here:
                m_errs.append(
                    f"代码 {rel} 使用了接口 {path}（候选接口: {', '.join(c['id'] for c in candidates)}），"
                    "但 manifest.interfaces 未声明"
                )
                continue
            if any(c.get("danger") for c in declared_here) and not ack_danger:
                m_errs.append(
                    f"代码 {rel} 使用了危险接口 {declared_here[0]['id']}，但 manifest.acknowledged_danger 不为 true"
                )
        if used_paths:
            ok("interface_literals", f"代码中出现的 {len(used_paths)} 个接口路径均在接口目录中")

        # 业务代码里硬编码 mock 库位 ID 的提醒（不阻断）
        plugin_src = (plugin_dir / "plugin.py").read_text(encoding="utf-8", errors="replace") if (plugin_dir / "plugin.py").is_file() else ""
        if re.search(r"storage-0[1-4]", plugin_src):
            m_warns.append("plugin.py 中出现 storage-01..04 字面量：请确认库位 ID 来自配置而非硬编码")

        if m_errs:
            for e in m_errs:
                errors.append(e)
            checks.append({"name": "manifest_and_static", "ok": False, "detail": "; ".join(m_errs)})
        else:
            ok("manifest_and_static", "manifest 字段、接口声明与代码静态检查通过")
        warnings.extend(m_warns)

    # ---------- 3. pytest ----------
    if run_tests and test_files:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q"],
                cwd=str(plugin_dir), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=pytest_timeout,
            )
            tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-2500:]
            if proc.returncode == 0:
                ok("pytest", tail.splitlines()[-1] if tail else "pytest 通过")
            else:
                fail("pytest", f"pytest 失败（exit={proc.returncode}）:\n{tail}")
        except subprocess.TimeoutExpired:
            fail("pytest", f"pytest 超时（>{pytest_timeout}s）")
        except Exception as exc:  # noqa: BLE001
            fail("pytest", f"pytest 执行异常: {exc}")

    report["ok"] = bool(checks) and all(c["ok"] for c in checks) and not errors
    return report

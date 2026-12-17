#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全量导入冒烟：fresh process 逐个 import 运行时模块，抓缺包（ModuleNotFoundError）。

静态扫描（import_audit.py）抓「代码 import 了未声明包」，本脚本抓「声明了但环境
没装」「动态/条件导入漏网」的真实缺失——在依赖齐全的托管环境（CI ai-tests job，
backend + ai 全量 requirements 已装）运行，部署前最后一次真实环境验证。

防副作用：导入前拦截 SQLAlchemy 的建表/连接（backend/app 导入期会初始化引擎、
部分模块顶层可能触发 DDL；2026-12-16 Rosshow 的导入回归测试同款手法）。
ai.run 的 Worker 都挂在 lifespan 上，纯 import 不会启动。

范围：app 包（backend/app）+ ai 包运行时子树（排除 tests/scripts/tools/vendor/
kb/embed_models/docs/assets/uploads 等非运行时目录）。

退出码：0 = 无缺包；1 = 有缺包；2 = 冒烟自身异常（环境问题，需人工看）。

用法（CI）：
    PYTHONPATH=$GITHUB_WORKSPACE python deploy/import_smoke.py
"""
import importlib
import pkgutil
import sys
import traceback
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_DIR = _REPO_ROOT / "backend"

# ai 子树下不冒烟的目录（与 ai 部署 tar 的排除口径一致，另加纯本地脚本目录）
_AI_SKIP_PARTS = {
    "tests", "scripts", "tools", "vendor", "kb", "embed_models", "docs",
    "assets", "uploads", "conversations_export",
}

# 需要在导入期拦截的数据库副作用（详见 ai/core/test_backend_import_dependencies.py）
_FORBID_DB_SNIPPET = """
from unittest.mock import patch
from sqlalchemy import MetaData
from sqlalchemy.engine import Engine
patch.object(MetaData, "create_all").start()
patch.object(Engine, "connect",
             lambda *a, **k: (_ for _ in ()).throw(
                 RuntimeError("导入冒烟不允许连接数据库"))).start()
"""


def _module_allowed(modname: str) -> bool:
    parts = modname.split(".")
    # ai.<skip>.* / app.<skip>.* 跳过；顶层 app / ai 本身要导（验证 __init__ 链）
    for part in parts[1:]:
        if part in _AI_SKIP_PARTS:
            return False
    return True


def collect_modules(pkg_name: str, pkg_dir: Path) -> list:
    """文件系统直扫包目录生成模块名列表（pkgutil.walk_packages 会隐式 import
    包 __init__ 来发现子包，导入失败就停止下钻；iter_modules 的 finder.path
    语义又容易踩递归坑——os.walk 最直白可控）。"""
    mods = []
    for p in sorted(pkg_dir.rglob("*.py")):
        rel = p.relative_to(pkg_dir)
        parts = list(rel.parts[:-1]) + [rel.stem]
        if rel.stem == "__init__":
            parts = parts[:-1]
            if not parts:
                continue
        modname = pkg_name + "." + ".".join(parts)
        if _module_allowed(modname):
            mods.append(modname)
    return mods


def main() -> int:
    sys.path.insert(0, str(_REPO_ROOT))
    if _BACKEND_DIR.is_dir():
        sys.path.insert(0, str(_BACKEND_DIR))

    # 防连库 patch 必须在任何业务模块导入之前生效
    exec(_FORBID_DB_SNIPPET, {})

    targets = []
    if (_BACKEND_DIR / "app").is_dir():
        targets.append(("app", _BACKEND_DIR / "app"))
    if (_REPO_ROOT / "ai" / "__init__.py").is_file():
        targets.append(("ai", _REPO_ROOT / "ai"))

    missing = []       # (module, exc_name, missing_module)
    other_errors = []  # (module, exc_type)
    total = 0
    for prefix, path in targets:
        mods = collect_modules(prefix, path)
        total += len(mods)
        for modname in mods:
            try:
                importlib.import_module(modname)
            except ModuleNotFoundError as e:
                missing.append((modname, "ModuleNotFoundError", str(e.name or "")))
            except Exception as e:  # noqa: BLE001
                other_errors.append((modname, type(e).__name__))

    if missing:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from import_audit import IMPORT_TO_DIST
        print(f"冒烟完成：导入 {total} 个模块，发现 {len(missing)} 处缺包：")
        suggestions = {}
        for modname, _kind, name in missing:
            top = (name or "").split(".")[0]
            # 仓库内子模块缺失（如 app.modules.aas）不是包问题，单独提示
            if not top or top.lower() in ("app", "ai", "backend"):
                suggestions.setdefault(f"{name}（仓库内模块不存在，检查分支同步/引用笔误）", None)
                continue
            dist = IMPORT_TO_DIST.get(top.lower()) or top
            suggestions.setdefault(dist, top)
        print("建议处置：")
        for dist, top in suggestions.items():
            if top is None:
                print(f"  - {dist}")
            else:
                print(f"  - import {top} → requirements 声明/安装 {dist}")
    else:
        print(f"冒烟完成：导入 {total} 个模块，无缺包")

    if other_errors:
        print(f"另有 {len(other_errors)} 个模块导入期抛出非缺包异常（不阻断，"
              "多为导入期副作用/配置缺失，逐个排查）：")
        for modname, kind in other_errors[:15]:
            print(f"  {modname}: {kind}")
        if len(other_errors) > 15:
            print(f"  ...（其余 {len(other_errors) - 15} 个略）")

    return 1 if missing else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""import ↔ requirements 依赖声明审计（零第三方依赖，纯标准库）。

背景（2026-12-16 prod AI 问答断流事故）：backend/app/core/google_auth.py 新增
`import jwt as pyjwt`，该模块经 backend/app/__init__.py 链式导入；AI 服务处理
SSE 时延迟导入共享后端包，prod AI venv 没有 PyJWT → 流 200 后崩溃。
ai/requirements.txt 虽当天已补声明，但「声明 ≠ 装上」，且下一个未声明的 import
仍会重演。本脚本把「代码实际 import 了什么」与「requirements 声明了什么」做成
部署构建期的硬门禁：**要上线的代码 import 了未声明包 → 构建失败，产物不下发。**

原理：
1. AST 遍历运行时代码（backend/app、backend/main.py、ai/ 运行时目录），收集
   `import X` / `from X import ...` 的顶层包名（相对导入必为仓库内包，跳过）；
2. 声明集 = backend/requirements.txt + ai/requirements.txt 的发行包名（canonical 化）；
3. 核对：import 顶层名是否被某个已声明发行包覆盖。判定顺序：
   归一化同名（pydantic-core ↔ pydantic_core）→ 内置别名表（jwt↔PyJWT）→
   环境真实映射（importlib.metadata 的 top_level.txt，环境装了就最准）；
4. 豁免：行尾注释 `# import-audit: allow`（可选依赖，如 parser.py 里 openpyxl
   有 zipfile 兜底的写法）。

与快筛的关系：`.github/ai-review/scripts/quick_screen.py` 内嵌了同口径的轻量
版（只核对 PR 新增行，映射表须与这里同步维护），在 PR 阶段通过检视意见提醒；
本脚本是部署构建期的阻塞门禁。二者都不自动改 requirements（2026-12-17 用户
拍板：--fix 会产生无主 PR，不做）。

用法：
    python deploy/import_audit.py --check            # 本仓全量（退出码 1 = 有缺失）
    python deploy/import_audit.py --check --json     # 机器可读输出
    python deploy/import_audit.py --root /path/to/repo --check
"""
import argparse
import ast
import json
import re
import sys
from pathlib import Path

# ---------- 配置 ----------

# 运行时代码扫描范围：与部署产物口径一致。
# - backend 与 backend tar 一致（app/ + main.py）；backend/scripts 不随部署走。
# - ai 与 ai tar 一致（排除 tests/kb/embed_models/docs/uploads 等数据与测试）；
#   scripts/tools/vendor 是本地脚本（会打进包但不在运行时 import 链上），默认不扫。
SCAN_ROOTS = ("backend/app", "backend/main.py", "ai")
SKIP_DIR_PARTS = {
    "tests", "test", "scripts", "tools", "vendor", "kb", "embed_models",
    "docs", "assets", "uploads", "__pycache__", "node_modules", ".venv", "venv",
    ".git", ".idea", ".vscode", ".pytest_cache", "conversations_export",
}

REQUIREMENTS_FILES = ("backend/requirements.txt", "ai/requirements.txt")

# 仓库内顶层包（不可扫描文件系统时按此判定，如快筛只有 patch 的场景）
REPO_TOP_PACKAGES = {"app", "ai", "backend", "frontend", "deploy", "automation", "co", "plugin_agent"}

# 豁免标记：行尾注释，显式声明「该 import 允许不进 requirements」
ALLOW_MARK = "import-audit: allow"

# 发行包名 → import 顶层名的别名表（只放归一化后不同名的常见项）。
# key/value 均为 canonical 归一化形式（小写、去 - 和 _）。
# 与 .github/ai-review/scripts/quick_screen.py 的 IMPORT_TO_DIST 保持同步。
IMPORT_TO_DIST = {
    "jwt": "pyjwt",
    "yaml": "pyyaml",
    "dotenv": "python-dotenv",
    "pil": "pillow",
    "cv2": "opencv-python",
    "sklearn": "scikit-learn",
    "dateutil": "python-dateutil",
    "crypto": "pycryptodome",
    "cryptodome": "pycryptodomex",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "fitz": "pymupdf",
    "bs4": "beautifulsoup4",
    "openssl": "pyopenssl",
    "mysqldb": "mysqlclient",
    "psycopg2": "psycopg2-binary",
    "git": "gitpython",
    "jose": "python-jose",
    "telegram": "python-telegram-bot",
    "google": "protobuf",
    "grpc": "grpcio",
    "multipart": "python-multipart",
    "paho": "paho-mqtt",
    "socks": "python-socks",
    "levenshtein": "python-levenshtein",
}

_REQ_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def normalize(name: str) -> str:
    """PEP 503 归一化的强形式：小写并去掉 - 与 _（pydantic_core == pydantic-core）。"""
    return re.sub(r"[-_]+", "", name.lower())


def parse_requirements(path: Path) -> set:
    """解析 requirements 文件里的发行包名（canonical 强归一化形式集合）。

    只取行首包名，忽略注释、空行、-r/-e/-- 开头的 pip 选项行；版本约束不影响
    「是否声明」的判定，故意不解析。
    """
    declared = set()
    if not path.is_file():
        return declared
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "--")):
            continue
        m = _REQ_NAME_RE.match(line)
        if m:
            declared.add(normalize(m.group(1)))
    return declared


def load_real_dist_imports() -> dict:
    """当前环境若已装依赖，用 importlib.metadata 生成「发行名 → import 顶层名」。

    真实映射优先级最高（覆盖内置表的猜测）；环境没装齐时静默降级到内置表。
    """
    mapping = {}
    try:
        from importlib import metadata
    except Exception:
        return mapping
    for dist in metadata.distributions():
        try:
            name = normalize(dist.metadata["Name"] or "")
            tops = set()
            top_txt = dist.read_text("top_level.txt")
            if top_txt:
                tops = {t.strip().lower() for t in top_txt.splitlines() if t.strip()}
            if not tops:
                # RECORD 兜底：site-packages 下顶层 .py / 包目录名
                for f in (dist.files or []):
                    parts = str(f).split("/", 1)
                    if len(parts) == 1 and parts[0].endswith(".py"):
                        tops.add(parts[0][:-3].lower())
                    elif len(parts) == 1 and "." not in parts[0]:
                        tops.add(parts[0].lower())
            if tops and name:
                mapping.setdefault(name, set()).update(tops)
        except Exception:
            continue
    return mapping


def is_import_declared(top: str, declared: set, real_map: dict) -> bool:
    """import 顶层名是否被已声明发行包覆盖（归一化同名 → 别名 → 环境真实映射）。"""
    n = top.lower()
    # 1) 归一化同名（含下划线/连字符差：pydantic_core ↔ pydantic-core）
    if normalize(n) in declared:
        return True
    # 2) 内置别名表：import 名 → 发行名
    dist = IMPORT_TO_DIST.get(n)
    if dist and normalize(dist) in declared:
        return True
    # 3) 环境真实映射：任一已声明发行包的 top_level 覆盖该 import 名
    for dist_name, tops in real_map.items():
        if dist_name in declared and n in tops:
            return True
    return False


def _iter_python_files(root: Path):
    """按配置遍历运行时 .py 文件（绝对路径 + 相对 posix 路径）。"""
    root = root.resolve()
    for rel in SCAN_ROOTS:
        target = root / rel
        if target.is_file():
            yield target.relative_to(root).as_posix(), target
            continue
        if not target.is_dir():
            continue
        for p in sorted(target.rglob("*.py")):
            rel_parts = p.relative_to(root).parts
            if any(part in SKIP_DIR_PARTS for part in rel_parts[:-1]):
                continue
            yield p.relative_to(root).as_posix(), p


def audit_imports(root: Path, declared: set, real_map: dict) -> list:
    """全量 AST 扫描，返回缺失 finding 列表。

    Finding = {path, line, import, reason}
    """
    findings = []
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    for rel_path, abs_path in _iter_python_files(root):
        try:
            source = abs_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError as e:
            findings.append({"path": rel_path, "line": e.lineno or 0,
                             "import": "", "reason": f"语法解析失败: {e}"})
            continue
        all_lines = source.splitlines()
        for node in ast.walk(tree):
            tops = []
            if isinstance(node, ast.Import):
                tops = [(a.name.split(".")[0], node.lineno) for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:          # 相对导入必为仓库内包
                    continue
                if node.module:
                    tops = [(node.module.split(".")[0], node.lineno)]
            for top, lineno in tops:
                if top in REPO_TOP_PACKAGES or top.lower() in stdlib:
                    continue
                # 行级豁免：该 import 所在行尾带 allow 标记（延迟导入行单独成行）
                line_text = all_lines[lineno - 1] if 0 < lineno <= len(all_lines) else ""
                if ALLOW_MARK in line_text:
                    continue
                if not is_import_declared(top, declared, real_map):
                    findings.append({
                        "path": rel_path,
                        "line": lineno,
                        "import": top,
                        "reason": (f"import {top} 未在 "
                                   f"{' / '.join(REQUIREMENTS_FILES)} 中声明；"
                                   "部署环境不含此包会直接 ImportError"),
                    })
    return findings


def check_missing_import_lines(lines, declared: set, real_map: dict) -> list:
    """快筛口径：只核对给定 (path, lineno, text) 行的 import 声明。"""
    findings = []
    repo_tops = set(REPO_TOP_PACKAGES)
    stdlib = getattr(sys, "stdlib_module_names", frozenset())
    for rel_path, lineno, text in lines:
        stripped = text.strip()
        m = re.match(r"^(?:import|from)\s+([A-Za-z_][A-Za-z0-9_.]*)", stripped)
        if not m:
            continue
        top = m.group(1).split(".")[0]
        if top in repo_tops or top.lower() in stdlib:
            continue
        if ALLOW_MARK in text:
            continue
        if not is_import_declared(top, declared, real_map):
            findings.append({
                "path": rel_path, "line": lineno, "import": top,
                "reason": (f"import {top} 未在 backend/requirements.txt 或 "
                           "ai/requirements.txt 中声明（对照 base 版声明集）；"
                           "部署环境缺包会在运行时 ImportError"),
            })
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent),
                        help="仓库根目录（含 backend/ 与 ai/）")
    parser.add_argument("--check", action="store_true", help="有缺失时退出码 1")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    args = parser.parse_args()

    root = Path(args.root)
    declared = set()
    for rel in REQUIREMENTS_FILES:
        declared |= parse_requirements(root / rel)
    real_map = load_real_dist_imports()
    findings = audit_imports(root, declared, real_map)

    if args.json:
        print(json.dumps({"declared": len(declared), "findings": findings},
                         ensure_ascii=False, indent=2))
    else:
        print(f"声明发行包 {len(declared)} 个；"
              f"环境真实映射 {len(real_map)} 个发行包"
              f"{'（已启用）' if real_map else '（环境未装，用内置别名表）'}")
        if findings:
            print(f"发现 {len(findings)} 处未声明 import：")
            for f in findings:
                print(f"  {f['path']}:{f['line']}  {f['reason']}")
            print("处理：在对应 requirements.txt 增补声明；可选依赖在 import 行尾"
                  "加注释 `# import-audit: allow` 豁免")
        else:
            print("未发现未声明 import")

    return 1 if (args.check and findings) else 0


if __name__ == "__main__":
    sys.exit(main())

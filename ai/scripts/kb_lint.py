# -*- coding: utf-8 -*-
"""知识库质量门禁 / 巡检（kb lint）。

检查项：
1. 结构：manifest 覆盖全部 domain md；域目录内不应有 .bak/临时文件；空文件/空壳内容
2. 诊断卡：frontmatter 完整可解析、id 与文件名一致且不重复、related_cards 存在、
   symptom_terms / ui_paths / modules 非空、ui_paths 在 v2.11.2 前端路由里存在
3. 回归项：诊断卡禁止再出现「售后」字样（1218 起统一改称研发）
4. 图片：markdown 图片引用（相对路径 / /api/ai/media/kb/...）对应文件存在
5. 版本历史：不得出现空壳（本版本数据库未记录）；release_note 标题日期规范
6. 旧页面名：菜单位置（【旧名 → / 【旧名】）出现 2.11.2 已改名菜单 → warning
7. 发布说明索引/版本历史存在时，校验 manifest doc_type

用法：
    python ai/scripts/kb_lint.py [--kb-root ...] [--front-repo ...] [--warn-only]
退出码：0 通过（可带 warning）；1 有 error。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai.core.kb_taxonomy import get_doc_meta, infer_doc_type, load_manifest  # noqa: E402

DOMAINS = ("team", "company", "industry")
DEFAULT_KB = Path(r"D:/Code/OpenRobotService_Data/kb")
DEFAULT_FRONT_REPO = Path(r"D:/Code/USP/ep-rcs-front")
_FRONT_TAG = "v2.11.2"

_IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HTML_IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?", re.S)
_EMPTY_MARKERS = ("本版本数据库未记录",)
_OLD_MENU_NAMES = ("外设平台", "仓储管理", "任务编排", "流程实例")


def _frontmatter(text: str) -> Tuple[dict, str]:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    raw = m.group(1)
    try:
        import yaml
        data = yaml.safe_load(raw)
        return (data if isinstance(data, dict) else {}), text[m.end():]
    except Exception:
        return {"__yaml_error__": True}, text[m.end():]


def load_v2112_routes(front_repo: Path) -> Tuple[List[str], str]:
    """取 ep-rcs-front v2.11.2 路由 path 列表；取不到返回 ([], 原因)。"""
    if not front_repo.is_dir():
        return [], f"前端仓库不存在: {front_repo}"
    try:
        r = subprocess.run(
            ["git", "-C", str(front_repo), "show", f"{_FRONT_TAG}:src/router/index.js"],
            capture_output=True, timeout=20)
        if r.returncode != 0:
            return [], f"git show {_FRONT_TAG}:src/router/index.js 失败: {r.stderr.decode('utf-8','replace')[:120]}"
        text = r.stdout.decode("utf-8", "replace")
    except Exception as exc:
        return [], f"读取路由失败: {exc}"
    paths = re.findall(r"\bpath\s*:\s*['\"]([^'\"]+)['\"]", text)
    return sorted(set(paths)), ""


def _route_matcher(routes: List[str]):
    exact = set(routes)
    pats = []
    for p in routes:
        if ":" in p or "*" in p:
            pat = re.escape(p)
            pat = re.sub(r"\\:[A-Za-z0-9_]+", r"[^/]+", pat)
            pat = pat.replace(r"\*", r".*")
            pats.append(re.compile("^" + pat + "$"))
    def match(path: str) -> bool:
        if not path or not path.startswith("/"):
            return False
        base = path.split("?")[0].split("#")[0]
        if base in exact:
            return True
        return any(p.match(base) for p in pats)
    return match


def _check_media(text: str, md_path: Path, kb_root: Path) -> List[str]:
    missing: List[str] = []
    refs = _IMG_RE.findall(text) + _HTML_IMG_RE.findall(text)
    for ref in refs:
        if not ref or ref.startswith(("http://", "https://", "data:")):
            continue
        if ref.startswith("/api/ai/media/kb/"):
            rel = ref[len("/api/ai/media/kb/"):]
            target = kb_root / rel
        elif ref.startswith("/"):
            continue
        else:
            target = (md_path.parent / ref).resolve()
        if not target.exists():
            missing.append(ref)
    return missing


def lint(kb_root: Path, front_repo: Path) -> Tuple[List[str], List[str], dict]:
    errors: List[str] = []
    warnings: List[str] = []
    stats: dict = {}
    manifest = load_manifest(kb_root)
    files_in_manifest = set((manifest.get("files") or {}).keys())
    if not manifest:
        errors.append("缺少 _meta/kb_manifest.json（先运行 ai/scripts/kb_manifest_build.py）")

    routes, route_err = load_v2112_routes(front_repo)
    if route_err:
        warnings.append(f"跳过 ui_paths 路由校验：{route_err}")
        route_match = None
    else:
        route_match = _route_matcher(routes)
        stats["routes_loaded"] = len(routes)

    domain_files: List[Path] = []
    for dom in DOMAINS:
        d = kb_root / dom
        if d.is_dir():
            domain_files += sorted(d.rglob("*.md"))

    ids: Dict[str, str] = {}
    manifest_missing = []
    payload_doc_types = Counter()
    card_count = 0
    release_zero = []
    old_menu = []

    for p in domain_files:
        rel_kb = p.relative_to(kb_root).as_posix()
        dom = rel_kb.split("/", 1)[0]
        rel_dom = p.relative_to(kb_root / dom).as_posix()
        try:
            text = p.read_text(encoding="utf-8")
        except Exception as exc:
            errors.append(f"读取失败 {rel_kb}: {exc}")
            continue
        if rel_kb not in files_in_manifest and manifest:
            manifest_missing.append(rel_kb)
        if not text.strip():
            errors.append(f"空文件: {rel_kb}")
            continue
        for marker in _EMPTY_MARKERS:
            if marker in text:
                errors.append(f"空壳内容（含「{marker}」）: {rel_kb}")
        meta = get_doc_meta(dom, rel_dom, kb_root=kb_root)
        payload_doc_types[meta["doc_type"]] += 1

        is_card = meta["doc_type"] == "diagnosis_card"
        if is_card:
            card_count += 1
            fm, body = _frontmatter(text)
            if fm.get("__yaml_error__"):
                errors.append(f"frontmatter YAML 解析失败: {rel_kb}")
                fm = {}
            elif not fm:
                errors.append(f"诊断卡缺 frontmatter: {rel_kb}")
            cid = str(fm.get("id") or "").strip()
            if not cid:
                errors.append(f"诊断卡缺 id: {rel_kb}")
            elif cid != p.stem:
                errors.append(f"诊断卡 id 与文件名不一致: {rel_kb}（id={cid}）")
            elif cid in ids:
                errors.append(f"诊断卡 id 重复: {cid}（{ids[cid]} 与 {rel_kb}）")
            else:
                ids[cid] = rel_kb
            for req in ("title",):
                if not str(fm.get(req) or "").strip():
                    errors.append(f"诊断卡缺 {req}: {rel_kb}")
            if str(fm.get("type") or "") != "logic" and not str(fm.get("severity") or "").strip():
                errors.append(f"诊断卡缺 severity: {rel_kb}")
            if not fm.get("domain"):
                errors.append(f"诊断卡缺 domain: {rel_kb}")
            symptom = fm.get("symptom_terms") or []
            if not isinstance(symptom, list) or not symptom:
                errors.append(f"诊断卡 symptom_terms 为空: {rel_kb}")
            anchors = fm.get("anchors") if isinstance(fm.get("anchors"), dict) else {}
            ui_paths = fm.get("ui_paths") or anchors.get("ui_paths") or []
            if not isinstance(ui_paths, list) or not ui_paths:
                errors.append(f"诊断卡 ui_paths 为空: {rel_kb}")
            elif route_match is not None:
                bad = [u for u in ui_paths if not route_match(str(u))]
                if bad:
                    errors.append(f"诊断卡 ui_paths 不在 {_FRONT_TAG} 路由: {rel_kb} {bad}")
            if "售后" in text:
                errors.append(f"诊断卡仍出现「售后」字样: {rel_kb}")
            if not str(body or "").strip():
                errors.append(f"诊断卡正文为空: {rel_kb}")

        # 图片引用
        for ref in _check_media(text, p, kb_root):
            errors.append(f"图片缺失: {rel_kb} → {ref}")

        # 版本历史空壳 / 格式
        if meta["doc_type"] == "release_note":
            first = next((ln for ln in text.splitlines() if ln.startswith("## ")), "")
            if not re.match(r"^##\s+[vV]\d+\.\d+(?:\.\d+)?", first):
                warnings.append(f"版本历史标题格式异常: {rel_kb} :: {first[:40]}")
            if (re.search(r"新增\s*0\s*项功能、修复\s*0\s*个问题", text)
                    and "早期构建" not in first and "禅道未关联" not in text):
                release_zero.append(rel_kb)

        # 旧菜单名（仅菜单位置，如【外设平台 →】/【仓储管理】；服务/概念名不算）
        if "release_notes" not in rel_kb and "ui_pages" not in rel_kb:
            for old in _OLD_MENU_NAMES:
                if re.search(rf"【\s*{old}\s*(?:→|】)", text):
                    old_menu.append(f"{rel_kb}: 【{old}…】")

    # related_cards 引用完整性
    for p in domain_files:
        rel_kb = p.relative_to(kb_root).as_posix()
        dom = rel_kb.split("/", 1)[0]
        rel_dom = p.relative_to(kb_root / dom).as_posix()
        if get_doc_meta(dom, rel_dom, kb_root=kb_root)["doc_type"] != "diagnosis_card":
            continue
        fm, _ = _frontmatter(p.read_text(encoding="utf-8"))
        for rc in (fm.get("related_cards") or []):
            if rc and rc not in ids:
                errors.append(f"related_cards 指向不存在的卡片: {rel_kb} → {rc}")

    if manifest_missing:
        errors.append(f"manifest 缺少 {len(manifest_missing)} 个文档: {manifest_missing[:8]}")
    extra_manifest = sorted(files_in_manifest - {p.relative_to(kb_root).as_posix() for p in domain_files})
    if extra_manifest:
        warnings.append(f"manifest 多出 {len(extra_manifest)} 个已不存在文档（重生成 manifest 可清）: {extra_manifest[:6]}")
    if release_zero:
        warnings.append(f"版本历史 0 项/0 问题（可能数据缺失）{len(release_zero)} 篇: {release_zero[:5]}")
    if old_menu:
        warnings.append(f"疑似旧菜单名 {len(old_menu)} 处: {'; '.join(old_menu[:8])}")

    # 域目录内杂物（.bak / 非 md 非媒体）
    for dom in DOMAINS:
        d = kb_root / dom
        if not d.is_dir():
            continue
        for p in d.rglob("*"):
            if not p.is_file():
                continue
            name = p.name
            if name.endswith((".bak", "~", ".tmp", ".swp")) or ".bak_" in name:
                errors.append(f"域目录内有备份/临时文件（应移至 _backup）: {p.relative_to(kb_root).as_posix()}")

    stats.update({"files": len(domain_files), "cards": card_count, "doc_types": dict(payload_doc_types)})
    return errors, warnings, stats


def main() -> int:
    ap = argparse.ArgumentParser(description="知识库质量门禁 / 巡检")
    ap.add_argument("--kb-root", type=Path, default=DEFAULT_KB)
    ap.add_argument("--front-repo", type=Path, default=DEFAULT_FRONT_REPO)
    ap.add_argument("--warn-only", action="store_true")
    args = ap.parse_args()
    errors, warnings, stats = lint(args.kb_root, args.front_repo)
    print(f"kb_lint: files={stats.get('files')} cards={stats.get('cards')} "
          f"routes={stats.get('routes_loaded', 'skipped')}")
    print("doc_types:", json.dumps(stats.get("doc_types", {}), ensure_ascii=False))
    if warnings:
        print(f"\n[WARN] {len(warnings)} 项:")
        for w in warnings:
            print("  -", w)
    if errors:
        print(f"\n[ERR] {len(errors)} 项:")
        for e in errors:
            print("  -", e)
    if not errors:
        print("\nOK ✓")
        return 0
    return 0 if args.warn_only else 1


if __name__ == "__main__":
    sys.exit(main())

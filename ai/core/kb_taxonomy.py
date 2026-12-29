# -*- coding: utf-8 -*-
"""知识库文档分类与元数据（doc_type / module / 版本头）+ sub_domain 显示标签单一注册表。

入库（kb_markdown.to_chunk 写 payload）与检索展示（pipeline._label）共用本模块，
避免 sub_domain 标签映射 / 文档类型规则散落多处。

元数据来源优先级：
  1. kb/_meta/kb_manifest.json（由 ai/scripts/kb_manifest_build.py 生成，可人工覆盖）
  2. 规则推断（按 domain + 相对路径 + 诊断卡 frontmatter）
  3. 默认值（applicable_version / owner）
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_APPLICABLE_VERSION = "v2.11.2"
DEFAULT_OWNER = "USP 产品团队"

# sub_domain → 回答里的来源标签（📖 手册 / 🔍 诊断卡 / ...）
SUB_DOMAIN_LABELS: Dict[str, str] = {
    "platform": "🎫 服务号", "yaorenba": "🎫 服务号", "ORS": "🎫 服务号",
    "faq": "📋 FAQ", "usp_faq": "📋 FAQ", "usp/faq": "📋 FAQ",
    "USP/faq": "📋 FAQ",
    "cheduan_errors": "🚗 车端", "cheduan_implementation": "🚗 车端",
    "cheduan_calibration": "🚗 车端", "cheduan_io": "🚗 车端",
    "motion_control": "🚗 车端",
    "vehicle_errors": "🚗 车端", "vehicle_implementation": "🚗 车端",
    "vehicle_calibration": "🚗 车端", "vehicle_io": "🚗 车端",
    "vehicle_implementation/自研车实施": "🚚 自研",
    "vehicle_implementation/华睿VDA5050接入": "🤖 华睿",
    "vehicle_implementation/科钛VDA5050接入": "🤖 科钛",
    "vehicle_motion": "🚗 车端",
    "translation": "🌐 翻译", "USP/translation": "🌐 翻译",
    "diagnosis": "🏭 诊断", "usp/diagnosis": "🏭 诊断",
    "USP/diagnosis": "🏭 诊断", "USP/troubleshooting": "🏭 排查树",
    "usp_manual": "📖 手册", "usp/manual": "📖 手册", "USP/manual": "📖 手册",
    "usp_cards": "🔍 诊断卡",
    "usp/overview": "📘 模块文档", "USP/overview": "📘 模块文档",
    "usp/api接口": "📘 接口文档", "USP/api接口": "📘 接口文档",
    "usp/error_codes": "🚨 平台错误码", "USP/error_codes": "🚨 平台错误码",
    "usp/ui_pages": "🧭 页面导航", "USP/ui_pages": "🧭 页面导航",
    "usp/terminology": "🔤 术语表", "USP/terminology": "🔤 术语表",
    "usp/algorithm": "🧮 算法", "USP/algorithm": "🧮 算法",
    "huarui": "🤖 华睿", "USP/huarui": "🤖 华睿",
    "product_catalog": "🏢 产品", "vda5050_protocol": "🏢 协议",
    "navigation": "📐 导航", "standards": "📐 标准",
    "market": "🏭 行业·市场", "terminology": "🏭 行业·术语",
    "products": "🏭 行业·产品", "dispatch": "🏭 行业·调度",
    "safety_power_comm": "🏭 行业·安全", "integration": "🏭 行业·集成",
    "scenarios": "🏭 行业·场景", "delivery": "🏭 行业·交付",
    "operations": "🏭 行业·运维", "business": "🏭 行业·商务",
    "governance": "🏭 行业·治理",
    "行业与市场": "🏭 行业·市场", "术语与指标": "🏭 行业·术语",
    "产品与选型": "🏭 行业·产品", "运动控制与调度": "🏭 行业·调度",
    "安全与供电通信": "🏭 行业·安全", "系统集成": "🏭 行业·集成",
    "场景解决方案": "🏭 行业·场景", "实施与交付": "🏭 行业·交付",
    "运维与故障": "🏭 行业·运维", "案例与商务": "🏭 行业·商务",
    "知识治理": "🏭 行业·治理",
    "kb_supplement": "💡 知识补充",
    "USP/release_notes/版本历史": "📅 版本历史",
    "USP/manual": "📖 手册", "USP/overview": "📘 模块文档",
    "USP/error_codes": "🚨 平台错误码", "USP/ui_pages": "🧭 页面导航",
    "USP/terminology": "🔤 术语表", "USP/translation": "🌐 翻译",
    "USP/faq": "📋 FAQ",
}


def sub_domain_label(sub_domain: str) -> str:
    return SUB_DOMAIN_LABELS.get(sub_domain, f"📄 {sub_domain or '知识库'}")


def infer_doc_type(domain: str, source_file: str, frontmatter: Optional[dict] = None) -> str:
    """按 domain + 域内相对路径 + frontmatter 推断文档类型（manifest 缺省时用）。"""
    sf = (source_file or "").replace("\\", "/")
    name = sf.rsplit("/", 1)[-1]
    fm = frontmatter or {}
    cid = str(fm.get("id") or "")
    if (re.match(r"^kb-[a-z]+-\d+\.md$", name.lower())
            or cid.upper().startswith("KB-")
            or "/diagnosis_cards/" in ("/" + sf)):
        return "diagnosis_card"
    if domain == "team":
        if sf.startswith("kb_supplement/"):
            return "kb_supplement"
        if sf.startswith("USP/release_notes/版本历史/"):
            return "release_note" if "功能与问题" in name else "release_index"
        if sf.startswith("USP/release_notes/"):
            return "release_guide"
        for prefix, dtype in (
            ("USP/error_codes/", "error_codes"),
            ("USP/manual/", "manual"),
            ("USP/faq/", "faq"),
            ("USP/api接口/", "api_doc"),
            ("USP/overview/", "overview"),
            ("USP/ui_pages/", "ui_pages"),
            ("USP/terminology/", "terminology"),
            ("USP/translation/", "translation"),
            ("ORS/", "ors_doc"),
        ):
            if sf.startswith(prefix):
                return dtype
    elif domain == "company":
        if sf.startswith("product_catalog/"):
            return "product_catalog_index" if name.lower() == "index.md" else "product_catalog"
        if sf.startswith("vehicle_models/"):
            return "vehicle_model_doc"
        if sf.startswith("vehicle/"):
            return "vehicle_doc"
        if sf.startswith("common/"):
            return "common_doc"
    elif domain == "industry":
        if sf.startswith("standards/"):
            return "standard"
        return "industry_doc"
    return "doc"


def infer_module(domain: str, source_file: str, frontmatter: Optional[dict] = None) -> str:
    """文档所属模块（用于 payload.module / 巡检分组）。"""
    sf = (source_file or "").replace("\\", "/")
    fm = frontmatter or {}
    parts = sf.split("/")
    dtype = infer_doc_type(domain, sf, fm)
    if dtype == "diagnosis_card":
        if fm.get("domain"):
            return str(fm["domain"])
        if "diagnosis_cards" in parts:
            i = parts.index("diagnosis_cards")
            if i + 1 < len(parts) - 1:
                return parts[i + 1]
        return "diagnosis"
    if domain == "team":
        if parts[0] == "kb_supplement":
            return "kb_supplement"
        if parts[0] in ("USP", "ORS"):
            return parts[0] if len(parts) < 3 else f"{parts[0]}/{parts[1]}"
    if domain == "company":
        if parts[0] == "vehicle_models" and len(parts) >= 2:
            return parts[1]
        if parts[0] == "vehicle" and len(parts) >= 2:
            return f"vehicle/{parts[1]}"
        if parts[0] == "product_catalog":
            return "product_catalog"
        if parts[0] == "common":
            return "common"
    if domain == "industry" and len(parts) >= 2:
        return parts[0]
    return domain or "kb"


# ── manifest（kb/_meta/kb_manifest.json）──────────────────────────────

_MANIFEST_CACHE: Dict[str, Any] = {}


def manifest_path(kb_root: Optional[Path] = None) -> Path:
    if kb_root is not None:
        return Path(kb_root) / "_meta" / "kb_manifest.json"
    from ai.config import _KB_DIR
    return _KB_DIR / "_meta" / "kb_manifest.json"


def load_manifest(kb_root: Optional[Path] = None) -> dict:
    p = manifest_path(kb_root)
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    key = str(p)
    cached = _MANIFEST_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    _MANIFEST_CACHE[key] = (mtime, data)
    return data


def get_doc_meta(domain: str, source_file: str, kb_root: Optional[Path] = None,
                 frontmatter: Optional[dict] = None) -> Dict[str, str]:
    """返回 {doc_type, module, applicable_version, owner}（manifest 优先，规则兜底）。"""
    sf = (source_file or "").replace("\\", "/")
    manifest = load_manifest(kb_root)
    defaults = manifest.get("defaults") or {}
    entry = (manifest.get("files") or {}).get(f"{domain}/{sf}") or {}
    fm = frontmatter or {}
    doc_type = entry.get("doc_type") or infer_doc_type(domain, sf, fm)
    module = entry.get("module") or infer_module(domain, sf, fm)
    applicable_version = (entry.get("applicable_version")
                          or fm.get("applicable_version")
                          or defaults.get("applicable_version")
                          or DEFAULT_APPLICABLE_VERSION)
    owner = entry.get("owner") or defaults.get("owner") or DEFAULT_OWNER
    return {
        "doc_type": str(doc_type),
        "module": str(module),
        "applicable_version": str(applicable_version),
        "owner": str(owner),
    }

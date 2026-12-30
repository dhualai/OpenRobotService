"""知识库浏览（ORS-716）：后台「数据资源 → 知识库」的只读接口。

读服务器上的 kb 目录（默认 /data/apps/OpenRobotService-Data/kb，可用 KB_DIR 覆盖）：
目录树（只看目录与 .md）、md 原文、图片。
所有路径都是相对 kb 根的相对路径，逐个做穿越校验（resolve 后必须仍在根内）。

图片不走鉴权外的直链：前端把 md 里的相对图片路径改写成 /api/admin/kb/media?path=...，
这样手机端预览时图片和接口同一个域、同一个登录态，不会 401。
"""
import hashlib
import hmac
import logging
import mimetypes
import os
import posixpath
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse

from app.core.config import settings
from app.modules.admin.api.auth import get_current_active_user_from_token
from app.modules.admin.api.kb_scope import KB_DEPT_ID, is_kb_viewer

logger = logging.getLogger(__name__)

# 知识库可见范围见 kb_scope：生产按部门；测试/开发登录即可；超管名单恒放行。
# 前端入口（数据资源 → 知识库）同口径。


def _load_media_secret() -> bytes:
    """媒体签名密钥：KB_MEDIA_SIGN_SECRET 或项目 SECRET_KEY（生产配置强制要求）。

    绝不使用硬编码兜底常量——否则任何人读仓库即可伪造签名、绕过部门校验。
    两者都缺时返回空：媒体签名停用，接口退回「登录 + 部门校验」（图片会拉不出来，
    但不会静默放行）。
    """
    for name, val in (
        ("KB_MEDIA_SIGN_SECRET", os.getenv("KB_MEDIA_SIGN_SECRET")),
        ("SECRET_KEY", getattr(settings, "SECRET_KEY", "")),
    ):
        secret = (val or "").strip()
        if secret:
            return secret.encode("utf-8")
    logger.warning(
        "知识库媒体签名未配置密钥（KB_MEDIA_SIGN_SECRET / SECRET_KEY 均为空），"
        "已停用签名下载；请配置后重启。"
    )
    return b""


_KB_MEDIA_SECRET = _load_media_secret()
_KB_MEDIA_TTL = int(os.getenv("KB_MEDIA_SIGN_TTL_SECONDS", "300"))


def _sign_media(path: str, exp: int) -> str:
    if not _KB_MEDIA_SECRET:
        raise RuntimeError("媒体签名未配置密钥")
    return hmac.new(_KB_MEDIA_SECRET, f"{path}\n{exp}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _media_sig_query(path: str) -> str:
    if not _KB_MEDIA_SECRET:
        return ""
    exp = int(time.time()) + _KB_MEDIA_TTL
    return f"exp={exp}&sig={_sign_media(path, exp)}"


def _verify_media_sig(path: str, exp: int, sig: str) -> bool:
    if not _KB_MEDIA_SECRET or not exp or not sig or exp < int(time.time()):
        return False
    return hmac.compare_digest(sig, _sign_media(path, exp))


async def _optional_user(request: Request) -> Optional[Dict[str, Any]]:
    """尽力识别登录用户（无/无效 token 返回 None），供媒体接口「签名或登录」二选一。"""
    try:
        return await get_current_active_user_from_token(request)
    except HTTPException:
        return None


async def require_media_access(
    request: Request,
    path: str = Query(..., description="相对 kb 根的路径"),
    exp: int = Query(0),
    sig: str = Query(""),
    user: Optional[Dict[str, Any]] = Depends(_optional_user),
) -> None:
    """媒体访问：有效签名直通；否则要求「登录用户 + 知识库可见范围」（Header 或 ?token=）。"""
    if _verify_media_sig(path, exp, sig):
        return
    if user is None:
        raise HTTPException(401, "无效的认证凭据")
    if is_kb_viewer(user):
        return
    raise HTTPException(403, "仅智能规划研究院成员可查看知识库")


def require_kb_department(
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
) -> Dict[str, Any]:
    if is_kb_viewer(user):
        return user
    raise HTTPException(403, "仅智能规划研究院成员可查看知识库")


kb_browse_router = APIRouter(
    prefix="/kb", tags=["admin-kb"],
)

KB_ROOT = Path(os.getenv("KB_DIR") or "/data/apps/OpenRobotService-Data/kb").resolve()

_TEXT_EXT = {".md", ".txt", ".json", ".yaml", ".yml", ".csv"}

# md 里的图片引用（Markdown 语法 / HTML img），用于给 kb_file 响应附带短时签名
_IMG_REF_RE = re.compile(
    r"!\[[^\]]*\]\(([^)\s]+)\)|<img[^>]+src=[\"']([^\"']+)[\"']", re.IGNORECASE)
# 普通链接（如知识补充附录的原件 [文件](media/xxx.docx)）；负向后行忽略图片语法。
_LINK_REF_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")


def _media_sigs_for(text: str, rel_path: str) -> Dict[str, str]:
    """为一篇 md 里引用的库内相对图片/附件签发短时访问 query（前端拼到媒体 URL 上）。"""
    base = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    sigs: Dict[str, str] = {}
    refs = [m.group(1) or m.group(2) or "" for m in _IMG_REF_RE.finditer(text or "")]
    refs += [m.group(1) or "" for m in _LINK_REF_RE.finditer(text or "")]
    for src in refs:
        src = (src or "").strip().strip("<>")
        if not src or src.startswith(("http://", "https://", "//", "data:", "#", "mailto:")):
            continue
        if ":" in src.split("/", 1)[0]:
            continue  # 其它 scheme（clipboard: 等）不签
        norm = posixpath.normpath(posixpath.join(base, src)).lstrip("/")
        if not norm or norm.startswith("../") or norm == ".":
            continue
        virtual = _virt_rel(norm)
        query = _media_sig_query(virtual)
        if query and virtual not in sigs:
            sigs[virtual] = query
    return sigs

# 目录中文名：目录结构是英文的，后台面向业务同事展示要能看懂。
# 车型/品牌名保留原样（XQE、XFL201、VDA5050 这类不翻译）。
DIR_LABELS = {
    # 顶层
    "company": "公司知识",
    "team": "团队知识",
    "industry": "行业知识",
    "project": "项目知识",
    "personal": "个人知识",
    "sink_cards": "工单沉淀",
    # 公司知识
    "product_catalog": "产品目录",
    "vehicle_models": "车型专题",
    "vehicle": "车端资料",
    "common": "通用资料",
    "huarui": "华睿",
    "ksec": "科钛",
    "xmover": "自研车",
    "vehicle_errors": "车端错误码",
    "vehicle_io": "车端 IO",
    "vehicle_motion": "运动控制",
    "vehicle_calibration": "车端标定",
    "vehicle_implementation": "车端实施",
    "vda5050_protocol": "VDA5050 协议",
    "inacs": "iNACS 充电机",
    # 团队知识
    # ORS / USP 保留英文缩写（ORS=服务号、USP=平台名），业务同事认这两个缩写
    "manual": "操作手册",
    "faq": "常见问题",
    "error_codes": "错误码",
    "terminology": "术语表",
    "translation": "翻译表",
    "overview": "模块概览",
    "ui_pages": "页面导航",
    "release_notes": "版本升级须知",
    "diagnosis_cards": "诊断卡",
    "kb_supplement": "知识补充",
    "chat_qa": "对话问答",  # 旧的知识补充落盘目录，仅存量文件；新单写 kb_supplement
    # 诊断卡分域
    "map": "地图",
    "monitor": "监控",
    "peripheral": "外设",
    "robot": "机器人",
    "simulator": "仿真",
    "system": "系统",
    "task": "任务",
    "warehousing": "仓储",
    # 行业知识
    "navigation": "导航规范",
    "standards": "行业标准",
    "market": "行业与市场",
    "products": "产品与选型",
    "dispatch": "运动控制与调度",
    "safety_power_comm": "安全与供电通信",
    "integration": "系统集成",
    "scenarios": "场景解决方案",
    "delivery": "实施与交付",
    "operations": "运维与故障",
    "business": "案例与商务",
    "governance": "知识治理",
    "行业与市场": "行业与市场",
    "术语与指标": "术语与指标",
    "产品与选型": "产品与选型",
    "运动控制与调度": "运动控制与调度",
    "安全与供电通信": "安全与供电通信",
    "系统集成": "系统集成",
    "场景解决方案": "场景解决方案",
    "实施与交付": "实施与交付",
    "运维与故障": "运维与故障",
    "案例与商务": "案例与商务",
    "知识治理": "知识治理",
    # 其他
    "media": "图片",
}

# 文件名中文映射（键为原文件名，区分大小写；查找时再兜底试小写）。
# 车型/型号文档（product_catalog、XQE 目录下）与诊断卡编号（KB-XXX-001）不在此表，保持原名。
FILE_LABELS = {
    # 通用
    "index.md": "目录索引",
    "readme.md": "说明",
    "_README.md": "接入说明（占位）",
    "overview.md": "模块概览",
    # 团队知识 - 服务号
    "manual_ops.md": "服务号平台手册",
    "product_features.md": "产品功能说明",
    # 团队知识 - USP 手册与资料
    "manual.md": "操作手册",
    "product.md": "产品功能",
    "faq.md": "常见问题",
    "faq_custom_robot.md": "自研车常见问题",
    "terminology.md": "术语表",
    "translation.md": "翻译表",
    "usp_enums.md": "USP 枚举中英对照",
    "ui_pages.md": "页面导航",
    # USP 模块概览
    "core_overview.md": "核心模块概览",
    "data_analysis_overview.md": "数据分析概览",
    "device_platform_overview.md": "设备平台概览",
    "license_platform_overview.md": "授权平台概览",
    "map_editor_overview.md": "地图编辑器概览",
    "map_platform_overview.md": "地图平台概览",
    "monitor_platform_overview.md": "监控平台概览",
    "robot_adapter_overview.md": "车辆适配概览",
    "simulator_overview.md": "仿真概览",
    "storage_platform_overview.md": "存储平台概览",
    "taskflow_overview.md": "任务流概览",
    # USP 错误码按系统分册
    "base.md": "错误码·基础",
    "deviceplatform.md": "错误码·设备平台",
    "mapplatform.md": "错误码·地图平台",
    "monitorinternal.md": "错误码·监控内部",
    "monitorplatform.md": "错误码·监控平台",
    "simulatorplatform.md": "错误码·仿真平台",
    "storageplatform.md": "错误码·存储平台",
    "taskflowplatform.md": "错误码·任务流平台",
    "vehicle.md": "错误码·车辆",
    # USP 常见问题
    "现场典型案例复盘.md": "现场典型案例复盘",
    # 公司知识 - 车端
    "inacs_charger_spec.md": "iNACS 充电机规格",
    "cheduan_errors.md": "车端错误码",
    "io_definitions.md": "IO 定义",
    "vda5050_protocol.md": "VDA5050 协议",
    "vehicle_calibration.md": "车端标定手册",
    "cheduan_implementation.md": "车端实施手册",
    "ep_localization.md": "EP 定位",
    "pms_mapping.md": "PMS 映射",
    "xfl201_implementation.md": "XFL201 实施手册",
    "xna_implementation.md": "XNA 实施手册",
    "xqe_implementation.md": "XQE 实施手册",
    "motion_control_errors.md": "运动控制错误码",
    "vda5050_params.md": "VDA5050 参数",
    "VDA5050-V2.1.0-2025-01-1.md": "VDA5050 协议 V2.1.0",
    # 行业知识标准
    "agv_navigation.md": "AGV 导航规范",
    "gbt30029_2023_agv_design.md": "GB/T 30029-2023 AGV 设计",
    "gbt30030_2023_agv_terminology.md": "GB/T 30030-2023 AGV 术语",
    "gbt45750_2025_agv_safety.md": "GB/T 45750-2025 AGV 安全",
}


# 入库时为防重名给文件名加的 UUID 尾巴（工单707_a1e88289-665.md），展示时去掉。
# 不改真实文件名——它参与入库去重与 source_file 溯源。
_UUID_TAIL = re.compile(r"_[0-9a-f]{8}-[0-9a-f]{3}$", re.I)


_CARD_FILE = re.compile(r"^KB-[A-Z]+-\d+\.md$", re.I)
_ARTICLE_FILE = re.compile(r"^\d{2}_.+\.md$")


def _card_title(p: Path) -> str:
    """诊断卡取人类可读标题（KB-MAP-001 这种编号顾名思义不了）。

    卡片的 frontmatter 里有 `title:` 字段（如「应用地图时提示失败」），优先用它；
    没有就退回正文 H1。只读文件头部，取不到返回空（调用方回退编号）。
    """
    try:
        with open(p, encoding="utf-8") as fh:
            head = fh.read(1500)
    except OSError:
        return ""
    m = re.search(r"^title:\s*(.+)$", head, re.M)
    if m:
        return m.group(1).strip().strip("\"'")[:60]
    m = re.search(r"^#\s+(.+)$", head, re.M)
    return m.group(1).strip()[:60] if m else ""


def _article_title(p: Path) -> str:
    """行业知识点文章取正文 H1 作为前端展示名（去掉 01_ 编号和 .md）。"""
    try:
        with open(p, encoding="utf-8") as fh:
            head = fh.read(1200)
    except OSError:
        return ""
    m = re.search(r"^#\s+(.+)$", head, re.M)
    return m.group(1).strip()[:100] if m else ""


def _label(name: str) -> str:
    """展示名：映射表（先原样、再小写）→ 去掉 UUID 尾巴 → 原名兜底。"""
    if name in DIR_LABELS:
        return DIR_LABELS[name]
    if name in FILE_LABELS:
        return FILE_LABELS[name]
    if name.lower() in FILE_LABELS:
        return FILE_LABELS[name.lower()]
    base = name[:-3] if name.lower().endswith(".md") else name
    return _UUID_TAIL.sub("", base) or name


def _skip_dir(name: str) -> bool:
    """内部目录/备份目录与纯图片目录不展示（图片在 md 预览里看）。

    `_backup`（旧手册/旧 media 备份）与 `_meta`（kb_manifest.json 治理元数据）
    是知识库治理工具链的内部目录，不属于业务知识内容，不能出现在前端目录树。
    """
    return (name.startswith(".") or name.startswith("_")
            or name == "media" or "_bak_" in name)


# 顶层虚拟目录：补充知识物理落在 team/kb_supplement（team 域入库，sub_domain=kb_supplement；
# 顶层目录不在 KB_DOMAINS 里，不会被入库），前端展示成与五个领域、工单沉淀并列的第七项。
VIRTUAL_TOP = {"kb_supplement": "team/kb_supplement"}
VIRTUAL_TOP_REV = {v: k for k, v in VIRTUAL_TOP.items()}


def _real_rel(rel: str) -> str:
    """前端虚拟路径 → 物理相对路径（kb_supplement/x → team/kb_supplement/x）。"""
    rel = (rel or "").strip().lstrip("/")
    head, _, rest = rel.partition("/")
    real = VIRTUAL_TOP.get(head)
    if not real:
        return rel
    return f"{real}/{rest}" if rest else real


def _virt_rel(real_rel: str) -> str:
    """物理相对路径 → 前端虚拟路径（team/kb_supplement/x → kb_supplement/x）。"""
    for virt, real in VIRTUAL_TOP.items():
        if real_rel == real:
            return virt
        if real_rel.startswith(real + "/"):
            return virt + real_rel[len(real):]
    return real_rel


def _resolve(rel: str) -> Path:
    """相对路径 → 绝对路径，越界一律 400。虚拟顶层目录先映射到物理路径。"""
    rel = _real_rel(rel)
    p = (KB_ROOT / rel).resolve()
    if ".usp-release-history" in Path(rel).parts or ".usp-release-history" in p.parts:
        raise HTTPException(status_code=403, detail="内部 Release 变更快照仅可从版本历史接口查看")
    if p != KB_ROOT and KB_ROOT not in p.parents:
        raise HTTPException(status_code=400, detail="非法路径")
    return p


def _count_md(d: Path) -> int:
    n = 0
    for root, _, files in os.walk(d):
        n += sum(1 for f in files if f.endswith(".md"))
    return n


@kb_browse_router.get("", summary="知识库根信息", dependencies=[Depends(require_kb_department)])
def kb_root_info() -> Dict[str, Any]:
    if not KB_ROOT.exists():
        raise HTTPException(status_code=500, detail=f"知识库目录不存在: {KB_ROOT}")
    return {"code": 0, "data": {"root": str(KB_ROOT), "md_count": _count_md(KB_ROOT)}}


def _crumbs(rel: str) -> List[Dict[str, str]]:
    """面包屑（中文）：知识库 / 公司知识 / 产品目录。"""
    out: List[Dict[str, str]] = [{"label": "知识库", "path": ""}]
    acc = ""
    for part in (rel.split("/") if rel else []):
        acc = f"{acc}/{part}" if acc else part
        out.append({"label": _label(part), "path": acc})
    return out


@kb_browse_router.get("/tree", summary="目录树（只看目录与 md）",
                      dependencies=[Depends(require_kb_department)])
def kb_tree(path: str = Query("", description="相对 kb 根的目录路径")) -> Dict[str, Any]:
    d = _resolve(path)
    if not d.exists():
        raise HTTPException(status_code=404, detail="目录不存在")
    if not d.is_dir():
        raise HTTPException(status_code=400, detail="不是目录")

    dirs: List[Dict[str, Any]] = []
    files: List[Dict[str, Any]] = []
    try:
        entries = sorted(d.iterdir(), key=lambda x: (not x.is_dir(), _label(x.name)))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail="无权限读取") from e

    for e in entries:
        if e.name.startswith("."):
            continue  # .ingest_state 等内部状态目录不展示
        if e.is_dir() and _skip_dir(e.name):
            continue  # 备份目录与 media 不展示
        if e.is_dir() and e.relative_to(KB_ROOT).as_posix() in VIRTUAL_TOP_REV:
            continue  # 该目录已提升为顶层虚拟目录（如 知识补充），不在父级重复出现
        rel = _virt_rel(e.relative_to(KB_ROOT).as_posix())
        if e.is_dir():
            dirs.append({"name": e.name, "label": _label(e.name), "path": rel,
                         "md_count": _count_md(e)})
        elif e.suffix.lower() == ".md":
            label = _label(e.name)
            if _CARD_FILE.match(e.name):
                title = _card_title(e)
                if title:
                    label = title
            elif _ARTICLE_FILE.match(e.name):
                title = _article_title(e)
                if title:
                    label = title
            files.append({"name": e.name, "label": label, "path": rel,
                          "size": e.stat().st_size})

    # 顶层补一个「知识补充」（物理在 team/kb_supplement），与五个领域、工单沉淀并列
    if not (path or "").strip("/"):
        for virt, real in VIRTUAL_TOP.items():
            real_dir = KB_ROOT / real
            if real_dir.is_dir():
                dirs.append({"name": virt, "label": _label(virt), "path": virt,
                             "md_count": _count_md(real_dir)})
        dirs.sort(key=lambda x: x["label"])
    return {"code": 0, "data": {"path": path, "crumbs": _crumbs(path),
                                "dirs": dirs, "files": files}}


@kb_browse_router.get("/file", summary="读取 md 原文",
                      dependencies=[Depends(require_kb_department)])
def kb_file(path: str = Query(..., description="md 相对路径")) -> Dict[str, Any]:
    p = _resolve(path)
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    if p.suffix.lower() not in _TEXT_EXT:
        raise HTTPException(status_code=400, detail="不支持的文件类型")
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = p.read_text(encoding="utf-8", errors="replace")
    return {"code": 0, "data": {
        "path": _virt_rel(p.relative_to(KB_ROOT).as_posix()),
        "name": p.name,
        "label": (_article_title(p) if _ARTICLE_FILE.match(p.name) else "") or _label(p.name),
        "size": p.stat().st_size,
        "content": text,
        # 库内图片短时签名（<img> 带不了 Authorization 头，且不能把 JWT 拼进 URL）
        "media_sigs": _media_sigs_for(text, p.relative_to(KB_ROOT).as_posix()),
    }}


@kb_browse_router.get("/media", summary="读取 kb 目录内图片/附件",
                      dependencies=[Depends(require_media_access)])
def kb_media(path: str = Query(..., description="相对 kb 根的路径")):
    p = _resolve(path)
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
    return FileResponse(p, media_type=mime, filename=p.name,
                        headers={"Cache-Control": "private, max-age=86400"})

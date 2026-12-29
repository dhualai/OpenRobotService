"""知识库可见范围配置（与知识补充共用）。

生产（APP_ENV=production 且 PORT=8400）默认只给「智能规划研究院」；
测试/开发环境放开给所有登录用户（测试环境只有研发可见，不需要部门限制）。
可用环境变量覆盖：

- KB_SUPPLEMENT_DEPT_ID：部门 ID（默认兼容新旧两个「智能规划研究院」部门，支持逗号/分号/空格分隔多个）
- KB_PERMISSION_MODE=dept|open：强制收紧/放开（优先于环境推断）

背景：2026-12-23 组织架构调整后，生产新建了
「研发线/通用研究院/智能规划研究院」(26c24e4f-c44a-4e60-9d9f-1419b1df2da6)，
原部门「智能规划研究院」(34555bff-3321-4628-9a21-31d3beb5a0d0) 下已无人员。
默认同时认可这两个 ID，避免再次因组织架构调整导致知识库不可见。
"""
import os
import re
from typing import Any, Dict

from app.core.config import settings

_LEGACY_KB_DEPT_ID = "34555bff-3321-4628-9a21-31d3beb5a0d0"
_CURRENT_KB_DEPT_ID = "26c24e4f-c44a-4e60-9d9f-1419b1df2da6"
DEFAULT_KB_DEPT_IDS = (_LEGACY_KB_DEPT_ID, _CURRENT_KB_DEPT_ID)


def _parse_dept_ids(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return DEFAULT_KB_DEPT_IDS
    values = tuple(dict.fromkeys(part.strip() for part in re.split(r"[,;，；\s]+", raw) if part.strip()))
    return values or DEFAULT_KB_DEPT_IDS


KB_DEPT_IDS = _parse_dept_ids(os.getenv("KB_SUPPLEMENT_DEPT_ID"))
# 兼容旧代码/测试的单值别名。
KB_DEPT_ID = KB_DEPT_IDS[0]

# 知识库永久超级名单（姓名 / 用户名）：不受部门与环境限制，知识库相关功能全权限。
# 胡健楠（生产）与风味茄子（测试号）是同一人；可用 KB_SUPERUSERS 扩展。
KB_SUPERUSERS = {
    x.strip() for x in os.getenv("KB_SUPERUSERS", "胡健楠,风味茄子").split(",") if x.strip()
}


def is_kb_department(department_id: Any) -> bool:
    return str(department_id or "") in KB_DEPT_IDS


def is_kb_superuser(user: Dict[str, Any]) -> bool:
    names = {str(user.get("name") or ""), str(user.get("username") or "")}
    return bool(names & KB_SUPERUSERS)


def kb_dept_only() -> bool:
    """当前环境是否只允许知识库部门访问。"""
    mode = (os.getenv("KB_PERMISSION_MODE") or "").strip().lower()
    if mode in ("open", "all"):
        return False
    if mode in ("dept", "strict"):
        return True
    # 默认只在「生产环境 + 生产端口」收紧；测试环境（9400）与本地开发放开
    app_env = str(getattr(settings, "APP_ENV", "")).strip().lower()
    try:
        port = int(getattr(settings, "PORT", 0) or 0)
    except (TypeError, ValueError):
        port = 0
    return app_env in ("production", "prod") and port == 8400


def is_kb_viewer(user: Dict[str, Any]) -> bool:
    """超级名单/admin 直通；非生产环境登录即放行；生产环境要求部门匹配。"""
    if is_kb_superuser(user):
        return True
    if "admin" in (user.get("permissions") or []):
        return True
    if not kb_dept_only():
        return True
    return is_kb_department(user.get("department_id"))

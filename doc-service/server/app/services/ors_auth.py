from __future__ import annotations

"""账号统一通道：把摇人吧的登录态接进来。

本服务不再有本地账密登录（``POST /api/v1/auth/login`` 已关闭）。
请求带 ``Authorization: Bearer <摇人吧 access_token>`` 时，由本模块服务端到服务端
调摇人吧 ``GET {ORS_BASE_URL}/api/auth/me`` 校验，再按下面的规则落到本地 User/Grant。

文档账户名取 ``external_credentials.usp.username``（有值且不是掩码 ``-``）。
没有 USP 用户名时才用摇人吧 ``username``。旧数据按这个账户名对上。

* 库里已有同 username 的用户行 → **原样沿用**其 role 与 Grant。
  唯一提权：历史 role 是只读（guest）而摇人吧侧已授予 ``frontend:kb:write`` 时，
  角色升为 engineer，不附带任何模块写授权（否则先登录、后加权限码的人会永远停在 guest）。
  ``frontend:kb:admin``（超级管理员）不把已有角色提成 admin。
* 没有历史行 → 按摇人吧权限码映射建档：
  - 权限含 ``admin``（摇人吧 admin 账号）→ role=admin，两产品 product_all + write
  - ``frontend:kb:write`` → role=engineer，加入两产品，不建写授权；模块写权限由文档管理员手工加
  - ``frontend:kb:admin`` 不映射为文档管理员
  - 其他已登录用户 → role=guest，两产品 product_all + read（只读）
"""

import logging
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import Session

from app.infra.models import Grant, User, UserProduct
from app.policy import Principal
from app.services import auth as auth_svc
from app.services.names import allocate_unique_name, taken_labels
from app.settings import get_settings

log = logging.getLogger("topo.ors_auth")

PRODUCTS = ("usp", "ors")
_VERIFY_TIMEOUT = 5.0
KB_WRITE_PERMISSION = "frontend:kb:write"


@dataclass(frozen=True)
class OrsUser:
    username: str
    name: str
    permissions: tuple[str, ...]


def _perm_matches(user_perm: str, required: str) -> bool:
    """用户权限串是否覆盖所需权限：按冒号分段，段数须一致，
    **用户串中的 ``*`` 段匹配任意段**（与摇人吧 ``hasPermission`` 同口径）。"""
    got = [s for s in (user_perm or "").split(":") if s]
    want = [s for s in required.split(":") if s]
    if not got or len(got) != len(want):
        return False
    return all(g == "*" or g == w for g, w in zip(got, want))


def _perm_matches_any(permissions: tuple[str, ...], required: str) -> bool:
    perms = [str(p) for p in (permissions or ())]
    if "*" in perms:  # 与摇人吧一致：通配权限直达
        return True
    return any(_perm_matches(p, required) for p in perms)


def is_ors_admin(permissions: tuple[str, ...]) -> bool:
    return _perm_matches_any(permissions, "admin")


def has_kb_write(permissions: tuple[str, ...]) -> bool:
    return _perm_matches_any(permissions, KB_WRITE_PERMISSION)


def doc_username(data: dict) -> str:
    """文档系统用的账户名。配了 USP 用户名就用它，密码掩码不当成账户名。"""
    creds = data.get("external_credentials")
    if isinstance(creds, dict):
        usp = creds.get("usp")
        if isinstance(usp, dict):
            raw = usp.get("username")
            if isinstance(raw, str):
                name = raw.strip()
                if name and name != "-":
                    return name
    return str(data.get("username") or "").strip()


def verify_ors_token(token: str) -> OrsUser | None:
    """调摇人吧校验 token。任何失败（网络/超时/非 200/脏响应）都返回 None，不向外抛。"""
    if not token:
        return None
    url = get_settings().ors_base_url.rstrip("/") + "/api/auth/me"
    try:
        resp = httpx.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=_VERIFY_TIMEOUT,
        )
    except Exception as exc:  # 网络不通/超时一律按未登录处理
        log.warning("ors auth verify failed: %s", exc.__class__.__name__)
        return None
    if resp.status_code != 200:
        return None
    try:
        data = resp.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    username = doc_username(data)
    if not username:
        return None
    perms = data.get("permissions")
    if not isinstance(perms, list):
        perms = []
    return OrsUser(
        username=username,
        name=str(data.get("name") or "").strip(),
        permissions=tuple(str(p) for p in perms),
    )


def role_for(permissions: tuple[str, ...]) -> str:
    """摇人吧 admin 账号仍是文档管理员。超级管理员的 kb:admin 码不升权。"""
    if is_ors_admin(permissions):
        return "admin"
    if has_kb_write(permissions):
        return "engineer"
    return "guest"


def _set_product_perm(db: Session, username: str, product: str, perm: str) -> None:
    """把某产品的 ``product_all`` 授权置为指定权限（不存在则建）。"""
    row = (
        db.query(Grant)
        .filter(
            Grant.username == username,
            Grant.product == product,
            Grant.kind == "product_all",
            Grant.resource_id == "",
        )
        .one_or_none()
    )
    if row is None:
        db.add(
            Grant(
                username=username,
                product=product,
                kind="product_all",
                resource_id="",
                perm=perm,
            )
        )
        return
    row.perm = perm


def _upgrade_readonly(db: Session, row: User, user: OrsUser) -> None:
    """guest 拿到写权限码时升为 engineer，不附带模块写授权。

    ``frontend:kb:admin`` 不把已有账号提成文档管理员。
    摇人吧 admin 账号若历史角色是 guest，升为 admin 并给予整产品写授权。
    其余角色原样保留，不降级、不改写已有 Grant。
    """
    target = role_for(user.permissions)
    if row.role != "guest" or target == "guest":
        return
    new_role = target
    log.info("upgrade user %s: %s -> %s", row.username, row.role, new_role)
    row.role = new_role
    if new_role != "admin":
        return
    for product in PRODUCTS:
        _set_product_perm(db, row.username, product, "write")


def _unique_display_name(db: Session, user: OrsUser, base: str) -> str | None:
    """显示名来自摇人吧姓名。撞上别人正在用的名字时从 2 递增，账户名不动。"""
    shown = allocate_unique_name(base, taken_labels(db, user.username))
    return shown or None


def provision(db: Session, user: OrsUser) -> User:
    """确保本地有该用户。已有行沿用 role/Grant（只读账号可被权限码提权），新行按权限码映射建档。

    已写上的显示名保持原样。只有新建，或旧行还没有显示名时，才按摇人吧姓名避开重名。
    """
    row = db.get(User, user.username)
    if row:
        if user.name and not (row.display_name or "").strip():
            row.display_name = _unique_display_name(db, user, user.name)
        _upgrade_readonly(db, row, user)
        return row
    role = role_for(user.permissions)
    row = User(
        username=user.username,
        password_hash="",
        role=role,
        display_name=_unique_display_name(db, user, user.name or user.username),
    )
    db.add(row)
    db.flush()
    for product in PRODUCTS:
        db.add(UserProduct(username=user.username, product=product))
        if role == "engineer":
            continue
        db.add(
            Grant(
                username=user.username,
                product=product,
                kind="product_all",
                resource_id="",
                perm="write" if role == "admin" else "read",
            )
        )
    return row


def principal_from_ors(db: Session, bearer: str | None) -> Principal | None:
    """从 ``Authorization: Bearer <token>`` 解析出本地 Principal；失败返回 None。"""
    if not bearer or not bearer.startswith("Bearer "):
        return None
    token = bearer.removeprefix("Bearer ").strip()
    if not token:
        return None
    user = verify_ors_token(token)
    if not user:
        return None
    provision(db, user)
    return auth_svc.load_principal(db, user.username, via="ors")

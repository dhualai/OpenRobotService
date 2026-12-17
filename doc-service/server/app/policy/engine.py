from __future__ import annotations

from dataclasses import dataclass

ROLES = ("admin", "engineer", "tester", "pm", "pjm", "supervisor", "guest")
STAFF_ROLES = frozenset({"admin", "engineer", "tester"})
DOC_EDITOR_ROLES = frozenset({"admin", "engineer", "tester", "pm", "pjm"})
REQ_EDITOR_ROLES = frozenset({"admin", "engineer", "pm", "pjm"})
REQ_COMMENT_ROLES = frozenset({"admin", "engineer", "tester", "pm", "pjm"})
# 功能文档默认不可读，要管理员授读或授写。测试工程师仍默认可读未加密模块。
MODULE_GRANT_ROLES = frozenset({"guest", "engineer", "pm", "pjm"})
PRODUCT_H2 = frozenset({"新增内容", "修复内容", "备注"})


@dataclass(frozen=True)
class Principal:
    username: str
    role: str
    products: frozenset[str]
    grants: frozenset[tuple[str, str, str]]  # product, kind, resource_id
    name: str = ""
    via: str = "session"  # session | agent
    reads: frozenset[tuple[str, str, str]] = frozenset()  # 只读授权，不含写


@dataclass(frozen=True)
class ModuleView:
    id: str
    product: str
    encrypted: bool
    admin_protected: bool
    parent_id: str | None
    kind: str
    domain: str | None = None


def _full_access(p: Principal) -> bool:
    """管理员。部门主管已取消，库里若还留着这个角色，权限与管理员相同。"""
    return p.role in ("admin", "supervisor")


def _has_product(p: Principal, product: str) -> bool:
    if _full_access(p):
        return True
    return product in p.products


def _covers(bag: frozenset[tuple[str, str, str]], product: str, module_id: str, domain: str | None) -> bool:
    if (product, "product_all", "") in bag or (product, "product_all", "*") in bag:
        return True
    if (product, "module", module_id) in bag:
        return True
    return bool(domain) and (product, "domain", domain) in bag


def _write_all(p: Principal, product: str) -> bool:
    if _full_access(p):
        return True
    return (product, "product_all", "") in p.grants or (product, "product_all", "*") in p.grants


def _module_write(p: Principal, product: str, module_id: str, domain: str | None) -> bool:
    if p.role == "guest":
        return False
    return _covers(p.grants, product, module_id, domain) or _write_all(p, product)


def _module_read(p: Principal, product: str, module_id: str, domain: str | None) -> bool:
    """访客只能按单个模块授读，不能靠整产品或整域。"""
    if p.role == "guest":
        return (product, "module", module_id) in p.reads
    return _covers(p.reads, product, module_id, domain)


def can_view_product(p: Principal | None, product: str) -> bool:
    if not p:
        return False
    return _has_product(p, product)


def can_browse_module(p: Principal | None, m: ModuleView) -> bool:
    """讨论区不走这里。功能文档：访客和开发者、项目经理默认不可读。

    访客的读授权盖不住加密文档，也不能靠写授权看文档。
    """
    if not p or not _has_product(p, m.product):
        return False
    if _full_access(p):
        return True
    if p.role == "guest" and m.encrypted:
        return False
    if _module_write(p, m.product, m.id, m.domain):
        return True
    if _module_read(p, m.product, m.id, m.domain):
        return True
    if p.role in MODULE_GRANT_ROLES:
        return False
    return not m.encrypted


def can_edit_module_content(p: Principal | None, m: ModuleView) -> bool:
    if not p or not _has_product(p, m.product):
        return False
    if _full_access(p):
        return True
    if p.role not in DOC_EDITOR_ROLES or p.role in ("pm", "pjm"):
        return False
    return _module_write(p, m.product, m.id, m.domain)


def can_edit_lifecycle(p: Principal | None, m: ModuleView) -> bool:
    return can_edit_module_content(p, m)


def can_edit_board(p: Principal | None, product: str) -> bool:
    """顶层（ALL）拓扑：管理员 / 主管 / 产品 ALL。具体板见 topology.can_edit_board_rel。"""
    if not p:
        return False
    if not _full_access(p) and p.role not in ("engineer", "tester"):
        return False
    if not _has_product(p, product):
        return False
    return _write_all(p, product)


def can_delete(p: Principal | None) -> bool:
    """Role may delete modules/versions they can edit (protection is checked separately)."""
    if not p:
        return False
    return _full_access(p) or p.role in ("engineer", "tester")


def can_protect(p: Principal | None) -> bool:
    return bool(p) and _full_access(p)


def can_delete_module(p: Principal | None, m: ModuleView) -> bool:
    if not p:
        return False
    if m.kind in ("product_hub", "product_release"):
        return False
    if m.kind == "metrics" and m.id == f"{m.product}_metrics":
        return False
    if m.admin_protected:
        return False
    return can_edit_module_content(p, m)


def can_delete_module_version(p: Principal | None, m: ModuleView, *, version_protected: bool) -> bool:
    if not p:
        return False
    if m.kind in ("product_hub", "product_release"):
        return False
    if m.kind == "metrics" and m.id == f"{m.product}_metrics":
        return False
    if version_protected:
        return False
    return can_edit_module_content(p, m)


def can_mutate_entity(p: Principal | None, m: ModuleView, *, entity_protected: bool = False) -> bool:
    if not p:
        return False
    return can_edit_module_content(p, m) or (
        _full_access(p) and _has_product(p, m.product)
    )


def can_create_version(p: Principal | None, product: str) -> bool:
    if not p or not _has_product(p, product):
        return False
    return _full_access(p) or p.role == "engineer"


def can_publish_version(p: Principal | None, product: str) -> bool:
    return can_create_version(p, product)


def can_edit_release_covers(p: Principal | None, product: str, is_dev: bool) -> bool:
    if not can_create_version(p, product):
        return False
    if is_dev:
        return True
    return p is not None and _full_access(p)


def can_edit_release_lifecycle(p: Principal | None, product: str) -> bool:
    if not p or not _has_product(p, product):
        return False
    return _full_access(p) or p.role == "tester"


def can_edit_product_field(p: Principal | None, field: str) -> bool:
    if not p:
        return False
    if _full_access(p):
        return True
    return field in PRODUCT_H2 and p.role in DOC_EDITOR_ROLES


def can_log_hours(p: Principal | None, product: str) -> bool:
    if not p or not (_full_access(p) or p.role in STAFF_ROLES):
        return False
    return _has_product(p, product)


def can_read_requirements(p: Principal | None) -> bool:
    """项目经理、产品经理默认可读全部需求。访客不可以。开发者仍可读需求。"""
    if not p:
        return False
    if _full_access(p):
        return True
    return p.role in ("engineer", "tester", "pm", "pjm")


def can_edit_requirements(p: Principal | None) -> bool:
    if not p:
        return False
    return _full_access(p) or p.role in REQ_EDITOR_ROLES


def can_edit_requirement(p: Principal | None, created_by: str) -> bool:
    if not can_edit_requirements(p) or p is None:
        return False
    if _full_access(p):
        return True
    return p.username == created_by


def can_delete_requirement(p: Principal | None, created_by: str) -> bool:
    return can_edit_requirement(p, created_by)


def can_link_requirements(p: Principal | None) -> bool:
    return bool(p and (_full_access(p) or p.role == "engineer"))


def can_comment_requirement(p: Principal | None) -> bool:
    if not p:
        return False
    return _full_access(p) or p.role in REQ_COMMENT_ROLES


def can_manage_users(p: Principal | None) -> bool:
    return bool(p and _full_access(p))


def redact_title(p: Principal | None, m: ModuleView, title: str | None) -> str | None:
    if can_browse_module(p, m):
        return title
    return None

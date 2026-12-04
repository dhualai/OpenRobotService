"""双树目录加载器。

优先从责任双树三张表（resp_trees / resp_nodes / resp_node_links）加载技能树与组织树；
当库中尚未落入 resp_trees 数据时，自动兼容回退到旧表（module_tree_nodes + departments）。

口径约束：
- 仅 `link_type='solid'` 的活跃用户进入技能取人与组织硬池；`dotted` 虚线只记录不进取人池。
- 组织节点上的 `vehicle_models` 自动解析为车型锚点映射 `vehicle_map`（车型 → 组织节点 id）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.domains import (
    DEPT_DOMAIN,
    DOMAINS,
    PRODUCT_DOMAIN,
)

_VEHICLE_SPLIT_RE = re.compile(r"[、,，/;\s]+")
_ROLE_ORDER = {"specialist": 0, "owner": 1, "member": 2, "leader": 3}

# 内存缓存：与 engineers_sync 一致，由 reload / 写树操作主动失效，辅以 TTL 兜底
_catalog_cache: Optional["Catalog"] = None
_catalog_ts: Optional[float] = None
_CATALOG_TTL = 600.0  # 10 分钟


@dataclass
class SkillLeaf:
    id: str
    product: str
    iface: str
    name: str
    keywords: list[str]
    anchor: str
    engineer_ids: list[str]
    domain: str
    description: str = ""
    path: str = ""
    role_by_user: dict[str, str] = field(default_factory=dict)
    dotted_engineer_ids: list[str] = field(default_factory=list)
    node_kind: str = "leaf"

    @property
    def parent_name(self) -> str:
        return self.iface or self.product

    def effective_engineer_ids(self) -> list[str]:
        """取人名单：同节点同时有专人/负责人和领导时，优先取非领导；仅挂领导时才返回领导。"""
        if not self.engineer_ids:
            return []
        non_leaders = [
            uid for uid in self.engineer_ids
            if self.role_by_user.get(uid, "specialist") != "leader"
        ]
        return non_leaders if non_leaders else list(self.engineer_ids)


@dataclass
class OrgNode:
    id: str
    name: str
    domain: str
    profile_text: str
    member_ids: list[str]
    company_name: str = ""
    path: str = ""
    vehicle_models: list[str] = field(default_factory=list)
    owner_ids: list[str] = field(default_factory=list)
    dotted_member_ids: list[str] = field(default_factory=list)


@dataclass
class Catalog:
    leaves: list[SkillLeaf] = field(default_factory=list)
    departments: list[OrgNode] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    org_forest: object | None = None
    vehicle_map: dict[str, str] = field(default_factory=dict)
    source: str = "legacy"

    def leaves_in(self, domain: str) -> list[SkillLeaf]:
        return [leaf for leaf in self.leaves if leaf.domain == domain]

    def departments_in(self, domain: str) -> list[OrgNode]:
        return [node for node in self.departments if node.domain == domain]

    def name_of(self, user_id: str) -> str:
        return self.names.get(user_id) or user_id


def parse_vehicle_models(raw: Optional[str]) -> list[str]:
    """把组织节点上「XSC121、XS081」形式的车型串切分为规范列表。"""
    text = (raw or "").strip()
    if not text:
        return []
    out: list[str] = []
    seen: Set[str] = set()
    for part in _VEHICLE_SPLIT_RE.split(text):
        token = part.strip()
        if token and token not in seen:
            seen.add(token)
            out.append(token)
    return out


def _build_node_paths(
    nodes_by_id: Dict[int, object],
) -> Tuple[Dict[int, str], Dict[int, List[str]]]:
    """计算每个节点的所属域和自域向下的路径段。"""
    domain_of: Dict[int, str] = {}
    path_parts: Dict[int, List[str]] = {}
    for nid, node in nodes_by_id.items():
        chain: List[str] = []
        cur = node
        seen: Set[int] = set()
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            chain.append((cur.name or "").strip())
            pid = cur.parent_id
            cur = nodes_by_id.get(pid) if pid is not None else None
        chain.reverse()
        domain_of[nid] = chain[0] if chain else ""
        path_parts[nid] = chain
    return domain_of, path_parts


def _load_from_resp_trees(
    db,
    names: Dict[str, str],
    dept_profiles_by_name: Dict[str, str],
) -> Optional[Catalog]:
    """从 resp_trees / resp_nodes / resp_node_links 装载双树目录。无有效节点时返回 None。"""
    from app.models.resp_tree import RespNode, RespNodeLink, RespTree

    trees = db.query(RespTree).all()
    if not trees:
        return None
    tree_by_kind = {t.kind: t for t in trees}
    skill_tree = tree_by_kind.get("skill")
    org_tree = tree_by_kind.get("org")
    if skill_tree is None and org_tree is None:
        return None

    all_nodes = (
        db.query(RespNode)
        .filter(RespNode.is_deleted.is_(False))
        .order_by(RespNode.sort_order, RespNode.id)
        .all()
    )
    if not all_nodes:
        return None

    skill_nodes = [n for n in all_nodes if skill_tree and n.tree_id == skill_tree.id]
    org_nodes = [n for n in all_nodes if org_tree and n.tree_id == org_tree.id]
    if not skill_nodes and not org_nodes:
        return None

    node_ids = [n.id for n in all_nodes]
    links = (
        db.query(RespNodeLink)
        .filter(RespNodeLink.node_id.in_(node_ids))
        .all()
    )
    solid_links_by_node: Dict[int, List[Tuple[str, str]]] = {}
    dotted_links_by_node: Dict[int, List[str]] = {}
    for link in links:
        uid = (link.user_id or "").strip()
        if not uid or uid not in names:
            continue
        if (link.link_type or "solid").strip().lower() == "dotted":
            dotted_links_by_node.setdefault(link.node_id, []).append(uid)
        else:
            role = (link.role or "member").strip().lower()
            solid_links_by_node.setdefault(link.node_id, []).append((uid, role))

    # ── 1. 构建技能树叶子 / 能力节点 ──
    skill_by_id = {n.id: n for n in skill_nodes}
    skill_children: Dict[Optional[int], List[object]] = {}
    for n in skill_nodes:
        skill_children.setdefault(n.parent_id, []).append(n)
    skill_domain_of, skill_paths = _build_node_paths(skill_by_id)

    leaves: List[SkillLeaf] = []
    for n in skill_nodes:
        if n.parent_id is None:
            continue  # 域根节点本身不是技能叶子
        domain = skill_domain_of.get(n.id, "")
        if not domain:
            continue
        raw_solid = solid_links_by_node.get(n.id, [])
        has_children = bool(skill_children.get(n.id))
        # 既有子节点又没挂人的纯分组目录跳过，保持候选精炼
        if has_children and not raw_solid:
            continue

        # 按角色优先级排序去重
        raw_solid_sorted = sorted(
            raw_solid,
            key=lambda item: (_ROLE_ORDER.get(item[1], 9), names.get(item[0], item[0])),
        )
        eng_ids: List[str] = []
        role_by_user: Dict[str, str] = {}
        for uid, role in raw_solid_sorted:
            if uid not in role_by_user:
                eng_ids.append(uid)
                role_by_user[uid] = role

        parts = skill_paths.get(n.id, [])
        sub_parts = parts[1:] if len(parts) > 1 else parts
        product = sub_parts[0] if sub_parts else domain
        iface = sub_parts[-2] if len(sub_parts) >= 2 else ""
        full_path = " / ".join(sub_parts)
        kws = [str(k).strip() for k in (n.keywords or []) if str(k).strip()]
        desc = (n.description or "").strip()
        anchor = (n.anchor or "").strip() or desc

        leaves.append(SkillLeaf(
            id=str(n.id),
            product=product,
            iface=iface,
            name=(n.name or "").strip(),
            keywords=kws,
            anchor=anchor,
            engineer_ids=eng_ids,
            domain=domain,
            description=desc,
            path=full_path,
            role_by_user=role_by_user,
            dotted_engineer_ids=list(dict.fromkeys(dotted_links_by_node.get(n.id, []))),
            node_kind=(n.node_kind or "leaf").strip(),
        ))

    # ── 2. 构建组织树节点 + 车型锚点 ──
    org_by_id = {n.id: n for n in org_nodes}
    org_children: Dict[Optional[int], List[object]] = {}
    for n in org_nodes:
        org_children.setdefault(n.parent_id, []).append(n)
    org_domain_of, org_paths = _build_node_paths(org_by_id)

    def _collect_subtree_members(root_id: int) -> Tuple[List[str], List[str], List[str]]:
        """汇总本组织节点及子孙节点的 solid 成员、owner/leader、dotted 成员。"""
        solid_map: Dict[str, str] = {}
        dotted_set: List[str] = []
        stack = [root_id]
        visited: Set[int] = set()
        while stack:
            cur_id = stack.pop()
            if cur_id in visited:
                continue
            visited.add(cur_id)
            for uid, role in solid_links_by_node.get(cur_id, []):
                prev = solid_map.get(uid)
                if prev is None or _ROLE_ORDER.get(role, 9) < _ROLE_ORDER.get(prev, 9):
                    solid_map[uid] = role
            for uid in dotted_links_by_node.get(cur_id, []):
                if uid not in dotted_set:
                    dotted_set.append(uid)
            for child in org_children.get(cur_id, []):
                stack.append(child.id)
        member_ids = sorted(solid_map.keys(), key=lambda u: names.get(u, u))
        owner_ids = [
            uid for uid in member_ids
            if solid_map.get(uid) in ("owner", "leader")
        ]
        return member_ids, owner_ids, dotted_set

    departments: List[OrgNode] = []
    vehicle_map: Dict[str, str] = {}
    for n in org_nodes:
        if n.parent_id is None:
            continue  # 域根节点
        domain = org_domain_of.get(n.id, "")
        if not domain:
            continue

        children = org_children.get(n.id, [])
        is_company = (n.org_kind or "").strip().lower() == "company"
        direct_links = solid_links_by_node.get(n.id, [])
        vms = parse_vehicle_models(n.vehicle_models)

        # 纯公司容器（下面有部门子节点且自身无直接挂人/车型）不当部门候选，避免和下属部门重复竞争
        if is_company and children and not direct_links and not vms:
            continue

        member_ids, owner_ids, dotted_ids = _collect_subtree_members(n.id)
        # 既没成员又没车型、又没有独立描述的空挂公司/部门跳过，防止噪音部门干扰 LLM 选部门
        node_name = (n.name or "").strip()
        profile_text = (n.description or "").strip() or dept_profiles_by_name.get(node_name, "")
        if not member_ids and not vms:
            continue

        # 提取父公司名
        company_name = ""
        parent_node = org_by_id.get(n.parent_id) if n.parent_id is not None else None
        if parent_node is not None and (parent_node.org_kind or "").strip().lower() == "company":
            company_name = (parent_node.name or "").strip()

        parts = org_paths.get(n.id, [])
        sub_parts = parts[1:] if len(parts) > 1 else parts
        org_node = OrgNode(
            id=str(n.id),
            name=node_name,
            domain=domain,
            profile_text=profile_text,
            member_ids=member_ids,
            company_name=company_name,
            path=" / ".join(sub_parts),
            vehicle_models=vms,
            owner_ids=owner_ids,
            dotted_member_ids=dotted_ids,
        )
        departments.append(org_node)
        for vm in vms:
            vehicle_map.setdefault(vm, str(n.id))

    return Catalog(
        leaves=leaves,
        departments=departments,
        names=names,
        org_forest=None,
        vehicle_map=vehicle_map,
        source="resp_trees",
    )


def _load_legacy_catalog(db, names: Dict[str, str]) -> Catalog:
    """兼容旧表（module_tree_nodes + departments），用于尚未迁移 resp_trees 的环境。"""
    from app.models.identity import UserDB
    from app.models.module_tree_node import ModuleTreeNode
    from app.models.organization import Company, Department
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.org_forest import (
        ForestDepartment,
        ForestUser,
        build_org_forest,
    )

    users = db.query(UserDB).filter(UserDB.status == "active").all()
    companies = {row.id: row.name for row in db.query(Company).all()}
    forest = build_org_forest(
        [
            ForestUser(
                id=user.id,
                name=names[user.id],
                department_id=user.department_id or "",
                department_name=user.department or "",
            )
            for user in users
        ],
        [
            ForestDepartment(
                id=row.id,
                name=(row.name or "").strip(),
                company_name=companies.get(row.company_id) or "",
                status=row.status or "",
                profile_text=(row.profile_text or "").strip(),
            )
            for row in db.query(Department).all()
        ],
    )

    leaves: list[SkillLeaf] = []
    for row in db.query(ModuleTreeNode).all():
        domain = PRODUCT_DOMAIN.get((row.product or "").strip(), "")
        if not domain:
            continue
        keywords = [str(k).strip() for k in (row.keywords or []) if str(k).strip()]
        engineers = [str(e).strip() for e in (row.engineers or []) if str(e).strip() in names]
        leaves.append(SkillLeaf(
            id=str(row.id),
            product=row.product,
            iface=(row.iface_name or "").strip(),
            name=(row.func_name or "").strip(),
            keywords=keywords,
            anchor=(row.anchor or "").strip(),
            engineer_ids=engineers,
            domain=domain,
            description=(row.anchor or "").strip(),
            path=f"{row.product} / {row.iface_name or ''} / {row.func_name or ''}".strip(" /"),
        ))

    departments = list(forest.trees)
    return Catalog(
        leaves=leaves,
        departments=departments,
        names=names,
        org_forest=forest,
        vehicle_map={},
        source="legacy",
    )


def load_catalog(db) -> Catalog:
    """从数据库装载双树目录。优先读 resp_trees，无数据时回退旧表。调用方负责打开/关闭会话。"""
    from app.models.identity import UserDB
    from app.models.organization import Department

    users = db.query(UserDB).filter(UserDB.status == "active").all()
    names = {u.id: (u.name or u.username or u.id) for u in users}
    dept_profiles_by_name = {
        (d.name or "").strip(): (d.profile_text or "").strip()
        for d in db.query(Department).all()
        if (d.name or "").strip() and (d.profile_text or "").strip()
    }

    try:
        catalog = _load_from_resp_trees(db, names, dept_profiles_by_name)
        if catalog is not None and (catalog.leaves or catalog.departments):
            return catalog
    except Exception:
        # resp_trees 表不存在或迁移未完成时，平滑降级到旧表
        pass

    return _load_legacy_catalog(db, names)


def get_cached_catalog(reload: bool = False) -> Optional[Catalog]:
    """带更新驱动缓存的双树目录读取（DB 不可用时返回 None）。"""
    global _catalog_cache, _catalog_ts
    if not reload and _catalog_cache is not None and _catalog_ts is not None:
        if (time.time() - _catalog_ts) < _CATALOG_TTL:
            return _catalog_cache

    try:
        from app.core.db import SessionLocal
    except Exception:
        return None

    db = SessionLocal()
    try:
        cat = load_catalog(db)
        _catalog_cache = cat
        _catalog_ts = time.time()
        return cat
    finally:
        db.close()


def invalidate_catalog_cache() -> None:
    """失效双树目录缓存（树保存或 /api/ai/assigner/reload 时调用）。"""
    global _catalog_cache, _catalog_ts
    _catalog_cache = None
    _catalog_ts = None

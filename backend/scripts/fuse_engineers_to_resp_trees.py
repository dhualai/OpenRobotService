"""将原有工程师信息（users + module_tree_nodes + departments）融合进责任双树（resp_trees/nodes/links）。

幂等、可重复执行：
1. 技能树（kind='skill'）：
   - 保留现有六域能力树结构，把旧 module_tree_nodes 的关键词、anchor、工程师挂载融合到对应能力节点
   - 补齐「摇人吧」技能树（4 个界面模块 + 31 个功能叶子 + 7 位工程师）
   - 补齐「调度系统」缺失的 6 位活跃工程师（董华来、吴佳秀、张会丽、毛梦晴、耿洪秀、胡健楠）及补充模块
   - 补齐「车端软件」（杨松超、马晓庆、邱乐平、朱永丰、周爽）和「车体硬件」（文永翔）挂载
   - 通用兜底：确保所有具备 responsibility_modules 的活跃派单工程师在技能树中 100% 有实线挂载
2. 组织树（kind='org'）：
   - 清理重复节点（车体硬件下 org_kind 为空的重复事业部）和明显错挂节点（车端软件下误挂的智能规划研究院/机器人事业部/DAS部/前移式事业部）
   - 补齐「摇人吧」下的「智能规划研究院」组织节点
   - 从 departments.profile_text 补齐空的组织节点描述
   - 按 users.department_id / users.department 把活跃成员实线挂载到对应组织节点（不降级已有 owner/leader）

用法（仓库根目录）：
    .venv/Scripts/python.exe backend/scripts/fuse_engineers_to_resp_trees.py --dry-run
    .venv/Scripts/python.exe backend/scripts/fuse_engineers_to_resp_trees.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from sqlalchemy import func  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.models.identity import UserDB  # noqa: E402
from app.models.module_tree_node import ModuleTreeNode  # noqa: E402
from app.models.organization import Company, Department  # noqa: E402
from app.models.resp_tree import RespNode, RespNodeLink, RespTree  # noqa: E402

ROLE_RANK = {"leader": 4, "owner": 3, "specialist": 2, "member": 1}

# 调度USP 旧功能名 → 技能树能力节点名（与前端 FUNCTION_TO_SKILL 对齐并补齐遗漏项）
DISPATCH_FUNC_TO_SKILL: Dict[str, str] = {
    "流程管理": "上游回传",
    "流程模板": "订单拆任务",
    "任务回调": "任务状态",
    "回调管理": "上游回传",
    "任务长期调度中": "业务分配",
    "任务下发": "任务入池",
    "任务模板": "订单拆任务",
    "任务执行顺序": "任务分配优先级",
    "机器人组": "任务分配优先级",
    "任务长期路径规划中": "单车路径规划",
    "路径规划-蓝色路径": "路径下发",
    "路径规划-绿色路径": "路径下发",
    "路径规划-路径闪烁": "路径下发",
    "路径规划-合理性": "中心化多车路径规划",
    "单车路径规划": "单车路径规划",
    "路径规划-提升机、电梯": "跨楼层行为",
    "路径规划-跨楼层": "跨楼层行为",
    "上轨锁区": "动态锁区",
    "任务自动充电": "忙时充电",
    "任务自动休息": "休息策略",
    "配置管理": "时段充电",
    "网络通信": "连接保持",
    "适配器管理": "适配层",
    "车端对接自研车": "自研车适配",
    "车端对接科钛": "科钛适配",
    "车端对接睿芯行": "睿芯行适配",
    "车端对接有光": "有光适配",
    "PDA手持操作平板": "手持下发",
    "地图编辑": "绘制地图",
    "地图编辑-AI地图": "AI地图",
    "库区分支": "路网拓扑",
    "库区避障": "路网约束",
    "库位管理": "库位与尺寸",
    "库位管理-可视化编辑": "库位与尺寸",
    "库区管理": "库位与尺寸",
    "库位类型管理": "库位与尺寸",
    "库位参数参考模板": "定位点推算",
    "载具类型管理": "库位与尺寸",
    "载具管理": "库位与尺寸",
    "接驳/多载具配置": "多点接驳",
    "机器人类型载具关系": "车与载具匹配",
    "机器人类型": "路网约束",
    "车型库": "车型差异",
    "外设管理": "设备开关",
    "外设事件": "设备时机",
    "外设任务": "设备开关",
    "任务模拟器": "多车仿真",
    "仿真外设管理": "多车仿真",
    "仿真机器人管理": "单车仿真",
    "平台状态": "状态看板",
    "数据概览": "状态看板",
    "指标库": "调度评价",
    "地图库": "路网拓扑",
    "场景库": "多车仿真",
    "机器人报表": "状态看板",
    "回放管理": "回放与日志",
    "实时日志管理": "跨服务串联",
    "归档日志管理": "跨服务串联",
    "性能检测": "按症状分流",
    "异常检测": "按症状分流",
    "审计日志": "状态看板",
    "调度内部异常管理": "按症状分流",
    # 补齐原 FUNCTION_TO_SKILL 遗漏项
    "远程服务器部署": "调度部署",
    "产品设计": "产品与需求",
    "需求管理": "产品与需求",
    "需求评审": "产品与需求",
    "版本发布管理": "产品与需求",
    "用户管理": "监控平台",
    "角色管理": "监控平台",
    "语言管理": "监控平台",
}

# 车端软件 旧功能名 → 技能树能力节点名
SW_FUNC_TO_SKILL: Dict[str, str] = {
    "识别": "感知避障",
    "避障": "感知避障",
    "车端控制": "运动控制",
    "底层": "底层驱动",
    "VDA5050网关": "车载通信",
    "VCS": "车载通信",
    "定位1": "定位导航",
    "定位2": "定位导航",
    "智能移动研究测试 实施": "车端统筹",
}

# 车体硬件 旧功能名 → 技能树能力节点名
HW_FUNC_TO_SKILL: Dict[str, str] = {
    "电气": "电气电源",
    "机械结构": "机械结构",
    "外购零部件": "机械结构",
    "机器人测试": "车体统筹",
}

# 产品名 → 领域名
PRODUCT_TO_DOMAIN: Dict[str, str] = {
    "调度USP": "调度系统",
    "摇人吧服务号": "摇人吧",
    "服务号": "摇人吧",
    "车端软件": "车端软件",
    "车体硬件": "车体硬件",
    "车端硬件": "车体硬件",
}

# 调度统筹下需补充的能力模块（覆盖产品/测试/项目管理）
EXTRA_DISPATCH_MODULES: List[Tuple[str, str, List[str]]] = [
    (
        "产品与需求",
        "职责：调度USP全模块产品设计、产品文档管理、需求评审与版本发布管理。",
        ["产品设计", "需求管理", "需求评审", "版本发布", "版本发布管理", "产品文档", "新需求"],
    ),
    (
        "测试与质量",
        "职责：调度全模块功能验证、回归测试、自动化测试、实车测试、新车型适配验证与现场复现。",
        ["测试管理", "自动化测试", "功能验证", "版本回归测试", "实车测试", "新车型适配", "现场复现", "生产联调", "产品培训"],
    ),
    (
        "项目管理",
        "职责：研发项目管理、跨模块依赖协调、项目里程碑验收与交付风险预警。",
        ["项目管理", "跨模块协调", "里程碑验收", "交付风险", "项目排期"],
    ),
]

# 按工程师姓名补充的技能挂载（覆盖 users.responsibility_modules 中非 module_tree_nodes 的扁平职责与统筹角色）
# (姓名, 领域, 节点名, role, 补充关键词)
NAMED_SKILL_MOUNTS: List[Tuple[str, str, str, str, List[str]]] = [
    ("董华来", "调度系统", "调度统筹", "leader", ["部门战略决策", "重大项目评审", "跨部门协调"]),
    ("吴佳秀", "调度系统", "产品与需求", "owner", []),
    ("张会丽", "调度系统", "测试与质量", "owner", ["禅道", "回归测试", "自动化脚本"]),
    ("耿洪秀", "调度系统", "测试与质量", "specialist", ["北区实车测试", "新车型适配验证", "生产联调", "产品培训"]),
    ("毛梦晴", "调度系统", "项目管理", "owner", ["研发项目经理", "交付风险预警"]),
    ("胡健楠", "调度系统", "调度部署", "specialist", ["远程服务器部署", "服务器部署", "大语言模型"]),
    ("吴彦清", "调度系统", "算法服务", "owner", ["算法框架", "MAPF", "疑难算法", "路径规划优化"]),
    ("王卓", "调度系统", "任务接入", "specialist", ["任务层后端", "标准任务接口", "任务阻塞"]),
    ("齐子谦", "调度系统", "指令下发", "specialist", ["MQTT通信服务", "调度后端框架"]),
    ("齐子谦", "调度系统", "车辆在线与可调度", "specialist", ["MQTT链路", "车辆离线"]),
    ("徐浩南", "调度系统", "上轨定位", "specialist", ["上轨异常", "无法上轨"]),
    ("徐浩南", "调度系统", "资源平衡", "specialist", ["跨楼层资源平衡"]),
    ("汪海波", "调度系统", "许可证", "specialist", ["License", "许可证", "打包部署", "在线更新"]),
    ("白永奇", "调度系统", "数据分析", "specialist", ["经营指标", "数据统计", "AI数据中心"]),
    ("文永翔", "车体硬件", "车体统筹", "owner", ["机器人管理", "车体硬件", "硬件", "机器人产品线"]),
    ("杨松超", "车端软件", "感知避障", "specialist", ["传感器", "障碍物检测", "感知模型", "托盘识别", "避障"]),
    ("马晓庆", "车端软件", "运动控制", "specialist", ["车端控制", "控制器", "车辆运动控制"]),
    ("朱永丰", "车端软件", "定位导航", "specialist", ["定位", "定位精度", "重定位失败", "SLAM", "定位漂移"]),
    ("邱乐平", "车端软件", "车载通信", "specialist", ["VDA5050网关", "VDA5050", "车端网关"]),
    ("周爽", "车端软件", "底层驱动", "specialist", ["底层", "车端底层", "驱动"]),
]

# 车端软件组织树中明显错挂（属于其他域）的部门名（仅清理这些明确错位项）
SW_ORG_MISPLACED_DEPTS = {
    "智能规划研究院",
    "机器人事业部",
    "DAS部",
    "前移式事业部",
}


def _split_func_terms(func_name: str) -> List[str]:
    """把「路径规划-提升机、电梯」「接驳/多载具配置」这类复合功能名拆出有效子词（长度>=2）。"""
    import re
    raw = (func_name or "").strip()
    if not raw:
        return []
    terms = [raw]
    for part in re.split(r"[-—、/，,\s]+", raw):
        p = part.strip()
        if len(p) >= 2 and p not in terms:
            terms.append(p)
    return terms


def _dedupe_keywords(existing: Optional[List[str]], added: List[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for item in list(existing or []) + list(added or []):
        s = str(item or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _parse_resp_modules(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {}
    if isinstance(raw, list):
        return {"其他": raw} if raw else {}
    return raw if isinstance(raw, dict) else {}


# ── USP 概念补强 ────────────────────────────────────────────────
# 适配层下按厂家拆的叶子：旧关键词只有「车端对接科钛」这类界面名，工单里写「科钛」匹配不上，补短词。
USP_ADAPTER_BRAND_KEYWORDS: Dict[str, List[str]] = {
    "自研车适配": ["自研车", "自研车适配"],
    # 现场工单里「科钛」和「科泰」两种写法都在用
    "科钛适配": ["科钛", "科泰", "科钛车", "科泰车", "COTEK", "科钛适配"],
    "睿芯行适配": ["睿芯行", "睿芯行车", "睿芯行适配"],
    "有光适配": ["有光", "有光车", "有光适配"],
}
# 避障模式是地图边属性，由适配层按厂家协议翻译给车；负责人 = 各厂家适配叶子上已挂的人（数据推导，不手填）。
USP_AVOIDANCE_LEAF = {
    "name": "避障模式映射",
    "description": "地图边上的避障模式（关闭、直行、减弱、自定义、库区避障等）由适配层按厂家协议翻译下发；"
                   "车不避障、避障过敏、避障范围或宽度不对先看这里。",
    "keywords": [
        "避障模式", "避障档位", "避障属性", "避障宽度", "避障范围", "避障配置",
        "直行避障", "减弱避障", "自定义避障", "随时间最小避障", "随时间减弱避障",
        "obstacleAvoidanceMode", "不避障", "关闭避障", "避障过敏", "避障太灵敏", "避障不生效",
    ],
}
# 车端感知的避障叶子：补上「传感器识别障碍物」口径的关键词，和适配层的避障模式区分开。
USP_SENSOR_AVOIDANCE_KEYWORDS = [
    "障碍物误检", "障碍物漏检", "误识别障碍物", "漏识别障碍物", "雷达识别障碍物", "激光避障检测",
]


class TreeFuser:
    def __init__(self, db, dry_run: bool = False):
        self.db = db
        self.dry_run = dry_run
        self.stats: Dict[str, int] = {
            "skill_nodes_created": 0,
            "skill_nodes_updated": 0,
            "skill_links_added": 0,
            "skill_links_upgraded": 0,
            "org_nodes_created": 0,
            "org_nodes_updated": 0,
            "org_nodes_cleaned": 0,
            "org_links_removed": 0,
            "org_links_added": 0,
            "org_links_upgraded": 0,
            "module_rows_fused": 0,
            "module_rows_unmapped": 0,
        }
        self.logs: List[str] = []
        # 未映射的 module_tree_nodes：{reason, product, iface_name, func_name, old_id}
        self.unmapped: List[Dict[str, Any]] = []

        self.skill_tree = db.query(RespTree).filter(RespTree.kind == "skill").first()
        self.org_tree = db.query(RespTree).filter(RespTree.kind == "org").first()
        if not self.skill_tree or not self.org_tree:
            raise RuntimeError("请先初始化 resp_trees（skill / org 两棵树）")

        # 活跃用户索引
        self.active_users: List[UserDB] = db.query(UserDB).filter(UserDB.status == "active").all()
        self.user_by_id: Dict[str, UserDB] = {u.id: u for u in self.active_users}
        self.users_by_name: Dict[str, List[UserDB]] = {}
        for u in self.active_users:
            nm = (u.name or "").strip()
            if nm:
                self.users_by_name.setdefault(nm, []).append(u)

        # 部门主数据
        self.companies: Dict[str, str] = {c.id: (c.name or "").strip() for c in db.query(Company).all()}
        self.departments: List[Department] = db.query(Department).all()
        self.approved_depts = [d for d in self.departments if (d.status or "").strip() == "approved"]
        self.dept_by_id: Dict[str, Department] = {d.id: d for d in self.approved_depts}
        self.dept_by_name: Dict[str, List[Department]] = {}
        for d in self.approved_depts:
            nm = (d.name or "").strip()
            if nm:
                self.dept_by_name.setdefault(nm, []).append(d)

        # 按部门名汇总活跃成员（同时兼容 department_id 与字符串 department）
        self.members_by_dept_name: Dict[str, List[UserDB]] = {}
        for u in self.active_users:
            dname = ""
            if u.department_id and u.department_id in self.dept_by_id:
                dname = (self.dept_by_id[u.department_id].name or "").strip()
            elif (u.department or "").strip():
                dname = (u.department or "").strip()
            if dname:
                self.members_by_dept_name.setdefault(dname, []).append(u)

        # 预加载未删节点与挂载
        self._reload_cache()

    def _reload_cache(self):
        self.nodes: List[RespNode] = (
            self.db.query(RespNode).filter(RespNode.is_deleted.is_(False)).all()
        )
        self.node_by_id: Dict[int, RespNode] = {n.id: n for n in self.nodes}
        self.links: Dict[Tuple[str, int], RespNodeLink] = {
            (l.user_id, l.node_id): l for l in self.db.query(RespNodeLink).all()
        }

    def _domain_of(self, node: RespNode) -> str:
        cur: Optional[RespNode] = node
        seen: Set[int] = set()
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            if cur.parent_id is None:
                return (cur.name or "").strip()
            cur = self.node_by_id.get(cur.parent_id)
        return ""

    def _find_domain_root(self, tree_id: int, domain_name: str) -> Optional[RespNode]:
        for n in self.nodes:
            if n.tree_id == tree_id and n.parent_id is None and (n.name or "").strip() == domain_name:
                return n
        return None

    def _find_node_in_domain(self, tree_id: int, domain_name: str, node_name: str) -> Optional[RespNode]:
        for n in self.nodes:
            if (
                n.tree_id == tree_id
                and (n.name or "").strip() == node_name
                and self._domain_of(n) == domain_name
            ):
                return n
        return None

    def _find_child(self, tree_id: int, parent_id: int, name: str, org_kind: Optional[str] = None) -> Optional[RespNode]:
        for n in self.nodes:
            if n.tree_id == tree_id and n.parent_id == parent_id and (n.name or "").strip() == name:
                if org_kind is None or n.org_kind == org_kind:
                    return n
        return None

    def _ensure_node(
        self,
        *,
        tree_id: int,
        parent_id: Optional[int],
        name: str,
        node_kind: str = "leaf",
        org_kind: Optional[str] = None,
        description: str = "",
        keywords: Optional[List[str]] = None,
        anchor: str = "",
        legacy_ref: Optional[Dict[str, Any]] = None,
        stat_prefix: str = "skill",
    ) -> RespNode:
        existing = self._find_child(tree_id, parent_id, name, org_kind) if parent_id is not None else None
        if existing is None and parent_id is None:
            existing = self._find_domain_root(tree_id, name)

        if existing is not None:
            changed = False
            if description and not (existing.description or "").strip():
                existing.description = description
                changed = True
            if keywords:
                merged = _dedupe_keywords(existing.keywords, keywords)
                if merged != list(existing.keywords or []):
                    existing.keywords = merged
                    changed = True
            if anchor and not (existing.anchor or "").strip():
                existing.anchor = anchor
                changed = True
            if changed:
                self.stats[f"{stat_prefix}_nodes_updated"] += 1
            return existing

        node = RespNode(
            tree_id=tree_id,
            parent_id=parent_id,
            name=name,
            description=description,
            keywords=_dedupe_keywords([], keywords or []),
            anchor=anchor,
            node_kind=node_kind,
            org_kind=org_kind,
            sort_order=10,
            legacy_ref=legacy_ref,
        )
        self.db.add(node)
        self.db.flush()
        self.nodes.append(node)
        self.node_by_id[node.id] = node
        self.stats[f"{stat_prefix}_nodes_created"] += 1
        self.logs.append(f"[+{stat_prefix}_node] {name} (parent={parent_id}, id={node.id})")
        return node

    def _upsert_link(
        self,
        *,
        user_id: str,
        node: RespNode,
        role: str,
        source: str = "migrated_from_engineers",
        stat_prefix: str = "skill",
    ) -> None:
        if user_id not in self.user_by_id:
            return
        key = (user_id, node.id)
        existing = self.links.get(key)
        if existing is not None:
            if ROLE_RANK.get(role, 1) > ROLE_RANK.get(existing.role or "member", 1):
                existing.role = role
                self.stats[f"{stat_prefix}_links_upgraded"] += 1
                uname = self.user_by_id[user_id].name or user_id
                self.logs.append(f"[^link] {uname} @ {node.name} -> {role}")
            if existing.link_type != "solid":
                existing.link_type = "solid"
            return

        link = RespNodeLink(
            user_id=user_id,
            node_id=node.id,
            link_type="solid",
            role=role,
            source=source,
        )
        self.db.add(link)
        self.links[key] = link
        self.stats[f"{stat_prefix}_links_added"] += 1
        uname = self.user_by_id[user_id].name or user_id
        self.logs.append(f"[+{stat_prefix}_link] {uname} ({role}) -> {node.name}")

    def _soft_delete_node(self, node: RespNode, reason: str) -> None:
        # 收集整棵子树
        to_del: List[RespNode] = []
        stack = [node]
        while stack:
            cur = stack.pop()
            to_del.append(cur)
            for child in self.nodes:
                if child.parent_id == cur.id:
                    stack.append(child)
        del_ids = {n.id for n in to_del}
        for n in to_del:
            n.is_deleted = True
            n.deleted_at = func.now()
            self.stats["org_nodes_cleaned"] += 1
        # 硬删这些节点上的挂载
        removed = (
            self.db.query(RespNodeLink)
            .filter(RespNodeLink.node_id.in_(del_ids))
            .delete(synchronize_session=False)
        )
        self.stats["org_links_removed"] += int(removed or 0)
        self.nodes = [n for n in self.nodes if n.id not in del_ids]
        for nid in del_ids:
            self.node_by_id.pop(nid, None)
        for k in [k for k in self.links if k[1] in del_ids]:
            self.links.pop(k, None)
        self.logs.append(f"[-org_node] #{node.id} {node.name} ({reason}, removed_links={removed})")

    # ── Part 1: 技能树融合 ──────────────────────────────────────
    def fuse_skill_tree(self) -> None:
        st_id = self.skill_tree.id

        # 1.1 调度系统补充子模块（产品与需求 / 测试与质量 / 项目管理）
        disp_umbrella = self._find_node_in_domain(st_id, "调度系统", "调度统筹")
        if disp_umbrella is not None:
            for mod_name, mod_desc, mod_kws in EXTRA_DISPATCH_MODULES:
                self._ensure_node(
                    tree_id=st_id,
                    parent_id=disp_umbrella.id,
                    name=mod_name,
                    node_kind="module",
                    description=mod_desc,
                    keywords=mod_kws,
                    stat_prefix="skill",
                )

        # 1.2 车端软件补充「底层驱动」节点
        sw_umbrella = self._find_node_in_domain(st_id, "车端软件", "车端统筹")
        if sw_umbrella is not None:
            self._ensure_node(
                tree_id=st_id,
                parent_id=sw_umbrella.id,
                name="底层驱动",
                node_kind="leaf",
                description="职责：车端底层固件、驱动与基础运行环境问题排查。",
                keywords=["底层", "驱动", "车端底层"],
                stat_prefix="skill",
            )

        # 1.3 摇人吧：完整构建 摇人吧统筹 → 界面模块 → 功能叶子（来自 module_tree_nodes）
        yrb_root = self._find_domain_root(st_id, "摇人吧")
        if yrb_root is not None:
            yrb_coord = self._ensure_node(
                tree_id=st_id,
                parent_id=yrb_root.id,
                name="摇人吧统筹",
                node_kind="module",
                description=(
                    "职责：摇人吧服务号平台统筹，覆盖我要摇人、系统任务、后台管理与测试模块。"
                    "不含车体硬件与地面调度算法本身。"
                ),
                keywords=["摇人吧", "摇人吧服务号", "服务号"],
                stat_prefix="skill",
            )
            yrb_rows = (
                self.db.query(ModuleTreeNode)
                .filter(ModuleTreeNode.product == "摇人吧服务号")
                .order_by(ModuleTreeNode.iface_order, ModuleTreeNode.func_order)
                .all()
            )
            iface_nodes: Dict[str, RespNode] = {}
            for row in yrb_rows:
                iface_name = (row.iface_name or "其他").strip()
                if iface_name not in iface_nodes:
                    iface_nodes[iface_name] = self._ensure_node(
                        tree_id=st_id,
                        parent_id=yrb_coord.id,
                        name=iface_name,
                        node_kind="module",
                        description=f"摇人吧服务号「{iface_name}」子界面相关功能与问题排查。",
                        keywords=[iface_name],
                        stat_prefix="skill",
                    )
                iface_node = iface_nodes[iface_name]
                func_name = (row.func_name or "").strip()
                eng_ids = [str(e).strip() for e in (row.engineers or []) if str(e).strip()]
                kws = _dedupe_keywords([func_name], list(row.keywords or []))
                if func_name == "总负责人":
                    # 总负责人挂到界面模块上作 owner，同时合并关键词
                    iface_node.keywords = _dedupe_keywords(iface_node.keywords, kws)
                    for uid in eng_ids:
                        self._upsert_link(user_id=uid, node=iface_node, role="owner", stat_prefix="skill")
                    continue
                leaf = self._ensure_node(
                    tree_id=st_id,
                    parent_id=iface_node.id,
                    name=func_name,
                    node_kind="leaf",
                    description=(row.anchor or "").strip() or f"摇人吧服务号「{iface_name}/{func_name}」相关功能。",
                    keywords=kws,
                    anchor=(row.anchor or "").strip(),
                    legacy_ref={"old_id": row.id, "product": row.product, "iface_name": iface_name, "func_name": func_name},
                    stat_prefix="skill",
                )
                for uid in eng_ids:
                    self._upsert_link(user_id=uid, node=leaf, role="specialist", stat_prefix="skill")
            # 罗昊为后台管理与摇人吧产品总负责
            for u in self.users_by_name.get("罗昊", []):
                self._upsert_link(user_id=u.id, node=yrb_coord, role="owner", stat_prefix="skill")
                if "后台管理" in iface_nodes:
                    self._upsert_link(user_id=u.id, node=iface_nodes["后台管理"], role="owner", stat_prefix="skill")
            for u in self.users_by_name.get("张文星", []):
                if "系统任务" in iface_nodes:
                    self._upsert_link(user_id=u.id, node=iface_nodes["系统任务"], role="owner", stat_prefix="skill")

        # 1.4 融合 module_tree_nodes（调度USP / 车端软件 / 车体硬件）的关键词、anchor、工程师到技能树
        all_mrows = self.db.query(ModuleTreeNode).all()
        for row in all_mrows:
            product = (row.product or "").strip()
            func_name = (row.func_name or "").strip()
            if product == "摇人吧服务号":
                continue  # 已在 1.3 完整建树
            domain = PRODUCT_TO_DOMAIN.get(product, "")
            if not domain:
                self._record_unmapped(row, "unknown_product")
                continue
            if product == "调度USP":
                target_name = DISPATCH_FUNC_TO_SKILL.get(func_name, "")
            elif product == "车端软件":
                target_name = SW_FUNC_TO_SKILL.get(func_name, "")
            elif product in ("车体硬件", "车端硬件"):
                target_name = HW_FUNC_TO_SKILL.get(func_name, "")
            else:
                target_name = ""
            if not target_name:
                self._record_unmapped(row, "no_func_map")
                continue
            node = self._find_node_in_domain(st_id, domain, target_name)
            if node is None:
                self._record_unmapped(row, "skill_node_missing", target_name=target_name, domain=domain)
                continue

            # 合并关键词与 anchor（拆分复合功能名中的有效子词，避免「路径规划-跨楼层」无法命中「跨楼层」）
            kws = _dedupe_keywords(node.keywords, _split_func_terms(func_name) + list(row.keywords or []))
            changed = False
            if kws != list(node.keywords or []):
                node.keywords = kws
                changed = True
            row_anchor = (row.anchor or "").strip()
            if row_anchor:
                cur_anchor = (node.anchor or "").strip()
                if not cur_anchor:
                    node.anchor = row_anchor
                    changed = True
                elif row_anchor not in cur_anchor and len(cur_anchor) < 1200:
                    node.anchor = f"{cur_anchor}\n{row_anchor}"
                    changed = True
            if changed:
                self.stats["skill_nodes_updated"] += 1

            # 挂载工程师
            for uid in (row.engineers or []):
                uid_s = str(uid).strip()
                if uid_s:
                    self._upsert_link(user_id=uid_s, node=node, role="specialist", stat_prefix="skill")
            self.stats["module_rows_fused"] += 1

        # 1.5 按姓名补齐显式技能挂载（含 6 位缺失的调度工程师、车端/车体工程师与统筹/负责人）
        for uname, domain, node_name, role, extra_kws in NAMED_SKILL_MOUNTS:
            node = self._find_node_in_domain(st_id, domain, node_name)
            if node is None:
                continue
            if extra_kws:
                merged = _dedupe_keywords(node.keywords, extra_kws)
                if merged != list(node.keywords or []):
                    node.keywords = merged
                    self.stats["skill_nodes_updated"] += 1
            for u in self.users_by_name.get(uname, []):
                self._upsert_link(user_id=u.id, node=node, role=role, stat_prefix="skill")

        # 1.6 通用兜底：确保所有拥有 department + job_level + responsibility_modules 的活跃工程师都在技能树上
        skill_node_ids = {n.id for n in self.nodes if n.tree_id == st_id}
        mounted_skill_users = {uid for (uid, nid), l in self.links.items() if nid in skill_node_ids and l.link_type == "solid"}
        for u in self.active_users:
            if u.id in mounted_skill_users:
                continue
            mods = _parse_resp_modules(u.responsibility_modules)
            if not any(mods.values()):
                continue
            dept = (u.department or "").strip() or (self.dept_by_id[u.department_id].name if u.department_id in self.dept_by_id else "")
            if not dept or not u.job_level:
                continue
            for prod_key, val in mods.items():
                if not val:
                    continue
                domain = PRODUCT_TO_DOMAIN.get(prod_key, "")
                if not domain:
                    continue
                dom_root = self._find_domain_root(st_id, domain)
                if dom_root is None:
                    continue
                # 尝试找该域下的统筹节点
                coord = next((n for n in self.nodes if n.tree_id == st_id and n.parent_id == dom_root.id), dom_root)
                self._upsert_link(user_id=u.id, node=coord, role="specialist", stat_prefix="skill")
                mounted_skill_users.add(u.id)

    # ── Part 2: 组织树清洗与补齐 ────────────────────────────────
    def fuse_and_clean_org_tree(self) -> None:
        ot_id = self.org_tree.id

        # 2.1 清理车体硬件下 org_kind 为空的重复事业部节点
        hw_root = self._find_domain_root(ot_id, "车体硬件")
        if hw_root is not None:
            zhongli_hw = self._find_child(ot_id, hw_root.id, "浙江中力机械股份有限公司")
            if zhongli_hw is not None:
                children = [n for n in self.nodes if n.parent_id == zhongli_hw.id]
                dept_names = {(n.name or "").strip() for n in children if n.org_kind == "department"}
                for child in list(children):
                    if child.org_kind is None and (child.name or "").strip() in dept_names:
                        self._soft_delete_node(child, "车体硬件重复节点(org_kind为空)")

        # 2.2 清理车端软件下明显错挂到其他域的部门（含带 26 条错误挂载的智能规划研究院）
        sw_root = self._find_domain_root(ot_id, "车端软件")
        if sw_root is not None:
            zhongli_sw = self._find_child(ot_id, sw_root.id, "浙江中力机械股份有限公司")
            if zhongli_sw is not None:
                children = [n for n in self.nodes if n.parent_id == zhongli_sw.id]
                for child in list(children):
                    if (child.name or "").strip() in SW_ORG_MISPLACED_DEPTS:
                        self._soft_delete_node(child, "车端软件错挂其他域部门")

        # 2.3 摇人吧域下补齐「智能规划研究院」组织节点
        yrb_org_root = self._find_domain_root(ot_id, "摇人吧")
        if yrb_org_root is not None:
            disp_dept_profile = ""
            if "智能规划研究院" in self.dept_by_name:
                disp_dept_profile = (self.dept_by_name["智能规划研究院"][0].profile_text or "").strip()
            yrb_dept = self._ensure_node(
                tree_id=ot_id,
                parent_id=yrb_org_root.id,
                name="智能规划研究院",
                node_kind="org",
                org_kind="department",
                description=disp_dept_profile or "负责调度USP及摇人吧服务号平台（前端/后端/AI/后台管理）。",
                stat_prefix="org",
            )
            # 挂载智能规划研究院活跃成员，罗昊/董华来标 owner
            for u in self.members_by_dept_name.get("智能规划研究院", []):
                role = "owner" if (u.name or "").strip() in ("罗昊", "董华来") else "member"
                self._upsert_link(user_id=u.id, node=yrb_dept, role=role, source="synced_from_dept", stat_prefix="org")

        # 2.4 为所有组织树中的部门节点补齐 description（来自 departments.profile_text）并同步活跃成员
        # 注意：只同步已知明确归属该域的部门节点，避免把无关业务部门乱挂人
        target_org_sync_depts = {
            ("调度系统", "智能规划研究院"),
            ("摇人吧", "智能规划研究院"),
            ("车体硬件", "机器人事业部"),
            ("车体硬件", "前移式事业部"),
            ("车体硬件", "电动车事业部"),
            ("车体硬件", "电叉事业部"),
            ("车体硬件", "E车事业部"),
            ("车体硬件", "EZ事业部"),
            ("车端软件", "智能移动研究院"),
            ("车端软件", "数智仓储事业部"),
            ("上游对接", "DAS部"),
        }
        for n in list(self.nodes):
            if n.tree_id != ot_id or n.org_kind != "department":
                continue
            dname = (n.name or "").strip()
            domain = self._domain_of(n)
            # 补齐部门画像描述
            if not (n.description or "").strip() and dname in self.dept_by_name:
                prof = (self.dept_by_name[dname][0].profile_text or "").strip()
                if prof:
                    n.description = prof
                    self.stats["org_nodes_updated"] += 1
            if (domain, dname) not in target_org_sync_depts:
                continue
            for u in self.members_by_dept_name.get(dname, []):
                role = "member"
                if dname == "智能规划研究院" and (u.name or "").strip() == "董华来":
                    role = "owner"
                elif dname == "机器人事业部" and (u.name or "").strip() == "文永翔":
                    role = "owner"
                self._upsert_link(user_id=u.id, node=n, role=role, source="synced_from_dept", stat_prefix="org")

    def _record_unmapped(
        self,
        row: ModuleTreeNode,
        reason: str,
        *,
        target_name: str = "",
        domain: str = "",
    ) -> None:
        item = {
            "reason": reason,
            "old_id": row.id,
            "product": (row.product or "").strip(),
            "iface_name": (row.iface_name or "").strip(),
            "func_name": (row.func_name or "").strip(),
        }
        if domain:
            item["domain"] = domain
        if target_name:
            item["target_name"] = target_name
        self.unmapped.append(item)
        self.stats["module_rows_unmapped"] += 1

    def enrich_usp_concepts(self) -> None:
        """按 USP 产品结构补强技能树：厂家适配的短关键词、避障模式映射、车端感知避障的口径。"""
        st_id = self.skill_tree.id
        # 真实层级是 调度系统 → 产品 → 接口模块(适配层) → 叶子，且调度统筹下还有同名的旧「适配层」叶子（外设适配器）。
        # 所以不按名字找「适配层」，而是从厂家叶子反找它的父节点。
        brand_leaves: Dict[str, RespNode] = {}
        for leaf_name in USP_ADAPTER_BRAND_KEYWORDS:
            found = self._find_node_in_domain(st_id, "调度系统", leaf_name)
            if found is not None and found.parent_id is not None:
                brand_leaves[leaf_name] = found
        if not brand_leaves:
            return
        adapter_sub = self.node_by_id.get(next(iter(brand_leaves.values())).parent_id)
        if adapter_sub is None:
            return

        owners: List[str] = []
        for leaf_name, kws in USP_ADAPTER_BRAND_KEYWORDS.items():
            leaf = brand_leaves.get(leaf_name)
            if leaf is None:
                continue
            self._ensure_node(tree_id=st_id, parent_id=leaf.parent_id, name=leaf_name, keywords=kws)
            for (uid, nid), link in self.links.items():
                if (
                    nid == leaf.id
                    and (link.link_type or "solid") == "solid"
                    and (link.role or "member") != "leader"
                    and uid not in owners
                ):
                    owners.append(uid)

        avoid_leaf = self._ensure_node(
            tree_id=st_id,
            parent_id=adapter_sub.id,
            name=USP_AVOIDANCE_LEAF["name"],
            description=USP_AVOIDANCE_LEAF["description"],
            keywords=USP_AVOIDANCE_LEAF["keywords"],
        )
        for uid in owners:
            self._upsert_link(user_id=uid, node=avoid_leaf, role="specialist")

        sensor_leaf = self._find_node_in_domain(st_id, "车端软件", "感知避障")
        if sensor_leaf is not None:
            self._ensure_node(
                tree_id=st_id,
                parent_id=sensor_leaf.parent_id,
                name=sensor_leaf.name,
                keywords=USP_SENSOR_AVOIDANCE_KEYWORDS,
            )

    def run(self) -> Dict[str, int]:
        self.fuse_skill_tree()
        self.enrich_usp_concepts()
        self.fuse_and_clean_org_tree()
        skill_changed = any(
            self.stats[k] > 0
            for k in ("skill_nodes_created", "skill_nodes_updated", "skill_links_added", "skill_links_upgraded")
        )
        org_changed = any(
            self.stats[k] > 0
            for k in ("org_nodes_created", "org_nodes_updated", "org_nodes_cleaned", "org_links_removed", "org_links_added", "org_links_upgraded")
        )
        if not self.dry_run:
            if skill_changed:
                self.skill_tree.revision = int(self.skill_tree.revision or 0) + 1
            if org_changed:
                self.org_tree.revision = int(self.org_tree.revision or 0) + 1
            self.db.commit()
        else:
            self.db.rollback()
        return self.stats


def main() -> int:
    parser = argparse.ArgumentParser(description="融合原工程师信息到责任双树并清理组织树")
    parser.add_argument("--dry-run", action="store_true", help="试跑预览，不提交数据库")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        fuser = TreeFuser(db, dry_run=args.dry_run)
        stats = fuser.run()
        prefix = "[DRY-RUN]" if args.dry_run else "[APPLIED]"
        print(f"{prefix} 融合统计: {json.dumps(stats, ensure_ascii=False)}")
        print(f"明细条数: {len(fuser.logs)}")
        for line in fuser.logs[:60]:
            print(" ", line)
        if len(fuser.logs) > 60:
            print(f"  ... (其余 {len(fuser.logs) - 60} 条省略)")
        if fuser.unmapped:
            print(f"未映射 module_tree 行: {len(fuser.unmapped)}")
            for item in fuser.unmapped[:40]:
                print(
                    f"  [{item.get('reason')}] {item.get('product')}/"
                    f"{item.get('iface_name')}/{item.get('func_name')}"
                    + (f" → {item.get('target_name')}" if item.get("target_name") else "")
                )
            if len(fuser.unmapped) > 40:
                print(f"  ... (其余 {len(fuser.unmapped) - 40} 条省略)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())

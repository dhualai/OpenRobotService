from typing import List, Optional, Dict
import json
import copy
import logging
import uuid
import time
from pathlib import Path
from datetime import datetime
import yaml
import requests
import sqlalchemy as sa
from sqlalchemy import text, inspect, bindparam
from sqlalchemy.exc import IntegrityError
from app.core.db import SessionLocal, engine  # 共享引擎（pool_pre_ping/pool_recycle），见 app/core/db.py
from app.models.delivery import UNDERTAKE_YES, PROJECT_DELETED


def gen_project_code() -> str:
    """生成一个唯一的项目编号（自动兜底用）。

    格式：proj_{yyMMddHHmmss}_{8位hex}
    - 时间戳保证粗略有序，便于人工辨认创建时间
    - 8 位 hex 提供 16^8 ≈ 43 亿碰撞空间，与 timestamp 组合后可视为唯一
    - 长度约 25，远小于 project_code 实际可用上限
    - 字符集严格符合 validate_project_code 的 [a-zA-Z0-9_]+ 规范
    """
    ts = datetime.now().strftime("%y%m%d%H%M%S")
    suffix = uuid.uuid4().hex[:8]
    return f"proj_{ts}_{suffix}"


import re as _re

PROJECT_CODE_MAX_LEN = 64
MANUAL_CONTACT_KEY = "contact_person_manually_assigned"
PROJECT_CODE_RE = _re.compile(r'^[A-Za-z0-9_]+$')


def validate_project_code(code: str) -> str:
    """校验 project_code 合法性并返回 strip 后的值。

    规则：
    - 只能包含字母、数字、下划线（[A-Za-z0-9_]+）
    - 长度 1 ~ PROJECT_CODE_MAX_LEN（默认 64，受 DB 列宽约束）
    - 自动 strip 首尾空白后再校验

    Raises:
        ValueError: 不合法时抛出，message 会描述具体违规点，供 API 层转 HTTP 400
    """
    if not isinstance(code, str):
        raise ValueError("项目编号必须是字符串")
    stripped = code.strip()
    if not stripped:
        raise ValueError("项目编号不能为空")
    if len(stripped) > PROJECT_CODE_MAX_LEN:
        raise ValueError(f"项目编号最多 {PROJECT_CODE_MAX_LEN} 字符（当前 {len(stripped)}）")
    if not PROJECT_CODE_RE.match(stripped):
        illegal = sorted({c for c in stripped if not c.isalnum() and c != '_'})
        raise ValueError(
            "项目编号只能包含字母、数字和下划线，"
            f"不允许: {', '.join(repr(c) for c in illegal)}"
        )
    return stripped


from app.models.identity import user_project_roles  # noqa: E402
from app.modules.admin.schemas_das.request_models import ProjectBase, ProjectCreate, ProjectUpdate  # noqa: E402
from app.modules.admin.models_das.models import Project  # noqa: E402
from app.modules.admin.utils_das.config import AUTH_SERVICE_BASE_URL  # noqa: E402

# ext_info 默认模板目录：backend/app/config/project_templates/
# 按 project_type 选 {type}.yaml，找不到回退 default.yaml；增加模板只需加文件
_TPL_DIR = Path(__file__).resolve().parent.parent.parent.parent / "config" / "project_templates"
_tpl_cache: Dict[str, dict] = {}

logger = logging.getLogger(__name__)


def _get_ext_info_template(project_type: Optional[str] = None) -> dict:
    """按 project_type 读取模板，返回深拷贝。

    模板含 overview / activity / info_nodes 三部分：
    - overview + activity → project.ext_info
    - info_nodes → project_info_node 表（由 _init_info_nodes 实例化）

    模板是外部 YAML 文件，写坏了（缩进/编码错误）不能让项目接口整体 500：
    解析失败记 error 日志并按空模板处理，新建项目退化为「不初始化信息树」。
    """
    key = (project_type or "default").strip()
    if key not in _tpl_cache:
        path = _TPL_DIR / f"{key}.yaml"
        if not path.exists():
            path = _TPL_DIR / "default.yaml"
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            _tpl_cache[key] = data if isinstance(data, dict) else {}
        except Exception as exc:  # yaml.YAMLError / OSError / UnicodeDecodeError
            logger.error("项目模板解析失败，已按空模板处理：%s（%s）", path, exc)
            _tpl_cache[key] = {}
    return copy.deepcopy(_tpl_cache[key])


def get_info_nodes_template_from_yaml(project_type: Optional[str] = None) -> list:
    """YAML 里的信息树模板（未实例化）：节点含 title/sort_order/children 与可选
    content_type/options/value。

    仅作参考来源（YAML 里没有 node_key，也没有层级外的元信息）；
    **权威定义是数据库里的全局节点行**，见 get_info_nodes_template。
    """
    return _get_ext_info_template(project_type).get("info_nodes", []) or []


def get_info_nodes_template(project_type: Optional[str] = None) -> list:
    """全局字段定义（未实例化）：project_info_node 里 project_id 为 NULL 的节点树。

    权威来源是数据库（首次由 alembic 迁移从 {project_type}.yaml 播种，之后由管理员
    在编辑页的「详情模板」里维护）；读库失败时回退到 YAML，保证不拖垮调用方。
    新结构下没有「项目节点副本」，所以这里返回的就是**所有项目共用**的那一份定义。

    project_type 参数保留只为兼容旧调用签名：全局模板只有一份，不再按项目类型分。
    """
    try:
        from app.modules.admin.services.info_template_service import info_template_service

        nodes = info_template_service.get_template_nodes()
        if nodes:
            return nodes
    except Exception as exc:  # 表缺失/解析失败等：不能拖垮调用方
        logger.warning("读取数据库详情模板失败，回退 YAML 模板：%s", exc)
    return get_info_nodes_template_from_yaml(project_type)


def _split_template(project_type: Optional[str] = None) -> tuple[dict, list]:
    """拆分 YAML 模板：返回 (ext_info dict, info_nodes list)。

    ext_info 含 overview + activity，写入 project.ext_info；
    info_nodes 只作兜底参考（新结构下建项目不再实例化信息树节点）。
    """
    tpl = _get_ext_info_template(project_type)
    ext_info = {
        "overview": tpl.get("overview", {}),
        "activity": tpl.get("activity", {"version_changes": [], "stage_changes": []}),
    }
    info_nodes = tpl.get("info_nodes", [])
    return ext_info, info_nodes


_PROJECT_COLUMNS = {c.key for c in inspect(Project).mapper.column_attrs}

# 项目在线状态阈值（秒）：超过此时间未收到心跳视为离线
def _compute_online_status(last_heartbeat_at: int | None) -> str:
    """根据最近心跳时间戳计算在线状态。

    - online: 最近心跳在阈值内
    - offline: 最近心跳超过阈值
    - unknown: 从未收到过心跳
    """
    if last_heartbeat_at is None:
        return "unknown"
    from app.core.config import settings
    return "online" if (time.time() - last_heartbeat_at) <= settings.PROJECT_ONLINE_THRESHOLD_SECONDS else "offline"


class ProjectConflictError(Exception):
    """乐观锁冲突：客户端提交的 version 与库中当前值不一致（HTTP 409）。"""

def _filter_project_fields(data: Dict) -> Dict:
    return {k: v for k, v in data.items() if k in _PROJECT_COLUMNS}

# 轻量查询字段（仪表盘统计专用）：跳过 project_summary / risk_list / stage_notes /
# project_documents / system_integration 等重 JSON 列的加载与逐行 json.loads
_LIGHT_PROJECT_COLUMNS = (
    Project.code,
    Project.name,
    Project.contact_person,
    Project.settlement_period,
    Project.category_basis,
    Project.undertake_status,
)

def _light_project_row_to_dict(row) -> Dict:
    code, name, contact_person, settlement_period, category_basis, undertake_status = row
    return {
        "project_code": code,
        "name": name,
        "contact_person": contact_person,
        "settlement_period": settlement_period,
        "category_basis": category_basis,
        "undertake_status": undertake_status,
    }

def _to_float_or_none(value) -> Optional[float]:
    """将 JSON 提取出的值转 float；None/空串/非法值返回 None。"""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

# 项目在 collection_data 里没有任何 GroupEfficiency 记录时的任务统计占位。
# 数值一律 None，不能填 0：0 会被当成真实统计值渲染出来，前端对 None 才显示「-」。
NO_TASK_EXECUTION_STATS = {
    "total_tasks": None,
    "finished_tasks": None,
    "completion_rate": None,
    "manual_switch_count": None,
    "data_date": None,
}

def _record_data_date(data_start_time, record_time_str) -> Optional[str]:
    """collection_data 记录归属的数据日期（YYYY-MM-DD）。

    优先取记录自带 start_time（ISO 字符串，含数据源自身时区，如 "2026-08-31T00:00:00+08:00"），
    与搬运效率分析解析记录的日期口径一致（不按时间戳做时区换算，避免数据源时区与服务器
    时区不一致时整体错一天）；老数据缺失 start_time 时退回 time_str（"{start}|{end}"）的日期部分。
    两者都拿不到返回 None，前端卡片显示「-」。
    """
    for raw in (data_start_time, record_time_str):
        if isinstance(raw, str) and len(raw) >= 10:
            return raw[:10]
    return None

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

class ProjectService:
    
    def __init__(self):
        self.engine = engine
    
    def _init_sample_data(self):
        sample_projects = [
            {
                "project_code": "PROJ-001",
                "name": "项目A",
                "description": "在系统A中实现新的任务调度功能",
                "contact_person": "张三",
                "contact_person_id": 1,
                "status": "进行中",
                "expected_trend": "正常推进",
                "issues": 2,
                "risks": 1,
                "personnel_plan": "3人",
                "risk_list": "技术风险：对现有系统的影响",
                "deployment_date": "2025-01-25",
                "deployment_version": "v1.0.0",
                "recent_delivery_date": "2025-01-15",
                "recent_delivery_content": "完成任务调度核心功能",
                "final_delivery_date": "2025-01-31",
                "project_summary": "项目进展顺利，按计划推进",
                "task_execution_status": "已完成80%",
                "field_links": {"dashboard": "http://example.com/proj-001/dashboard", "docs": "http://example.com/proj-001/docs"}
            },
            {
                "project_code": "PROJ-002",
                "name": "项目B",
                "description": "系统B的性能优化，提高响应速度和稳定性",
                "contact_person": "李四",
                "contact_person_id": 2,
                "status": "进行中",
                "expected_trend": "正常推进",
                "issues": 0,
                "risks": 0,
                "personnel_plan": "3人",
                "risk_list": "无",
                "deployment_date": "2025-01-28",
                "deployment_version": "v2.1.0",
                "recent_delivery_date": "2025-01-20",
                "recent_delivery_content": "完成数据库优化",
                "final_delivery_date": "2025-01-31",
                "project_summary": "项目进展顺利，无风险",
                "task_execution_status": "已完成90%",
                "field_links": {"monitor": "http://example.com/proj-002/monitor"}
            },
            {
                "project_code": "PROJ-003",
                "name": "项目C",
                "description": "系统C的安全加固和漏洞修复",
                "contact_person": "王五",
                "contact_person_id": 3,
                "status": "进行中",
                "expected_trend": "延迟",
                "issues": 1,
                "risks": 0,
                "personnel_plan": "1人",
                "risk_list": "无",
                "deployment_date": "2025-01-20",
                "deployment_version": "v3.0.1",
                "recent_delivery_date": "2025-01-18",
                "recent_delivery_content": "修复高危漏洞",
                "final_delivery_date": "2025-01-25",
                "project_summary": "项目略有延迟，正在追赶进度",
                "task_execution_status": "已完成70%",
                "field_links": {"security": "http://example.com/proj-003/security"}
            },
            {
                "project_code": "PROJ-004",
                "name": "项目D",
                "description": "系统D的新功能开发和集成测试",
                "contact_person": "赵六",
                "contact_person_id": 4,
                "status": "进行中",
                "expected_trend": "正常推进",
                "issues": 3,
                "risks": 1,
                "personnel_plan": "3人",
                "risk_list": "人员风险",
                "deployment_date": "2025-01-28",
                "deployment_version": "v1.5.0",
                "recent_delivery_date": "2025-01-20",
                "recent_delivery_content": "完成新功能开发",
                "final_delivery_date": "2025-01-30",
                "project_summary": "项目进展顺利，解决了3个关键问题",
                "task_execution_status": "已完成85%",
                "field_links": {"features": "http://example.com/proj-004/features", "test": "http://example.com/proj-004/test"}
            },
            {
                "project_code": "PROJ-005",
                "name": "项目E",
                "description": "系统E的升级和数据迁移工作",
                "contact_person": "钱七",
                "contact_person_id": 5,
                "status": "待开始",
                "expected_trend": "计划启动",
                "issues": 0,
                "risks": 0,
                "personnel_plan": "1人",
                "risk_list": "无",
                "deployment_date": "2025-02-10",
                "deployment_version": "v4.0.0",
                "recent_delivery_date": "2025-02-05",
                "recent_delivery_content": "完成需求分析",
                "final_delivery_date": "2025-02-15",
                "project_summary": "项目即将启动，正在做准备工作",
                "task_execution_status": "已完成10%",
                "field_links": {"planning": "http://example.com/proj-005/planning"}
            }
        ]
        
        db = SessionLocal()
        for project_data in sample_projects:
            project_data = project_data.copy()
            if project_data.get("field_links"):
                project_data["field_links"] = json.dumps(project_data["field_links"])
            
            if "project_code" in project_data:
                project_data["code"] = project_data.pop("project_code")
                project_data["id"] = project_data["code"]
            
            existing_project = db.query(Project).filter(Project.code == project_data["code"]).first()
            if not existing_project:
                project_data = _filter_project_fields(project_data)
                db_project = Project(**project_data)
                db.add(db_project)
        db.commit()
        db.close()
    
    def _convert_to_dict(self, project: Project) -> Dict:
        project_dict = {
            "id": project.id,
            "system_id": project.system_id,
            "project_code": project.code,
            "name": project.name,
            "description": project.description,
            "contact_person": project.contact_person,
            "contact_person_id": project.contact_person_id,
            "project_contact": project.project_contact,
            "status": project.status,
            "expected_trend": project.expected_trend,
            "issues": project.issues,
            "risks": project.risks,
            "personnel_plan": project.personnel_plan,
            "risk_list": project.risk_list,
            "deployment_date": project.deployment_date,
            "deployment_version": project.deployment_version,
            "recent_delivery_date": project.recent_delivery_date,
            "recent_delivery_content": project.recent_delivery_content,
            "final_delivery_date": project.final_delivery_date,
            "project_summary": project.project_summary,
            "task_execution_status": project.task_execution_status,
            "field_links": json.loads(project.field_links) if project.field_links else None,
            "category_basis": project.category_basis,
            "project_type": project.project_type,
            "stage_notes": json.loads(project.stage_notes) if project.stage_notes else None,
            "risk_carrying_type": project.risk_carrying_type,
            "special_attention": project.special_attention,
            "risk_task_description": project.risk_task_description,
            "management_strategy": project.management_strategy,
            "project_documents": json.loads(project.project_documents) if project.project_documents else None,
            "sales": project.sales,
            "pre_sales": project.pre_sales,
            "project_manager": project.project_manager,
            "project_manager_id": project.project_manager_id,
            "field_engineer": project.field_engineer,
            "internal_code": project.internal_code,
            "project_region": project.project_region,
            "total_vehicle_count": project.total_vehicle_count,
            "controller_vendor": project.controller_vendor,
            "system_integration": json.loads(project.system_integration) if project.system_integration else None,
            "server_deployment_status": project.server_deployment_status,
            "settlement_period": project.settlement_period,
            "undertake_status": project.undertake_status,
            # 递归嵌套扩展信息（JSON 列 ORM 已反序列化为 dict）与乐观锁版本号。
            # ext_info 为空时按模板 lazy 初始化：迁移前创建的老项目无 ext_info，
            # 读取时自动填充默认结构，避免前端渲染拿到 null 无从展开。
            # 只取 overview+activity 部分；info_nodes 走独立表，不在 ext_info 里。
            "ext_info": project.ext_info or _split_template(project.project_type)[0],
            "version": project.version or 1,
            # 项目在线状态（心跳判定，见 /api/health?project_code=xxx）
            "last_heartbeat_at": getattr(project, "last_heartbeat_at", None),
            "online_status": _compute_online_status(getattr(project, "last_heartbeat_at", None)),
            # 授权包版本号（licence/人员变动自动+1，导出时携带）
            "export_version": getattr(project, "export_version", 0) or 0,
            "export_version_updated_at": getattr(project, "export_version_updated_at", None),
        }
        return project_dict
    
    def get_projects(self, skip: int = 0, limit: int = 999999999, include_pending: bool = False,
                     light: bool = False) -> List[Dict]:
        """项目列表。默认只返回已承接项目（undertake_status='是'）。

        include_pending=True 时把「待定」项目一并返回，目前仅仪表盘月柱图
        （dashboard.py get_project_monthly_summary）使用，用于统计浅色段数量；
        其余列表/统计都不应放开，否则项目总数、紧急度看板等口径会跟着变。

        light=True 时仅查询统计所需的 6 个轻量字段（见 _LIGHT_PROJECT_COLUMNS），
        供仪表盘聚合统计使用，避免全表加载重 JSON 列。
        """
        db = SessionLocal()
        try:
            query = db.query(Project).filter(
                Project.id != None,
                Project.id != "",
                Project.status != PROJECT_DELETED,
            )
            if not include_pending:
                query = query.filter(Project.undertake_status == UNDERTAKE_YES)
            if light:
                query = query.with_entities(*_LIGHT_PROJECT_COLUMNS)
            projects = query.offset(skip).limit(limit).all()
            if light:
                return [_light_project_row_to_dict(row) for row in projects]
            return [self._convert_to_dict(project) for project in projects]
        finally:
            db.close()

    def get_projects_by_ids(self, project_ids: List[str], include_pending: bool = False,
                            light: bool = False) -> List[Dict]:
        """按项目 ID 列表批量查询项目，用于仪表盘按当前用户关联项目过滤统计。

        同 get_projects：默认只返回已承接项目；light=True 仅返回统计所需轻量字段。
        """
        if not project_ids:
            return []
        db = SessionLocal()
        try:
            query = db.query(Project).filter(
            Project.id != None,
            Project.id != "",
            Project.id.in_(project_ids),
            Project.status != PROJECT_DELETED,
        )
            if not include_pending:
                query = query.filter(Project.undertake_status == UNDERTAKE_YES)
            if light:
                query = query.with_entities(*_LIGHT_PROJECT_COLUMNS)
            projects = query.all()
            if light:
                return [_light_project_row_to_dict(row) for row in projects]
            return [self._convert_to_dict(project) for project in projects]
        finally:
            db.close()

    def get_project(self, project_id: int) -> Optional[Dict]:
        db = SessionLocal()
        try:
            project = db.query(Project).filter(
                Project.id == project_id,
                Project.status != PROJECT_DELETED,
            ).first()
            return self._convert_to_dict(project) if project else None
        finally:
            db.close()

    def get_project_by_code(self, project_code: str) -> Optional[Dict]:
        """按项目编号查询项目（含 contact_person_id，供授权/权限校验场景使用）。"""
        db = SessionLocal()
        try:
            project = db.query(Project).filter(
                Project.code == project_code,
                Project.status != PROJECT_DELETED,
            ).first()
            return self._convert_to_dict(project) if project else None
        finally:
            db.close()

    def get_project_include_deleted(self, project_id) -> Optional[Dict]:
        """按 id 查询项目，包含软删除行。

        get_project 已过滤软删除行；当 get_project 返回 None 而本方法返回非 None，
        说明该 id 被一个软删除行占用，其主键不可被新 INSERT 复用
        （见 delete_project：软删除保留行以阻止编号复用）。供 wecom 同步在
        create 前判断是否撞软删除主键，避免 Duplicate entry 主键冲突。
        """
        db = SessionLocal()
        try:
            project = db.query(Project).filter(Project.id == project_id).first()
            return self._convert_to_dict(project) if project else None
        finally:
            db.close()

    def get_project_code_by_system_id(self, system_id: str) -> Optional[str]:
        db = SessionLocal()
        try:
            project = db.query(Project).filter(Project.system_id == system_id).first()
            return project.code if project else None
        finally:
            db.close()

    def check_project_duplicate(self, project_code: str, name: str, exclude_id: Optional[str] = None) -> Optional[str]:
        """校验项目编号/项目名称是否已存在（两者均为唯一 key）。

        返回冲突字段的中文描述；无冲突返回 None。
        exclude_id 用于更新场景：排除当前项目自身，避免自比较命中。
        """
        db = SessionLocal()
        try:
            query = db.query(Project)
            code_query = query.filter(Project.code == project_code)
            if exclude_id:
                code_query = code_query.filter(Project.id != exclude_id)
            if code_query.first():
                return f"项目编号「{project_code}」已存在"

            name_query = query.filter(Project.name == name)
            if exclude_id:
                name_query = name_query.filter(Project.id != exclude_id)
            if name_query.first():
                return f"项目名称「{name}」已存在"
            return None
        finally:
            db.close()

    def create_project(self, project_data: Dict, *, manual_contact: bool = False) -> Dict:
        db = SessionLocal()
        try:
            project_data = project_data.copy()
            
            # project_code 可选：None / 空字符串时自动生成（兜底，API 层已先生成一遍）
            code_in = project_data.get("project_code") or project_data.get("code")
            if not code_in or not str(code_in).strip():
                auto_code = gen_project_code()
                logger.info(f"[create_project] project_code 未提供，service 层自动生成: {auto_code}")
                project_data["project_code"] = auto_code
                code_in = auto_code
            
            if "project_code" in project_data:
                project_data["code"] = project_data.pop("project_code")
                project_data["id"] = project_data["code"]
            
            if project_data.get("field_links"):
                project_data["field_links"] = json.dumps(project_data["field_links"])

            if project_data.get("stage_notes"):
                project_data["stage_notes"] = json.dumps(project_data["stage_notes"])

            if project_data.get("project_documents"):
                project_data["project_documents"] = json.dumps(project_data["project_documents"])

            if project_data.get("system_integration"):
                project_data["system_integration"] = json.dumps(project_data["system_integration"])

            project_data = _filter_project_fields(project_data)

            # 按模板初始化 ext_info（overview+activity）。
            # 若调用方已传入 ext_info 则以传入值为准。
            project_type = project_data.get("project_type")
            ext_info_tpl = _split_template(project_type)[0]
            if not project_data.get("ext_info"):
                project_data["ext_info"] = ext_info_tpl
            ext_info = dict(project_data["ext_info"])
            ext_info.pop(MANUAL_CONTACT_KEY, None)
            if manual_contact:
                ext_info[MANUAL_CONTACT_KEY] = True
            project_data["ext_info"] = ext_info

            db_project = Project(**project_data)
            db.add(db_project)
            db.commit()
            db.refresh(db_project)

            # 不再为项目复制一份信息树节点：新结构下全局字段定义（project_info_node 里
            # project_id 为 NULL 的行）是所有项目共用的一份，项目只在自己的
            # project_info_value 里存值（SKILL 第 4 节）。旧实现每次建项目都递归
            # 拷贝一整棵树，既冗余又导致「改模板要同步 N 个项目」。
            return self._convert_to_dict(db_project)
        finally:
            db.close()
    
    def update_project(
        self, project_id: int, update_data: Dict, *, manual_contact: bool = False, from_wecom: bool = False,
    ) -> Optional[Dict]:
        """更新项目。

        乐观锁：update_data 中带 version（前端从详情接口拿到后随提交带回）时，
        与库中当前 version 不一致则抛 ProjectConflictError（API 层转 409），
        防止 ext_info 整文档读改写模式下并发编辑互相覆盖。
        不带 version 的内部调用（如企业微信同步）保持原行为，不做校验。

        成功后 version 自增 1。
        """
        db = SessionLocal()
        try:
            client_version = update_data.pop("version", None)

            # with_for_update 行锁：读到 commit 前锁定该行，串行化同项目的并发更新
            project = db.query(Project).filter(
                Project.id == project_id,
                Project.status != PROJECT_DELETED,
            ).with_for_update().first()
            if not project:
                return None

            if client_version is not None and (project.version or 1) != client_version:
                db.rollback()  # 释放行锁
                raise ProjectConflictError(
                    f"项目已被他人修改（当前版本 {project.version or 1}，提交版本 {client_version}），请刷新后重试"
                )

            if "project_code" in update_data:
                update_data["code"] = update_data.pop("project_code")

            stored_ext_info = project.ext_info or {}
            has_manual_contact = stored_ext_info.get(MANUAL_CONTACT_KEY) is True
            if from_wecom and has_manual_contact:
                update_data.pop("contact_person", None)
                update_data.pop("contact_person_id", None)
            if manual_contact or "ext_info" in update_data:
                ext_info = dict(update_data.get("ext_info", stored_ext_info or _split_template(project.project_type)[0]) or {})
                ext_info.pop(MANUAL_CONTACT_KEY, None)
                if manual_contact or has_manual_contact:
                    ext_info[MANUAL_CONTACT_KEY] = True
                update_data["ext_info"] = ext_info

            if "field_links" in update_data:
                if update_data["field_links"]:
                    update_data["field_links"] = json.dumps(update_data["field_links"])
                else:
                    update_data["field_links"] = None

            if "stage_notes" in update_data:
                if update_data["stage_notes"]:
                    update_data["stage_notes"] = json.dumps(update_data["stage_notes"])
                else:
                    update_data["stage_notes"] = None

            if "project_documents" in update_data:
                if update_data["project_documents"]:
                    update_data["project_documents"] = json.dumps(update_data["project_documents"])
                else:
                    update_data["project_documents"] = None

            if "system_integration" in update_data:
                if update_data["system_integration"]:
                    update_data["system_integration"] = json.dumps(update_data["system_integration"])
                else:
                    update_data["system_integration"] = None

            update_data = _filter_project_fields(update_data)

            for field, value in update_data.items():
                setattr(project, field, value)

            project.version = (project.version or 1) + 1

            db.commit()
            db.refresh(project)
            return self._convert_to_dict(project)
        finally:
            db.close()
    
    def delete_project(self, project_id: str) -> bool:
        """物理删除项目（硬删）。

        清理链路：
        1. user_project_roles 里引用本项目的关联记录（有 FK 约束，必须先清）
           同时用 TRIM() 去匹配，防止历史脏数据 project_id 带尾随空格导致漏清
        2. project_pin 置顶标注（孤儿记录，一并清）
        3. DELETE 项目行本身

        说明：项目相关的业务数据表（Risk / ProjectDailyReport / ProjectLicense /
        RealtimeData / HistoryData / CollectionData 等）用 project_code 字符串引用，
        非 FK 约束，不会阻止 DELETE，保留作历史审计数据，后续新项目复用 code 后不会
        被这些孤儿行误伤（业务查询都先过 Project 表）。

        硬删的直接好处：project_code / code 唯一约束立即释放，
        check_project_duplicate 不再命中已删记录，编号可立即复用。
        """
        db = SessionLocal()
        try:
            project_id = (project_id or "").strip()
            project = db.query(Project).filter(Project.id == project_id).first()
            if not project:
                logger.warning(f"[delete_project] 项目不存在: project_id={project_id!r}")
                return False

            # 无论旧状态是什么（'active' / '已删除' / ...），都物理删
            if project.status == PROJECT_DELETED:
                logger.info(f"[delete_project] 目标是历史软删行，升级为硬删: project_id={project_id!r}")

            pid = str(project.id).strip()
            pcode = (project.code or "").strip()

            # 1) 清理 user_project_roles —— 双保险：
            #    a) 精确匹配正常 project_id
            #    b) TRIM(project_id) == pid —— 把带尾随空格的脏行也清掉
            deleted_upr_exact = db.execute(user_project_roles.delete().where(
                user_project_roles.c.project_id == pid)).rowcount or 0
            deleted_upr_trim = db.execute(user_project_roles.delete().where(
                sa.func.TRIM(user_project_roles.c.project_id) == pid)).rowcount or 0
            deleted_upr = deleted_upr_exact + deleted_upr_trim
            if deleted_upr_trim > 0:
                logger.warning(f"[delete_project] 通过 TRIM 匹配额外清掉 {deleted_upr_trim} 行（历史脏数据 project_id 带空白）")
            logger.info(f"[delete_project] 清理 user_project_roles 共 {deleted_upr} 行 (project_id={pid!r})")

            # 额外兜底：任何 project_id == pcode（误存了 code 而非 id）的行也清
            if pcode and pcode != pid:
                deleted_upr_wrong = db.execute(user_project_roles.delete().where(
                    sa.func.TRIM(user_project_roles.c.project_id) == pcode)).rowcount or 0
                if deleted_upr_wrong > 0:
                    logger.warning(f"[delete_project] 兜底清掉 project_id 误存为 code={pcode!r} 的 {deleted_upr_wrong} 行")
                    deleted_upr += deleted_upr_wrong

            # 2) 清理各人置顶标注（project_pin 表）
            from app.modules.admin.services.project_pin_service import remove_pins_for_project
            remove_pins_for_project(db, pid)
            logger.info(f"[delete_project] 清理置顶标注 (project_id={pid!r})")

            # 3) 物理删除项目行
            try:
                db.delete(project)
                db.commit()
            except IntegrityError as ie:
                db.rollback()
                # 还有其他 FK 没清干净——把残留行查出来打完整日志，方便运维定位
                remaining = db.execute(user_project_roles.select().where(
                    sa.func.TRIM(user_project_roles.c.project_id) == pid)).fetchall()
                logger.error(
                    f"[delete_project] ❌ FK 约束仍阻止 DELETE！"
                    f" IntegrityError={ie}; user_project_roles 残留 {len(remaining)} 行: "
                    f"{[dict(r._mapping) for r in remaining[:5]]}",
                    exc_info=True
                )
                raise

            # 项目行硬删后 export_version 字段本身已不存在，不需要 bump；
            # 下游通过 code 查 export 接口会直接返回 404，老包自然失效。

            logger.info(f"[delete_project] ✅ 硬删完成: id={pid!r} code={pcode!r} name={project.name!r}")
            return True
        finally:
            db.close()
    
    def search_projects(self, keyword: str) -> List[Dict]:
        db = SessionLocal()
        try:
            projects = db.query(Project).filter(
                Project.undertake_status == UNDERTAKE_YES,
                Project.status != PROJECT_DELETED,
                (Project.name.ilike(f"%{keyword}%") |
                 Project.description.ilike(f"%{keyword}%") |
                 Project.code.ilike(f"%{keyword}%") |
                 Project.contact_person.ilike(f"%{keyword}%"))
            ).all()
            return [self._convert_to_dict(project) for project in projects]
        finally:
            db.close()
    
    def filter_projects(self, status: Optional[str] = None, 
                       execution_status: Optional[str] = None,
                       contact_person_id: Optional[str] = None) -> List[Dict]:
        db = SessionLocal()
        try:
            query = db.query(Project).filter(
            Project.undertake_status == UNDERTAKE_YES,
            Project.status != PROJECT_DELETED,
        )

            if status:
                query = query.filter(Project.status == status)
            
            if execution_status:
                query = query.filter(Project.task_execution_status == execution_status)
            
            if contact_person_id:
                query = query.filter(Project.contact_person_id == contact_person_id)
            
            projects = query.all()
            return [self._convert_to_dict(project) for project in projects]
        finally:
            db.close()
    
    def get_task_execution_metrics_latest_batch(self, project_codes: List[str]) -> Dict[str, Dict]:
        """批量获取多项目任务执行指标（一次批量查询，每个项目取系统中已导入的最新一天数据）。

        替代循环内逐项目调用 get_task_execution_status_7d / get_task_execution_stats_7d
        （两者 SQL 几乎相同，逐项目时为 2N 条 JSON 聚合查询，是 /projects?include_analysis
        列表接口的主要耗时来源）。数据源为 collection_data 表（indicator='GroupEfficiency'），
        某一天的数据整体存在 `data` JSON 字段（data[0] 为该日指标），按项目取
        已导入的最新一天（MAX start_time_int，不限时间窗——各项目导入频率不同，
        部分项目的最新数据是一周前甚至更早，卡近 7 天窗口会让这些项目直接显示无数据）：
        - 任务总数/已完成任务：dataIndicators.taskNumber.totalTasks / finishedTasks；
        - 任务完成率：dataIndicators.taskNumber.completionRate（如 "90%"，解析为小数）；
        - 切手动次数：averageManualCount.averageManualCount（如 6.5）；
        - 数据日期：该记录的日期（见 _record_data_date），卡片据此标注这组数据的真实日期。
        返回：
        {
          code: {
            "status": "搬运任务：X，移动任务：Y，任务总数：Z，完成总数：W" | "无数据",
            "stats": {
                "total_tasks": int, "finished_tasks": int,
                "completion_rate": float|None, "manual_switch_count": float|None,
                "data_date": "YYYY-MM-DD"|None,
            },
          }
        }
        未出现在返回 dict 中的项目码表示无数据（status="无数据"、stats 全 0）。
        """
        if not project_codes:
            return {}
        db = SessionLocal()
        try:
            sql = text("""
            SELECT
                cd.project,
                JSON_EXTRACT(
                    JSON_EXTRACT(cd.`data`, '$.data[0].dataIndicators.taskNumber'),
                    '$.carry'
                ) AS total_carry,
                JSON_EXTRACT(
                    JSON_EXTRACT(cd.`data`, '$.data[0].dataIndicators.taskNumber'),
                    '$.navigate'
                ) AS total_navigate,
                JSON_EXTRACT(
                    JSON_EXTRACT(cd.`data`, '$.data[0].dataIndicators.taskNumber'),
                    '$.totalTasks'
                ) AS total_totalTasks,
                JSON_EXTRACT(
                    JSON_EXTRACT(cd.`data`, '$.data[0].dataIndicators.taskNumber'),
                    '$.finishedTasks'
                ) AS total_finishedTasks,
                JSON_UNQUOTE(
                    JSON_EXTRACT(
                        JSON_EXTRACT(cd.`data`, '$.data[0].dataIndicators.taskNumber'),
                        '$.completionRate'
                    )
                ) AS latest_completion_rate,
                JSON_EXTRACT(
                    JSON_EXTRACT(cd.`data`, '$.data[0].averageManualCount'),
                    '$.averageManualCount'
                ) AS latest_manual_count,
                JSON_UNQUOTE(JSON_EXTRACT(cd.`data`, '$.start_time')) AS data_start_time,
                cd.time_str AS record_time_str
            FROM collection_data cd
            JOIN (
                SELECT project, MAX(start_time_int) AS max_start
                FROM collection_data
                WHERE indicator = 'GroupEfficiency'
                AND project IN :codes
                GROUP BY project
            ) t ON t.project = cd.project AND cd.start_time_int = t.max_start
            WHERE cd.indicator = 'GroupEfficiency'
            """).bindparams(bindparam("codes", expanding=True))
            rows = db.execute(sql, {"codes": list(project_codes)}).fetchall()

            metrics: Dict[str, Dict] = {}
            for row in rows:
                total_carry = int(_to_float_or_none(row.total_carry) or 0)
                total_navigate = int(_to_float_or_none(row.total_navigate) or 0)
                total_tasks = int(_to_float_or_none(row.total_totalTasks) or 0)
                finished_tasks = int(_to_float_or_none(row.total_finishedTasks) or 0)
                metrics[row.project] = {
                    "status": (
                        f"搬运任务：{total_carry}，移动任务：{total_navigate}，"
                        f"任务总数：{total_tasks}，完成总数：{finished_tasks}"
                    ),
                    "stats": {
                        "total_tasks": total_tasks,
                        "finished_tasks": finished_tasks,
                        "completion_rate": self._parse_completion_rate(
                            row.latest_completion_rate, total_tasks, finished_tasks
                        ),
                        "manual_switch_count": _to_float_or_none(row.latest_manual_count),
                        "data_date": _record_data_date(row.data_start_time, row.record_time_str),
                    },
                }
            return metrics
        finally:
            db.close()

    @staticmethod
    def _parse_completion_rate(raw, total_tasks: int, finished_tasks: int) -> Optional[float]:
        """解析 collection_data 中的完成率字段为小数。

        字段为百分比字符串（如 "90%"、"90.5%"）或小数（如 0.9），
        缺失/非法时回退为 finished_tasks / total_tasks。
        """
        if raw is not None:
            try:
                text = str(raw).strip()
                if text.endswith("%"):
                    return round(float(text[:-1]) / 100, 4)
                return round(float(text), 4)
            except (TypeError, ValueError):
                pass
        return round(finished_tasks / total_tasks, 4) if total_tasks else None

    def get_task_execution_status_7d(self, project_code: str) -> str:
        db = SessionLocal()
        try:
            sql = """
            SELECT 
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'), 
                        '$.carry'
                    )
                ) AS total_carry,
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'), 
                        '$.navigate'
                    )
                ) AS total_navigate,
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'), 
                        '$.totalTasks'
                    )
                ) AS total_totalTasks,
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'), 
                        '$.finishedTasks'
                    )
                ) AS total_finishedTasks
            FROM collection_data
            WHERE project = :project
            AND indicator = 'GroupEfficiency'
            AND start_time_int >= UNIX_TIMESTAMP(NOW() - INTERVAL 7 DAY)
            """
            result = db.execute(text(sql), {"project": project_code}).fetchone()
            
            if result:
                total_carry = int(result.total_carry or 0)
                total_navigate = int(result.total_navigate or 0)
                total_totalTasks = int(result.total_totalTasks or 0)
                total_finishedTasks = int(result.total_finishedTasks or 0)
                
                return f"搬运任务：{total_carry}，移动任务：{total_navigate}，任务总数：{total_totalTasks}，完成总数：{total_finishedTasks}"
            else:
                return "无数据"
        finally:
            db.close()

    def get_task_execution_stats_7d(self, project_code: str) -> Dict:
        db = SessionLocal()
        try:
            sql = """
            SELECT
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'),
                        '$.totalTasks'
                    )
                ) AS total_totalTasks,
                SUM(
                    JSON_EXTRACT(
                        JSON_EXTRACT(`data`, '$.data[0].dataIndicators.taskNumber'),
                        '$.finishedTasks'
                    )
                ) AS total_finishedTasks
            FROM collection_data
            WHERE project = :project
            AND indicator = 'GroupEfficiency'
            AND start_time_int >= UNIX_TIMESTAMP(NOW() - INTERVAL 7 DAY)
            """
            result = db.execute(text(sql), {"project": project_code}).fetchone()

            total_tasks = int(result.total_totalTasks or 0) if result else 0
            finished_tasks = int(result.total_finishedTasks or 0) if result else 0
            completion_rate = round(finished_tasks / total_tasks, 4) if total_tasks else None

            return {
                "total_tasks": total_tasks,
                "finished_tasks": finished_tasks,
                "completion_rate": completion_rate,
            }
        finally:
            db.close()

    def create_license(self, license_data: Dict) -> Dict:
        from app.modules.admin.models_das.models import ProjectLicense
        from datetime import datetime
        
        db = SessionLocal()
        try:
            license_data['created_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            
            db_license = ProjectLicense(**license_data)
            db.add(db_license)
            db.commit()
            db.refresh(db_license)
            
            license_dict = {
                "id": db_license.id,
                "project_code": db_license.project_code,
                "machine_code": db_license.machine_code,
                "apply_time": db_license.apply_time,
                "expire_time": db_license.expire_time,
                "license_code": db_license.license_code,
                "applicant": db_license.applicant,
                "applicant_id": db_license.applicant_id,
                "max_vehicles": db_license.max_vehicles,
                "created_at": db_license.created_at
            }
            # 新增 licence → 授权包版本 +1
            self.bump_export_version(db_license.project_code)
            return license_dict
        finally:
            db.close()

    def delete_license(self, license_id: int) -> bool:
        """按 ID 删除项目授权（撤销）。不存在返回 False。"""
        from app.modules.admin.models_das.models import ProjectLicense

        db = SessionLocal()
        try:
            license = db.query(ProjectLicense).filter(ProjectLicense.id == license_id).first()
            if not license:
                return False
            project_code = license.project_code
            db.delete(license)
            db.commit()

            # 撤销 licence → 授权包版本 +1
            self.bump_export_version(project_code)
            return True
        finally:
            db.close()

    def bump_export_version(self, project_code: str) -> None:
        """项目 licence/人员变更时 +1 授权包版本号并刷新变更时间（独立事务，失败静默）。"""
        import time as _time
        db = SessionLocal()
        try:
            db.query(Project).filter(Project.code == project_code).update({
                Project.export_version: Project.export_version + 1,
                Project.export_version_updated_at: int(_time.time()),
            })
            db.commit()
        except Exception:
            db.rollback()
        finally:
            db.close()

    def bump_export_version_for_user(self, user_id: str) -> None:
        """用户 USP 密码变更时，对其所属的所有项目 +1 授权包版本号。

        导出的 user_list 中包含每个成员的 USP 密码，密码变更会导致授权包实质内容变化，
        因此需触发版本号递增让项目侧感知到需要重新拉取。
        """
        db = SessionLocal()
        try:
            # 查 user_project_roles 拿到该用户关联的所有 project_id（排除全局角色）
            rows = db.execute(user_project_roles.select().where(
                user_project_roles.c.user_id == user_id,
                user_project_roles.c.project_id.isnot(None),
            )).fetchall()
            project_ids = list({row.project_id for row in rows})
            if not project_ids:
                return

            # 批量查 project.code，对每个项目独立 bump（每个 bump 自带独立事务）
            projects = db.query(Project.code).filter(Project.id.in_(project_ids)).all()
            for (code,) in projects:
                self.bump_export_version(code)
        finally:
            db.close()

    def _get_user_name_by_username(self, username: str) -> str:
        try:
            url = f"{AUTH_SERVICE_BASE_URL}/users/{username}/detail"
            response = requests.get(url, timeout=5)
            if response.status_code == 200:
                user_data = response.json()
                return user_data.get("name", username)
        except Exception:
            pass
        return username
    
    def get_licenses_by_project_code(self, project_code: str, type: str = 'last') -> List[Dict]:
        from app.modules.admin.models_das.models import ProjectLicense, Project

        db = SessionLocal()
        try:
            # 兼容历史数据：project_license.project_code 早期可能存的是项目名称而非项目代码，
            # 因此按项目代码查出项目名称后，同时匹配 code 与 name。
            match_values = [project_code]
            project = db.query(Project).filter(Project.code == project_code).first()
            if project and project.name and project.name != project_code:
                match_values.append(project.name)

            query = db.query(ProjectLicense).filter(ProjectLicense.project_code.in_(match_values))

            if type == 'last':
                license = query.order_by(ProjectLicense.created_at.desc()).first()
                if license:
                    license_dict = {
                        "id": license.id,
                        "project_code": license.project_code,
                        "machine_code": license.machine_code,
                        "apply_time": license.apply_time,
                        "expire_time": license.expire_time,
                        "license_code": license.license_code,
                        "applicant": license.applicant,
                        "applicant_id": license.applicant_id,
                        "max_vehicles": license.max_vehicles,
                        "created_at": license.created_at
                    }
                    return [license_dict]
                else:
                    return []
            else:
                licenses = query.order_by(ProjectLicense.created_at.desc()).all()
                license_list = []
                for license in licenses:
                    license_dict = {
                        "id": license.id,
                        "project_code": license.project_code,
                        "machine_code": license.machine_code,
                        "apply_time": license.apply_time,
                        "expire_time": license.expire_time,
                        "license_code": license.license_code,
                        "applicant": license.applicant,
                        "applicant_id": license.applicant_id,
                        "max_vehicles": license.max_vehicles,
                        "created_at": license.created_at
                    }
                    license_list.append(license_dict)
                return license_list
        finally:
            db.close()

project_service = ProjectService()

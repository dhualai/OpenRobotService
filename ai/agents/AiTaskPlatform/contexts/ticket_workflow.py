"""工单详情页的流程提示。仅描述可见入口，不授予权限或执行操作。"""
import asyncio
import logging

logger = logging.getLogger("TASK_AGENT")

UNKNOWN = "未核实工单状态，请先在详情页核对状态和当前处理人。"


def workflow_guide(ticket, roles=None, operator=False):
    """与 TaskDetailPage.getActionButtons 对齐，输出只包含角色和固定文案。"""
    mine = bool(roles and roles.is_assignee)
    creator = bool(roles and roles.is_creator)
    principal = bool(roles and roles.is_principal)
    special = ticket.task_type in {"requirement", "release", "fix"}
    handler = "你作为处理人" if mine else "当前处理人"
    owner = "你作为提单人" if creator else "提单人"
    reporter = owner
    if principal and not creator:
        reporter = "你作为已确认跟进的被代理人"
    elif not creator:
        reporter += "或已确认跟进的被代理人"
    closer = reporter
    if special and not (creator or principal):
        closer = handler if mine else reporter + "或处理人"
    status = ticket.status
    if status == "draft":
        step = f"草稿。{owner}" + ("从进度卡启动工单。" if special else "编辑草稿或启动工单。")
    elif status == "new":
        if not ticket.assigned_to:
            return "新建，尚未指派。请有派单权限的人员先指派处理人。"
        entry = "按进度卡推进当前步骤" if special or ticket.curr_step_id is not None else "点「启动工单」"
        step = f"新建。{handler}{entry}。"
    elif status == "in_progress":
        step = (f"处理中。问题解决后，{handler}点「处理完成」，填写解决方式并提交，"
                f"变为已解决后再由{closer}点「确认关闭」。无法解决时，处理人点「无法解决」交提单方确认。")
        if operator:
            step += "你也可点「暂停工单」。"
    elif status == "pending":
        if (mine and creator) or (ticket.assigned_to and ticket.assigned_to == ticket.created_by):
            step = f"已挂起。{owner}兼当前处理人可点「重新发起」或「关闭工单」。"
        else:
            step = f"已挂起。{handler}点「继续处理」。"
    elif status in {"pending_requested", "unsolvable_requested"}:
        request = "暂停" if status == "pending_requested" else "无法解决"
        step = f"待确认{request}。{reporter}在「工单阶段性处理」卡片确认或驳回。"
    elif status == "unsolvable":
        step = f"已确认无法解决。如要恢复排查，{handler}点「继续处理」。"
    elif status == "resolved":
        step = f"已解决。{closer}核实后点「确认关闭」，仍有问题点「未解决」返回处理。"
        if mine and not (special or creator or principal or operator):
            step += "你是处理人，请提单方确认结果。"
    elif status == "closed":
        step = f"已关闭，无需再关单。如需归档，{handler}点「知识沉淀」。"
    elif status == "archiving":
        return "归档中。请核对知识沉淀进度，草稿或驳回由处理人编辑提交，已提交由审核人审核。"
    elif status in {"archived", "canceled", "cancelled"}:
        return ("已归档" if status == "archived" else "已取消") + "，没有后续流转按钮。"
    else:
        return UNKNOWN
    if status in {"new", "in_progress", "pending"} and ticket.assigned_to:
        step += f"{handler}还可点「重新指派」选接手人、转派类型并填原因，或「退回工单」填原因、「升级上报」。"
    if operator and status != "draft":
        step += "你有工单操作权限，可代办当前步骤。"
    return step


async def load_workflow(task_id, username):
    try:
        from app.core.db import AsyncSessionLocal
        from app.models.task import Task
        from sqlalchemy.orm import load_only

        async with AsyncSessionLocal() as db:
            ticket = await db.get(Task, int(task_id), options=[load_only(
                Task.status, Task.task_type, Task.created_by, Task.assigned_to, Task.customer, Task.curr_step_id,
            )])
            if ticket is None:
                return UNKNOWN
            if username:
                try:
                    from app.core.database import get_user_with_roles
                    from app.core.ticket_roles import get_ticket_roles
                    from app.modules.admin.api.auth import has_permission_code

                    user = await asyncio.to_thread(get_user_with_roles, username)
                    if user:
                        operator = has_permission_code(user, "backend:tasks:operate")
                        roles = await get_ticket_roles(db, ticket, user, can_operate=operator)
                        return workflow_guide(ticket, roles, operator)
                except Exception:
                    logger.warning("无法核实提问人角色，按角色说明流程", exc_info=True)
            return workflow_guide(ticket)
    except Exception:
        logger.warning("读取工单流程失败", exc_info=True)
        return UNKNOWN

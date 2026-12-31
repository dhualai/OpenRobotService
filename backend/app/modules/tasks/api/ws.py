"""tasks 模块 WebSocket —— 评论区实时订阅（轻量 IM 模式）。

端点：GET /api/tasks/{task_id}/ws  （无 query token）
鉴权：首帧鉴权 —— 连接建立后客户端先发 {type:'auth', token:'<JWT>'}，服务端校验通过
      才进入业务循环。这样 ALLOW_JWT_QUERY_PARAM=False 后 WS 也不用把 token 放 URL。
      参考 Slack / Discord 的 WS 首帧鉴权模式。
房间模型：按 task_id 分房间，维护连接集合 / 在线成员 / typing 态。
广播事件：comment.created / comment.updated / comment.deleted / presence / typing /
         read_receipt / task.updated / pong。

本模块导出若干 `ws_broadcast_*` 供 REST 评论/状态接口在写库成功后调用，
实现「写走 REST、变更实时推送」的发布-订阅模式。

已读回执相关改造（已读名单更新不及时根因治理）：
- P1 上报逻辑下沉到 `app/modules/tasks/read_receipt.py`（批量幂等 upsert + 分块失败隔离
  + 评论归属校验），本文件只负责收帧与广播；
- P2 同步 ORM 一律经 `run_in_threadpool` 移出事件循环，避免大批量上报阻塞整个进程；
- P2 跨进程广播由 `RoomHub`（Redis pub/sub）承载，Redis 不可用时自动降级为单进程。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Dict, Optional, Set

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.database import get_user_with_roles
from app.core.db import SessionLocal
from app.core.security import decode_token
from app.modules.tasks.read_receipt import (
    READ_RECORDS_SNAPSHOT_LIMIT,
    read_cursor_map,
    read_records_map,
    report_read_sync,
)
from app.modules.tasks.schemas.ticket import TicketCommentResponse
from app.modules.tasks.ws_hub import RoomHub

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_CONN_PER_USER = 5


def restricted_review_room(task_id, user):
    from sqlalchemy import select
    from app.models.task import ArchiveReport
    from app.core.user_identity import user_matches

    with SessionLocal() as review_db:
        report = review_db.execute(select(ArchiveReport.reviewer, ArchiveReport.submit_status)
            .where(ArchiveReport.task_id == task_id).order_by(ArchiveReport.version.desc()).limit(1)).first()
        return bool(report and report.submit_status != "approved" and user_matches(user, report.reviewer))


def _welcome_snapshot(task_id: int) -> Dict[str, object]:
    """构建 welcome 快照（已读游标 + 已读名单）：独立短会话，查完立即结束事务。

    历史实现把同一个 Session 复用在整条 WS 连接上，而 SQLAlchemy 默认
    ``autocommit=False`` —— 只读查询也会开事务，且不提交就一直是 idle-in-transaction。
    事务期间持有的表级元数据锁（MDL）会一直挂到连接断开，导致任何
    ``ALTER TABLE``（部署补列）都排到 ``lock_wait_timeout`` 后报 1205。
    因此这里（以及 ``_report_read_once``）一律「一次操作一个会话」。
    """
    read_map: Dict[str, object] = {}
    read_records: Dict[str, object] = {}
    with SessionLocal() as snap:
        try:
            read_map = read_cursor_map(snap, task_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"welcome 已读游标查询失败 task_id={task_id}: {exc}")
        try:
            read_records = read_records_map(snap, task_id, None, READ_RECORDS_SNAPSHOT_LIMIT)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"welcome 已读名单查询失败 task_id={task_id}: {exc}")
        # 只读事务显式收尾：close() 也会回滚，这里写明意图，避免以后被改成复用会话
        snap.rollback()
    return {"read_map": read_map, "read_records": read_records}


def _report_read_once(
    task_id: int,
    comment_ids,
    username: str,
    name: Optional[str],
    avatar_resource_id: Optional[int],
    last_read_comment_id,
) -> Dict[str, object]:
    """单次已读上报：独立短会话，写完即关（事务不跨帧存活）。"""
    with SessionLocal() as db:
        return report_read_sync(
            db,
            task_id,
            comment_ids,
            username,
            name=name,
            avatar_resource_id=avatar_resource_id,
            last_read_comment_id=last_read_comment_id,
        )


def _build_redis_url() -> Optional[str]:
    """跨进程广播用的 Redis 地址；可用环境变量关闭（关闭后纯本地广播）。"""
    flag = os.getenv("WS_HUB_REDIS_ENABLED", "true").strip().lower()
    if flag not in ("1", "true", "yes", "on"):
        return None
    return f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"


hub = RoomHub(redis_url=_build_redis_url())


class WsConnection:
    __slots__ = ("ws", "username", "name", "avatar_resource_id", "task_id", "last_ping")

    def __init__(self, ws: WebSocket, username: str, name: str, task_id: int, avatar_resource_id: Optional[int] = None) -> None:
        self.ws = ws
        self.username = username
        self.name = name
        self.avatar_resource_id = avatar_resource_id
        self.task_id = task_id
        self.last_ping = time.monotonic()

    async def send(self, payload: dict) -> None:
        try:
            if await run_in_threadpool(restricted_review_room, self.task_id, {"username": self.username}):
                await self.ws.close(code=4403)
                return
        except Exception:
            await self.ws.close(code=4503)
            return
        try:
            await self.ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # pragma: no cover - 连接已断
            pass


class ConnectionManager:
    """房间连接集合委托给 RoomHub（支持跨进程），typing 态仍留在进程内。"""

    def __init__(self, room_hub: RoomHub) -> None:
        self.hub = room_hub
        self.typing: Dict[int, Set[str]] = {}

    async def connect(self, task_id: int, conn: WsConnection) -> None:
        self.hub.add(task_id, conn)
        await self._broadcast_presence(task_id)

    async def disconnect(self, task_id: int, conn: WsConnection) -> None:
        self.hub.discard(task_id, conn)
        if not self.hub.members(task_id):
            self.typing.pop(task_id, None)
        await self._broadcast_presence(task_id)

    def online_members(self, task_id: int) -> list[dict]:
        """按 username 去重（多客户端同用户算一人），返回 [{username, name, avatar_resource_id}]。"""
        seen: set[str] = set()
        result: list[dict] = []
        for c in self.hub.members(task_id):
            if c.username in seen:
                continue
            seen.add(c.username)
            result.append({
                "username": c.username,
                "name": c.name,
                "avatar_resource_id": c.avatar_resource_id,
            })
        return result

    async def broadcast(self, task_id: int, payload: dict) -> None:
        await self.hub.broadcast(task_id, payload)

    async def _broadcast_presence(self, task_id: int) -> None:
        await self.broadcast(task_id, {"type": "presence", "online": self.online_members(task_id)})

    async def set_typing(self, task_id: int, username: str, value: bool) -> None:
        self.typing.setdefault(task_id, set())
        if value:
            self.typing[task_id].add(username)
        else:
            self.typing[task_id].discard(username)
        # 广播给房间所有人（前端忽略自己的 username）
        await self.broadcast(task_id, {"type": "typing", "username": username, "value": value})


manager = ConnectionManager(hub)


@router.websocket("/{task_id}/ws")
async def ws_task_room(websocket: WebSocket, task_id: int):
    # 先 accept（WS 协议要求先 accept 才能收发消息）
    await websocket.accept()

    # 首帧鉴权：期望客户端发 {type:'auth', token:'<JWT>'}
    # 原来的 query token 方式已废弃 —— 那样 token 会落 Nginx access log / Referer
    # ALLOW_JWT_QUERY_PARAM=False 后 WS 也不能用 URL 传 token
    username: Optional[str] = None
    name: Optional[str] = None
    avatar_resource_id = None
    auth_code = None
    auth_timeout = 10  # 等首帧 10 秒，超时视为未鉴权

    try:
        auth_raw = await asyncio.wait_for(websocket.receive_text(), timeout=auth_timeout)
        auth_msg = json.loads(auth_raw)
        if auth_msg.get("type") != "auth":
            auth_code = 4401
            logger.warning(f"[ws] 首帧不是 auth: task={task_id} got_type={auth_msg.get('type')}")
        else:
            token = auth_msg.get("token", "")
            payload = decode_token(token) if token else None
            if not payload or not payload.get("sub"):
                auth_code = 4401
                logger.warning(f"[ws] 首帧 auth 无效 token: task={task_id}")
            else:
                username = payload["sub"]
                user = get_user_with_roles(username)
                if user is None:
                    auth_code = 4404
                    logger.warning(f"[ws] 用户不存在: task={task_id} username={username}")
                else:
                    name = user.get("name") or username
                    avatar_resource_id = user.get("avatar_resource_id")
    except asyncio.TimeoutError:
        auth_code = 4401
        logger.warning(f"[ws] 首帧 auth 超时 ({auth_timeout}s): task={task_id}")
    except json.JSONDecodeError:
        auth_code = 4401
        logger.warning(f"[ws] 首帧不是有效 JSON: task={task_id}")
    except WebSocketDisconnect:
        return

    # 鉴权后再加会议室限制检查
    if auth_code is None:
        try:
            if await run_in_threadpool(restricted_review_room, task_id, {"username": username}):
                auth_code = 4403
        except Exception:
            auth_code = 4503

    if auth_code is not None:
        # 先发 error 帧让前端知道为啥拒绝，再 close
        try:
            await websocket.send_json({"type": "error", "code": auth_code, "message": "鉴权失败"})
        except Exception:
            pass
        await websocket.close(code=auth_code)
        return

    # 鉴权通过，发 auth_ok 帧确认
    try:
        await websocket.send_json({"type": "auth_ok"})
    except Exception:
        return

    conn = WsConnection(websocket, username, name, task_id, avatar_resource_id)
    await manager.connect(task_id, conn)

    # 3/4 两步一律用「短会话」：会话只在一次查询/写入内存在，绝不跨帧复用。
    #    原因见 _welcome_snapshot 的注释（长事务会把表的元数据锁挂到连接断开）。
    try:
        # 3. welcome：在线成员 + 各用户已读游标 + 已读名单快照
        #    同步 ORM 走线程池，避免大工单快照查询阻塞事件循环
        snapshot = await run_in_threadpool(_welcome_snapshot, task_id)
        await conn.send({
            "type": "welcome",
            "you": username,
            "online": manager.online_members(task_id),
            "read_map": snapshot["read_map"],
            "read_records": snapshot["read_records"],
        })
        # 4. 接收客户端帧
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "ping":
                conn.last_ping = time.monotonic()
                await conn.send({"type": "pong"})
            elif mtype == "typing":
                await manager.set_typing(task_id, username, bool(msg.get("value")))
            elif mtype == "read":
                # 已读上报：明细（飞书式名单）+ 游标（兼容旧前端人数统计）都维护。
                # 写入逻辑在 read_receipt 中：批量幂等 upsert + 分块失败隔离 + 评论归属校验。
                try:
                    result = await run_in_threadpool(
                        _report_read_once,
                        task_id,
                        msg.get("comment_ids"),
                        username,
                        name,
                        avatar_resource_id,
                        msg.get("last_read_comment_id"),
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.error(f"已读回执写入失败 task_id={task_id}: {exc}")
                    result = None
                if result is not None:
                    # 广播：游标回执（兼容旧前端）+ 名单增量（新前端名单弹层）
                    await manager.broadcast(task_id, {
                        "type": "read_receipt",
                        "username": username,
                        "last_read_comment_id": result["last_read_comment_id"],
                        "comment_ids": result["comment_ids"],
                        "records": result["records"],
                    })
            # 其他类型忽略
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        logger.warning(f"WS 连接异常 task_id={task_id} user={username}: {e}")
    finally:
        await manager.disconnect(task_id, conn)


# ─────────────────────────────────────────────────────────────────────────────
# 供 REST 评论/状态接口调用的广播封装（调用方应自行 try/except，失败不影响主流程）
# ─────────────────────────────────────────────────────────────────────────────

def _comment_payload(comment) -> dict:
    """把 ORM 评论序列化为与 TicketCommentResponse 一致的 dict（前端零解析差异）。"""
    return TicketCommentResponse.model_validate(comment).model_dump(mode="json")


async def ws_broadcast_comment(event: str, task_id: int, comment) -> None:
    """event: 'comment.created' | 'comment.updated'"""
    if not comment.is_public:
        return
    payload = _comment_payload(comment)
    await manager.broadcast(task_id, {"type": event, "comment": payload})


async def ws_broadcast_comment_deleted(task_id: int, comment_id: int) -> None:
    await manager.broadcast(task_id, {"type": "comment.deleted", "id": comment_id})


async def ws_broadcast_read_receipt(
    task_id: int,
    username: str,
    records: list[dict],
    comment_ids: Optional[list[int]] = None,
    last_read_comment_id: Optional[int] = None,
) -> None:
    """广播已读回执（REST 兜底通道上报成功时调用，让在线成员实时看到名单变化）。"""
    await manager.broadcast(task_id, {
        "type": "read_receipt",
        "username": username,
        "last_read_comment_id": last_read_comment_id,
        "comment_ids": comment_ids or [],
        "records": records,
    })


def _task_updated_payload(obj) -> dict:
    status = getattr(obj, "status", None)
    status = status.value if hasattr(status, "value") else (str(status) if status else None)
    updated_at = getattr(obj, "updated_at", None)
    updated_at = updated_at.isoformat() if hasattr(updated_at, "isoformat") else (str(updated_at) if updated_at else None)
    return {
        "type": "task.updated",
        "task_id": getattr(obj, "id", None),
        "status": status,
        "assigned_to": getattr(obj, "assigned_to", None),
        "assigned_to_name": getattr(obj, "assigned_to_name", None),
        "updated_at": updated_at,
    }


async def ws_broadcast_task_updated(task_id: int, obj) -> None:
    await manager.broadcast(task_id, _task_updated_payload(obj))


async def ws_broadcast_proxy_relation(
    task_id: int,
    relation_id: int,
    relation_status: str,
    principal_id: Optional[str] = None,
    agent_id: Optional[str] = None,
) -> None:
    """代理关系变更事件（新增事件名，不改既有事件）。

    前端据此刷新：详情页关系横幅、列表卡片关系胶囊、「待我跟进」角标。

    注意：不对未参与人暴露身份——principal_id / agent_id 仅用于前端**本地**比对
    当前登录用户，不用于展示他人信息（姓名由 REST 接口按权限返回）。
    """
    await manager.broadcast(task_id, {
        "type": "proxy_relation.changed",
        "task_id": task_id,
        "relation_id": relation_id,
        "relation_status": relation_status,
        "principal_id": principal_id,
        "agent_id": agent_id,
    })

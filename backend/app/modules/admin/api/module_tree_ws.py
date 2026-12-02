"""责任模块树 WebSocket —— 多人维护实时广播。

端点：GET /api/admin/module-tree/ws（无 query token）
鉴权：首帧鉴权 —— 连接建立后客户端先发 {type:'auth', token:'<JWT>'}，服务端校验通过
      才进入业务循环。这样 token 不进 URL，不会落 Nginx access log / Referer。
房间模型：全局单房间（所有责任树编辑者共享），维护连接集合 / 在线成员。
广播事件：
  - presence             在线人员列表
  - module_tree.updated  某产品树被他人修改：{ by, product }，前端据此重拉/合并

写 REST 接口在保存成功后调用 `ws_broadcast_module_tree_updated(product, by)`，
实现「写走 REST、变更实时推送」的发布-订阅模式。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Dict, Optional, Set

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.database import get_user_with_roles
from app.core.security import decode_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/module-tree")

MAX_CONN_PER_USER = 5


class ModuleTreeConnection:
    __slots__ = ("ws", "username", "name", "last_ping")

    def __init__(self, ws: WebSocket, username: str, name: str) -> None:
        self.ws = ws
        self.username = username
        self.name = name
        self.last_ping = time.monotonic()

    async def send(self, payload: dict) -> None:
        try:
            await self.ws.send_text(json.dumps(payload, ensure_ascii=False))
        except Exception:  # pragma: no cover - 连接已断
            pass


class ModuleTreeManager:
    def __init__(self) -> None:
        self.connections: Set[ModuleTreeConnection] = set()

    async def connect(self, conn: ModuleTreeConnection) -> None:
        self.connections.add(conn)
        await self._broadcast_presence()

    async def disconnect(self, conn: ModuleTreeConnection) -> None:
        self.connections.discard(conn)
        await self._broadcast_presence()

    def online_members(self) -> list[dict]:
        """按 username 去重（多客户端同用户算一人），返回 [{username, name}]。"""
        seen: set[str] = set()
        result: list[dict] = []
        for c in self.connections:
            if c.username in seen:
                continue
            seen.add(c.username)
            result.append({"username": c.username, "name": c.name})
        return result

    async def broadcast(self, payload: dict) -> None:
        for conn in list(self.connections):
            await conn.send(payload)

    async def _broadcast_presence(self) -> None:
        await self.broadcast({"type": "presence", "online": self.online_members()})


manager = ModuleTreeManager()


@router.websocket("/ws")
async def ws_module_tree(websocket: WebSocket):
    # 先 accept（WS 协议要求先 accept 才能收发消息）
    await websocket.accept()

    # 首帧鉴权
    username: Optional[str] = None
    name: Optional[str] = None
    auth_code = None
    auth_timeout = 10

    try:
        auth_raw = await asyncio.wait_for(websocket.receive_text(), timeout=auth_timeout)
        auth_msg = json.loads(auth_raw)
        if auth_msg.get("type") != "auth":
            auth_code = 4401
            logger.warning(f"[ws-module-tree] 首帧不是 auth: got_type={auth_msg.get('type')}")
        else:
            token = auth_msg.get("token", "")
            payload = decode_token(token) if token else None
            if not payload or not payload.get("sub"):
                auth_code = 4401
            else:
                username = payload["sub"]
                user = get_user_with_roles(username)
                if user is None:
                    auth_code = 4404
                else:
                    name = user.get("name") or username
    except asyncio.TimeoutError:
        auth_code = 4401
        logger.warning(f"[ws-module-tree] 首帧 auth 超时 ({auth_timeout}s)")
    except json.JSONDecodeError:
        auth_code = 4401
    except WebSocketDisconnect:
        return

    if auth_code is not None:
        try:
            await websocket.send_json({"type": "error", "code": auth_code})
        except Exception:
            pass
        await websocket.close(code=auth_code)
        return

    # 鉴权通过，发 auth_ok 确认
    try:
        await websocket.send_json({"type": "auth_ok"})
    except Exception:
        return

    conn = ModuleTreeConnection(websocket, username, name)
    await manager.connect(conn)

    try:
        # welcome
        await conn.send({
            "type": "welcome",
            "you": username,
            "online": manager.online_members(),
        })
        # 接收客户端帧
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "ping":
                conn.last_ping = time.monotonic()
                await conn.send({"type": "pong"})
            # 其它类型忽略（本房间只做广播，不发上行业务）
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        logger.warning(f"责任树 WS 连接异常 user={username}: {e}")
    finally:
        await manager.disconnect(conn)


async def ws_broadcast_module_tree_updated(product: str, by: str) -> None:
    """REST 保存成功后调用：广播「某产品树被修改」。

    调用方应自行 try/except，失败不影响主流程。
    """
    payload = {"type": "module_tree.updated", "product": product, "by": by}
    try:
        await manager.broadcast(payload)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"责任树 WS 广播失败: {e}")

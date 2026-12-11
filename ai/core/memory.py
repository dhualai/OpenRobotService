"""
对话上下文管理

- Redis 可用 → 持久化存储（服务重启保留）
- Redis 不可用 → 内存 dict（服务重启丢失，但无需任何外部服务）
"""
import asyncio
import json
import time
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field

from ai.config import get_ai_config
from ai.exceptions import ServiceUnavailableError
from ai.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class SessionMemory:
    """会话记忆"""
    session_id: str
    turns: List[Dict[str, str]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


class MemoryManager:
    """
    会话记忆管理

    优先 Redis，连接失败自动降到内存模式。
    """

    def __init__(self, redis_url: str, max_turns: int = 10, ttl: int = 0):
        self.redis_url = redis_url
        self.max_turns = max_turns
        self.ttl = ttl  # 0 = 永久
        self._redis = None
        self._fallback: Dict[str, Dict[str, Any]] = {}
        self._fallback_pending: set = set()
        self._redis_ok: Optional[bool] = None
        self._redis_last_check: float = 0       # 上次尝试 Redis 的时间戳
        self._redis_retry_interval: float = 60.0  # Redis 恢复后重试间隔（秒）
        self._lock = asyncio.Lock()

    async def _ensure_redis(self, for_write: bool = False):
        """懒连接 Redis，失败则自动用内存；每隔 retry_interval 秒重试一次"""
        now = time.time()
        if self._redis_ok is False:
            # 距上次失败不足 retry_interval 秒，不再尝试
            if now - self._redis_last_check < self._redis_retry_interval:
                return None
            # 超过间隔，重置标记允许重试
            self._redis_ok = None
        if self._redis is not None:
            return self._redis
        async with self._lock:
            if self._redis is not None:
                return self._redis
            if self._redis_ok is False:
                return None
            try:
                import redis.asyncio as redis
                self._redis = redis.from_url(
                    self.redis_url, encoding="utf-8", decode_responses=True,
                    socket_connect_timeout=1, socket_timeout=1,
                )
                await self._redis.ping()
                self._redis_ok = True
                self._redis_last_check = now
            except Exception as e:
                self._redis = None
                self._redis_ok = False
                self._redis_last_check = now
                logger.warning(f"Redis 连接失败（将使用内存/MySQL降级）: url={self.redis_url}, error={e}")
        return self._redis

    def _get_key(self, session_id: str) -> str:
        return f"ai:memory:{session_id}"

    async def get_memory(self, session_id: str) -> SessionMemory:
        # 1. 内存兜底优先——save_memory 总是双写，内存数据最新，且绝不会挂起
        if session_id in self._fallback:
            data = self._fallback[session_id]
            turns = data.get("turns", [])
            metadata = data.get("metadata", {})
            self._clamp_context_start(turns, metadata)
            return SessionMemory(session_id=session_id, turns=turns, metadata=metadata)
        # 2. Redis（带超时保护，避免僵死连接挂起整个请求）
        client = await self._ensure_redis()
        if client:
            try:
                data = await asyncio.wait_for(
                    client.get(self._get_key(session_id)), timeout=2.0,
                )
                if data:
                    parsed = json.loads(data)
                    turns = parsed.get("turns", [])
                    metadata = parsed.get("metadata", {})
                    self._clamp_context_start(turns, metadata)
                    return SessionMemory(session_id=session_id, turns=turns, metadata=metadata)
            except (asyncio.TimeoutError, Exception):
                pass
        # 3. MySQL 降级：Redis 和内存都没有时，尝试从 MySQL 加载
        try:
            from ai.core.conversation_store import get_history
            rows = await asyncio.to_thread(get_history, session_id)
            if rows:
                turns = [{"role": r["role"], "content": r["content"]} for r in rows]
                logger.info(f"MySQL 降级加载成功: session={session_id}, turns={len(turns)}")
                return SessionMemory(session_id=session_id, turns=turns)
        except Exception as e:
            logger.error(f"MySQL 降级加载失败: session={session_id}, error={e}", exc_info=True)
        return SessionMemory(session_id=session_id)

    async def save_memory(self, memory: SessionMemory) -> None:
        # turns 是滑动窗口，context_start 是「窗口内下标」；截断砍掉前 N 条时必须
        # 同步把下标前移，否则持久化出去的下标会越界（1211 生产：context_start=10
        # + turns 截到 10 条 → turns[10:] 空切片，字段决策看到空对话）。
        kept = memory.turns[-self.max_turns:]
        dropped = len(memory.turns) - len(kept)
        if dropped > 0:
            self._rebase_context_start(memory, dropped)
        data = {"turns": kept, "metadata": memory.metadata}
        # 始终写入内存兜底（确保服务生命周期内数据不丢失）
        self._fallback[memory.session_id] = data
        # 写 Redis（失败不影响内存数据）
        client = await self._ensure_redis(for_write=True)
        if client:
            try:
                value = json.dumps(data, ensure_ascii=False)
                key = self._get_key(memory.session_id)
                if self.ttl > 0:
                    await client.setex(key, self.ttl, value)
                else:
                    await client.set(key, value)
            except Exception as e:
                logger.warning(f"Redis 写入失败: session={memory.session_id}, error={e}")

    @staticmethod
    def _rebase_context_start(memory: SessionMemory, dropped: int) -> None:
        """turns 前移 dropped 条后，把 agent_state.context_start 同步前移。"""
        state = memory.metadata.get("agent_state")
        if not isinstance(state, dict):
            return
        try:
            current = int(state.get("context_start") or 0)
        except (TypeError, ValueError):
            return
        if current > 0:
            state["context_start"] = max(0, current - dropped)

    @staticmethod
    def _clamp_context_start(turns: List[Dict[str, str]], metadata: Dict[str, Any]) -> None:
        """读侧兜底：历史会话可能已持久化了越界下标（旧版本没做 rebase）。

        下标指向窗口末尾之外时，回退到窗口最后 4 条（≈2 轮对话），
        至少让 LLM 看得到当前这轮发生了什么；绝不能把空切片喂给模型。
        """
        state = metadata.get("agent_state")
        if not isinstance(state, dict) or not turns:
            return
        try:
            current = int(state.get("context_start") or 0)
        except (TypeError, ValueError):
            return
        if current > len(turns):
            state["context_start"] = max(0, len(turns) - 4)

    async def add_turn(
        self, session_id: str, role: str, content: str,
        metadata: Optional[Dict[str, Any]] = None,
        user_id: str = "",
    ) -> SessionMemory:
        memory = await self.get_memory(session_id)
        # role 归一化：外部调用方可能传大写（USER/ASSISTANT），统一小写。
        # 否则截图渲染 `role == "user"` 只认全小写，大写 USER 会被判成助手气泡。
        role = role.lower()
        turn = {"role": role, "content": content}
        if metadata:
            turn["metadata"] = metadata
        memory.turns.append(turn)
        if len(memory.turns) > self.max_turns:
            dropped = len(memory.turns) - self.max_turns
            memory.turns = memory.turns[-self.max_turns:]
            self._rebase_context_start(memory, dropped)
        await self.save_memory(memory)

        # MySQL 双写已禁用：会话管理统一走前端 → backend /api/call/conversations
        # （原 conversation_store.save_message 会创建 title="新会话" 的冗余会话记录）
        # try:
        #     from ai.core.conversation_store import save_message
        #     await asyncio.to_thread(
        #         save_message, session_id=session_id, role=role,
        #         content=content, user_id=user_id,
        #     )
        # except Exception as e:
        #     logger.error(f"MySQL 双写失败: session={session_id}, role={role}, error={e}", exc_info=True)

        return memory

    async def get_context(self, session_id: str, max_turns: Optional[int] = None) -> List[Dict[str, str]]:
        memory = await self.get_memory(session_id)
        turns = memory.turns[-self.max_turns:] if max_turns is None else memory.turns[-max_turns:]
        return [{"role": t["role"], "content": t["content"]} for t in turns]

    async def clear(self, session_id: str) -> None:
        client = await self._ensure_redis()
        if client:
            try:
                await client.delete(self._get_key(session_id))
            except Exception:
                pass
        self._fallback.pop(session_id, None)

    async def clear_all(self) -> int:
        """清空所有会话，返回清除数量"""
        count = 0
        client = await self._ensure_redis()
        if client:
            try:
                keys = await client.keys(self._get_key("*"))
                if keys:
                    count = await client.delete(*keys)
            except Exception:
                pass
        count += len(self._fallback)
        self._fallback.clear()
        return count

    async def add_pending_ticket(self, session_id: str) -> None:
        """将 session 加入待派单列表"""
        client = await self._ensure_redis()
        if client:
            await client.sadd("usp:pending_tickets", session_id)
        self._fallback_pending.add(session_id)

    async def remove_pending_ticket(self, session_id: str) -> None:
        client = await self._ensure_redis()
        if client:
            await client.srem("usp:pending_tickets", session_id)
        self._fallback_pending.discard(session_id)

    async def list_pending_tickets(self) -> list:
        client = await self._ensure_redis()
        if client:
            return list(await client.smembers("usp:pending_tickets"))
        return list(self._fallback_pending)

    async def publish_new_ticket(self, task_id: int) -> None:
        """发布新工单事件到 Redis pub/sub 通道，通知 Worker 立即派单。

        仅发布 task_id 整数，Worker 收到后按 ID 查库补全工单信息再派单，
        避免在消息体中传输可能过期的工单快照。
        """
        client = await self._ensure_redis()
        if client:
            await client.publish("usp:new_ticket", str(task_id))

    async def health_check(self) -> bool:
        client = await self._ensure_redis()
        return client is not None


# 全局单例
_memory_manager: Optional[MemoryManager] = None
_manager_lock = asyncio.Lock()

async def get_memory_manager() -> MemoryManager:
    global _memory_manager
    if _memory_manager is None:
        async with _manager_lock:
            if _memory_manager is None:
                config = get_ai_config()
                _memory_manager = MemoryManager(
                    redis_url=config.redis_url,
                    max_turns=config.redis_max_context_turns,
                    ttl=config.redis_ttl,
                )
    return _memory_manager

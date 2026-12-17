"""双树派单的 LLM 调用缓存。

双树里的 LLM 调用（领域判定 / 叶子权重 / 语义提名 / 选部门 / 多人裁决）都是 temperature=0 的
「同样输入同样输出」型调用，且提示词里已经带着目录内容、工程师职责、工单正文。
所以直接按「提示词全文」做键即可：目录或画像一变，提示词就变，缓存自然失效，不会拿到过期结果。

收益：
  - 重派 / 重试 / 同一张单被反复评估：不再重复付 LLM 的时间和钱；
  - 多个请求同时问同一件事：只发一次（in-flight 合并）；
  - 离线评测调参（比如只改历史召回阈值）：没变的那几步直接命中磁盘缓存，只重算变化的步骤。

只缓存 temperature=0 且返回非空的结果；异常不缓存。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ai.core.logging import get_logger

logger = get_logger("ASSIGNER")


class LlmCallCache:
    def __init__(self, *, enabled: bool = True, ttl_seconds: float = 3600.0, max_entries: int = 512):
        self.enabled = enabled
        self.ttl_seconds = float(ttl_seconds)
        self.max_entries = int(max_entries)
        self._mem: "OrderedDict[Tuple[int, str, int], Tuple[float, str]]" = OrderedDict()
        self._inflight: Dict[Tuple[int, str, int], "asyncio.Future[str]"] = {}
        self._disk: Dict[str, str] = {}
        self._disk_path: Optional[Path] = None
        self._lock = threading.Lock()
        self.hits = 0
        self.disk_hits = 0
        self.misses = 0

    # ── 配置 ──
    def configure(self, *, enabled: Optional[bool] = None, ttl_seconds: Optional[float] = None,
                  max_entries: Optional[int] = None) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if ttl_seconds is not None:
            self.ttl_seconds = float(ttl_seconds)
        if max_entries is not None:
            self.max_entries = int(max_entries)

    def clear(self) -> None:
        with self._lock:
            self._mem.clear()
            self._inflight.clear()
            self._disk.clear()
            self._disk_path = None
            self.hits = self.disk_hits = self.misses = 0

    def stats(self) -> Dict[str, int]:
        return {"hits": self.hits, "disk_hits": self.disk_hits, "misses": self.misses, "size": len(self._mem)}

    # ── 磁盘持久化（评测调参用；线上不开）──
    def use_disk(self, path: str | Path) -> int:
        """挂一个 jsonl 文件做持久缓存，返回已载入条数。键含模型标识，换模型不会串。"""
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        loaded = 0
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    item = json.loads(line)
                    self._disk[item["k"]] = item["v"]
                    loaded += 1
                except Exception:
                    continue
        self._disk_path = p
        return loaded

    @staticmethod
    def _model_tag(llm: Any) -> str:
        return f"{type(llm).__name__}:{getattr(llm, 'model', '') or getattr(llm, 'model_name', '') or ''}"

    @staticmethod
    def _digest(prompt: str) -> str:
        return hashlib.sha1(prompt.encode("utf-8")).hexdigest()

    def _evict(self) -> None:
        while len(self._mem) > self.max_entries:
            self._mem.popitem(last=False)

    # ── 主入口 ──
    async def complete(self, llm: Any, prompt: str, *, max_tokens: int = 2000,
                       temperature: float = 0.0, **kw: Any) -> str:
        if not self.enabled or temperature != 0.0 or kw:
            return await llm.complete(prompt, max_tokens=max_tokens, temperature=temperature, **kw)

        digest = self._digest(prompt)
        key = (id(llm), digest, int(max_tokens))
        now = time.time()

        cached = self._mem.get(key)
        if cached is not None and (now - cached[0]) < self.ttl_seconds:
            self._mem.move_to_end(key)
            self.hits += 1
            return cached[1]

        disk_key = f"{self._model_tag(llm)}|{max_tokens}|{digest}"
        if disk_key in self._disk:
            value = self._disk[disk_key]
            self._mem[key] = (now, value)
            self._evict()
            self.disk_hits += 1
            return value

        pending = self._inflight.get(key)
        if pending is not None:
            self.hits += 1
            return await asyncio.shield(pending)

        loop = asyncio.get_running_loop()
        fut: "asyncio.Future[str]" = loop.create_future()
        self._inflight[key] = fut
        self.misses += 1
        try:
            value = await llm.complete(prompt, max_tokens=max_tokens, temperature=temperature)
        except BaseException as exc:
            self._inflight.pop(key, None)
            if not fut.done():
                fut.set_exception(exc)
                fut.exception()          # 标记已取走，避免「Future exception was never retrieved」
            raise
        self._inflight.pop(key, None)
        if isinstance(value, str) and value.strip():
            self._mem[key] = (time.time(), value)
            self._evict()
            if self._disk_path is not None:
                self._disk[disk_key] = value
                try:
                    with self._lock, self._disk_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({"k": disk_key, "v": value}, ensure_ascii=False) + "\n")
                except Exception as exc:  # 磁盘缓存只是加速，写失败不影响主流程
                    logger.warning(f"LLM 磁盘缓存写入失败: {exc}")
        if not fut.done():
            fut.set_result(value)
        return value


class CachedLLM:
    """只替换 complete()，其余属性原样转给底层 LLM 客户端。"""

    def __init__(self, llm: Any, cache: LlmCallCache):
        self._llm = llm
        self._cache = cache

    async def complete(self, prompt: str, *, max_tokens: int = 2000, temperature: float = 0.0, **kw: Any) -> str:
        return await self._cache.complete(self._llm, prompt, max_tokens=max_tokens, temperature=temperature, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._llm, name)


LLM_CACHE = LlmCallCache()


def wrap_llm(llm: Any, perf: Optional[Dict[str, Any]] = None) -> Any:
    """按配置返回带缓存的 LLM；缓存关闭时原样返回。"""
    if llm is None or isinstance(llm, CachedLLM):
        return llm
    perf = perf or {}
    LLM_CACHE.configure(
        enabled=bool(perf.get("llm_cache", True)),
        ttl_seconds=perf.get("llm_cache_ttl_seconds", 3600),
        max_entries=perf.get("llm_cache_max_entries", 512),
    )
    return CachedLLM(llm, LLM_CACHE) if LLM_CACHE.enabled else llm

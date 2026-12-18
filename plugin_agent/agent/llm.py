"""OpenAI 兼容的 Chat Completions 客户端（支持 function calling）。

从 ai/.env / 环境变量读取 DeepSeek 配置；不打印密钥。
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

import httpx

from .config import LLMSettings, load_llm_settings


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, settings: Optional[LLMSettings] = None):
        self.settings = settings or load_llm_settings()
        if not self.settings.configured:
            raise LLMError(
                "未配置 LLM（需要 DEEPSEEK_API_KEY / PLUGIN_AGENT_LLM_API_KEY）。请检查 ai/.env 或环境变量。"
            )

    @property
    def model(self) -> str:
        return self.settings.model

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        s = self.settings
        payload: Dict[str, Any] = {
            "model": s.model,
            "messages": messages,
            "temperature": s.temperature if temperature is None else temperature,
            "max_tokens": s.max_tokens if max_tokens is None else max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        url = f"{s.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {s.api_key}", "Content-Type": "application/json"}
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = httpx.post(url, headers=headers, json=payload, timeout=timeout or s.timeout)
                if resp.status_code >= 500 or resp.status_code == 429:
                    raise LLMError(f"LLM HTTP {resp.status_code}: {resp.text[:300]}")
                if resp.status_code >= 400:
                    raise LLMError(f"LLM HTTP {resp.status_code}: {resp.text[:500]}")
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise LLMError(f"LLM 响应缺少 choices: {json.dumps(data, ensure_ascii=False)[:300]}")
                msg = choices[0].get("message") or {}
                return {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": msg.get("tool_calls") or [],
                    "reasoning_content": msg.get("reasoning_content") or "",
                    "finish_reason": choices[0].get("finish_reason"),
                    "usage": data.get("usage") or {},
                }
            except (httpx.HTTPError, LLMError) as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
        raise LLMError(f"LLM 调用失败: {last_exc}")

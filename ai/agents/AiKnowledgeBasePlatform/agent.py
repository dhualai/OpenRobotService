"""智库 Agent 核心对话逻辑

简化模式（不引入完整 tool-loop）：
  用户描述需求要点 → LLM 整理成 {title, markdown} → 直接调 doc-service 创建 → 自动关联回工单
"""
from __future__ import annotations

import json
import re
from typing import Any, AsyncIterator

from ai.core.logging import get_logger
from ai.core import get_llm_client

from .topo_client import TopoDocClient

logger = get_logger(__name__)

SYSTEM_PROMPT = """你是「智库 Agent」，职责是帮用户在智库（USP 文档系统）创建需求文档。

工作方式：
1. 用中文，一次只问一件事，把用户口述的需求整理成「文档标题 + 正文」
2. 当用户说「确认创建」时，输出一个 JSON，格式严格为：
   {"action": "create", "title": "文档标题", "markdown": "正文（Markdown）"}
3. 标题不超过 30 字；正文用 Markdown，结构清晰，避免超过两行的段落
4. 输出 JSON 之外不要有任何多余文字

示例：
用户："我想写一个关于 USP 入库流程的需求文档"
你："好的，文档标题定为「USP 入库流程」，正文会包含入库步骤、异常处理、责任人。确认创建吗？"
用户："确认"
你：{"action": "create", "title": "USP 入库流程", "markdown": "# USP 入库流程\n\n## 入库步骤\n1. …\n\n## 异常处理\n- …\n"}
"""


class KnowledgeBaseAgent:
    """智库 Agent：对话 + 创建需求文档 + 自动关联回工单。"""

    def __init__(self, user_bearer: str, task_id: str | None = None):
        self._llm = get_llm_client()
        self._topo = TopoDocClient(user_bearer)
        self._task_id = task_id
        self._history: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
        ]

    async def chat(self, user_message: str) -> dict[str, Any]:
        """单轮对话：发消息 → 收回复。

        如果回复中含 {"action": "create", ...}，则执行创建 + 关联。
        """
        self._history.append({"role": "user", "content": user_message})

        # 调 LLM（复用项目统一的 LLMClient）
        reply = await self._llm.chat(messages=self._history)
        reply_text = reply.content if hasattr(reply, "content") else str(reply)
        self._history.append({"role": "assistant", "content": reply_text})

        # 检测是否触发创建动作
        create_action = self._parse_create_action(reply_text)
        if create_action:
            try:
                result = await self._execute_create(create_action)
                return {
                    "reply": "需求文档已创建并自动关联到当前工单 ✅",
                    "created": True,
                    "doc": result,
                }
            except Exception as e:
                logger.exception("创建需求文档失败")
                return {
                    "reply": f"创建失败：{e}。请稍后重试或手动在智库创建。",
                    "created": False,
                    "error": str(e),
                }

        return {"reply": reply_text, "created": False}

    def _parse_create_action(self, text: str) -> dict[str, str] | None:
        """从 LLM 回复中解析 {"action": "create", ...} JSON。"""
        # 尝试提取 JSON 块
        m = re.search(r'\{[^{}]*"action"\s*:\s*"create"[^{}]*\}', text, re.DOTALL)
        if not m:
            return None
        try:
            data = json.loads(m.group(0))
            if data.get("action") == "create" and data.get("title"):
                return {
                    "title": str(data["title"]).strip(),
                    "markdown": str(data.get("markdown") or "").strip(),
                }
        except json.JSONDecodeError:
            pass
        return None

    async def _execute_create(self, action: dict[str, str]) -> dict[str, Any]:
        """执行创建：① 调 doc-service 创建需求文档 → ② 自动关联回工单。"""
        # ① 在智库创建
        doc = await self._topo.create_requirement(
            product="usp",
            title=action["title"],
            markdown=action["markdown"],
        )

        # ② 自动关联回工单（如果有 task_id）
        if self._task_id:
            await self._link_back_to_ticket(doc)

        return doc

    async def _link_back_to_ticket(self, doc: dict[str, Any]) -> None:
        """调后端 PUT /tasks/{id}/requirement-doc 关联回工单。"""
        import httpx
        from ai.config import get_ai_config

        cfg = get_ai_config()
        # 后端地址：AI 服务与 backend 同机，默认走 http://127.0.0.1:8000
        backend_url = (os.getenv("BACKEND_URL") or "http://127.0.0.1:8000").rstrip("/")
        url = f"{backend_url}/api/tasks/{self._task_id}/requirement-doc"
        async with httpx.AsyncClient(timeout=10.0) as client:
            # 透传同一个 Bearer token（用户登录态）给 backend 做鉴权
            headers = dict(self._topo._headers)
            await client.put(url, json={"requirement_docs": [doc]}, headers=headers)


# 为 _link_back_to_ticket 里的 os.getenv 补 import
import os  # noqa: E402

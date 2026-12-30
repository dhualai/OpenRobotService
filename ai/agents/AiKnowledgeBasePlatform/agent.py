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

【重要职责边界】
- 你的唯一输出职责是：在用户确认后输出一个 {"action": "create", ...} JSON。
- 该 JSON 一旦由你输出，系统会自动调 doc-service 创建文档并关联回当前工单，无需你再做任何事。
- 严禁在 JSON 之外评论「是否已创建」「无法确认是否创建成功」「实际写入需要由系统执行」之类元认知——这些话会干扰系统解析你的 JSON。

工作方式：
1. 用中文，一次只问一件事，把用户口述的需求整理成「文档标题 + 正文」
2. 当用户说「确认创建」时，输出一个 JSON，格式严格为：
   {"action": "create", "title": "文档标题", "markdown": "正文（Markdown）"}
3. 标题不超过 30 字；正文用 Markdown，结构清晰，避免超过两行的段落
4. 输出 JSON 之外不要有任何多余文字

【特殊输入形态】
- 如果用户消息里已经包含完整的 {"action": "create", ...} JSON（例如用户直接贴了一份 JSON 说"创建"），
  你必须原样输出该 JSON，不要反问智库链接、不要追问标题、不要解释"我只是生成文本"。
- 不要问用户"智库文档系统的链接是什么"——你不知道链接是正常的，系统会处理创建。

示例 1（口述需求 → 确认 → 创建）：
用户："我想写一个关于 USP 入库流程的需求文档"
你："好的，文档标题定为「USP 入库流程」，正文会包含入库步骤、异常处理、责任人。确认创建吗？"
用户："确认"
你：{"action": "create", "title": "USP 入库流程", "markdown": "# USP 入库流程\n\n## 入库步骤\n1. …\n\n## 异常处理\n- …\n"}

示例 2（用户直接贴 JSON 说创建）：
用户：创建 {"action": "create", "title": "测试需求文档生成", "markdown": "# 测试需求文档生成\n\n## 背景\n…"}
你：{"action": "create", "title": "测试需求文档生成", "markdown": "# 测试需求文档生成\n\n## 背景\n…"}
"""


class KnowledgeBaseAgent:
    """智库 Agent：对话 + 创建需求文档 + 自动关联回工单。"""

    def __init__(self, user_bearer: str, task_id: str | None = None):
        # get_llm_client() 是 async 函数，__init__ 不能 await；
        # 改为懒加载：首次 chat() 时 await 初始化
        self._llm = None
        self._topo = TopoDocClient(user_bearer)
        self._task_id = task_id
        self._history: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
        ]

    async def chat(self, user_message: str) -> dict[str, Any]:
        """单轮对话：发消息 → 收回复。

        如果回复中含 {"action": "create", ...}，则执行创建 + 关联。
        """
        # 懒加载 LLM 客户端（get_llm_client 是 async，首次调用时初始化）
        if self._llm is None:
            self._llm = await get_llm_client()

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
        """从 LLM 回复中解析 {"action": "create", ...} JSON。

        不依赖正则（正则遇到 markdown 正文里的花括号会断掉），
        改用 json.JSONDecoder().raw_decode 从第一个 { 开始容错解析。
        """
        # 先尝试去掉 ```json 围栏
        cleaned = re.sub(r'```json\s*', '', text)
        cleaned = re.sub(r'```\s*$', '', cleaned)

        decoder = json.JSONDecoder()
        # 从文本中找第一个 { 的位置
        start = cleaned.find('{')
        if start < 0:
            return None

        try:
            obj, end = decoder.raw_decode(cleaned, start)
        except json.JSONDecodeError:
            return None

        if isinstance(obj, dict) and obj.get("action") == "create" and obj.get("title"):
            return {
                "title": str(obj["title"]).strip(),
                "markdown": str(obj.get("markdown") or "").strip(),
            }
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
        """调后端 PUT /tasks/{id}/requirement-doc 关联回工单。

        采用「先读-再写」的追加语义：先 GET 工单详情取出当前 requirement_docs，
        把新文档追加到列表末尾（同 id 去重），再整体 PUT 回去。

        安全约束：如果读取工单详情失败（网络异常/权限不足/工单不存在），
        绝不拿空列表去 PUT 覆盖——直接抛错，由上层 catch 后提示用户
        「文档已创建但自动关联失败，请手动关联」，避免误删已有文档。
        """
        import httpx
        import os

        backend_url = (os.getenv("BACKEND_URL") or "http://127.0.0.1:8000").rstrip("/")
        headers = dict(self._topo._headers)

        async with httpx.AsyncClient(timeout=10.0) as client:
            # ① 读取工单当前的 requirement_docs 列表
            detail_resp = await client.get(
                f"{backend_url}/api/tasks/{self._task_id}", headers=headers
            )
            if detail_resp.status_code != 200:
                # 读取失败：抛错，绝不拿空列表覆盖
                raise RuntimeError(
                    f"读取工单详情失败 (HTTP {detail_resp.status_code})，"
                    f"为保护已有需求文档关联，已取消自动关联。"
                    f"文档已创建：{doc.get('title')}，请手动在工单详情页关联。"
                )

            data = detail_resp.json()
            detail = data.get("data") or data
            meta = (detail.get("metadata_info") or {}) if isinstance(detail, dict) else {}
            existing = meta.get("requirement_docs") or []
            if not isinstance(existing, list):
                existing = []

            # 同 id 去重后追加新文档到列表末尾
            current_docs = [
                d for d in existing
                if isinstance(d, dict) and d.get("id") != doc.get("id")
            ]
            merged_docs = [*current_docs, doc]

            # ② 整体 PUT 完整列表
            url = f"{backend_url}/api/tasks/{self._task_id}/requirement-doc"
            put_resp = await client.put(url, json={"requirement_docs": merged_docs}, headers=headers)
            if put_resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"关联回工单失败 (HTTP {put_resp.status_code})，"
                    f"文档已创建：{doc.get('title')}，请手动在工单详情页关联。"
                )

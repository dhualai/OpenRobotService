"""智库（doc-service）HTTP 客户端

所有调用都**透传当前用户的摇人吧 JWT** 作为 Bearer token ——
doc-service 的 `current_principal` 会先经 `ors_auth.principal_from_ors`
校验该 JWT（账号统一由摇人吧登录态提供），无需单独维护 Agent token。

智库地址取自环境变量 KB_PORTAL_URL（与前端 VITE_KB_PORTAL_URL 同源），
缺省回退生产地址 https://usp.ep-zl.com。
"""
from __future__ import annotations

import os
import re
from typing import Any, Optional

import httpx

# doc-service 的需求文档 id 为 doc-service 内部生成的不透明字符串（如 nanoid/uuid 风格），
# 不允许包含路径分隔符、查询串、片段等特殊字符，避免用户/LLM 可控输入被拼进 URL 后
# 出现路径遍历（../）或访问内部其他接口（/api/v1/products/usp/requirements/<doc_id>）。
_DOC_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

# 与前端 KB_PORTAL_URL 同源：staging=/t/app/kb/、production=/p/app/kb/，
# 但那是前端路由前缀；后端直连 doc-service 的 API 基地址取这里的独立配置。
def _topo_base_url() -> str:
    """智库 doc-service 的 API 基地址（含部署前缀，不含末尾斜杠）。

    必须通过环境变量 TOPO_API_BASE_URL 配置，不再硬编码生产地址。
    未配置时直接抛错，避免测试/开发环境误写生产数据。

    测试环境部署在 /t 前缀下：doc-service 真实 API 为 https://host/t/api/v1/...，
    故 TOPO_API_BASE_URL 应配置为「含部署前缀的根」，例如：
        测试：https://usp.ep-zl.com/t
        生产：https://usp.ep-zl.com/p   （或 https://usp.ep-zl.com 直连）
    本函数统一去掉末尾斜杠，再在 _post/_get 内拼接 /api/v1{path}。
    """
    url = os.getenv("TOPO_API_BASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            "环境变量 TOPO_API_BASE_URL 未配置。请设置为智库 doc-service 的 API 基地址"
            "（含部署前缀，如测试 https://usp.ep-zl.com/t、生产 https://usp.ep-zl.com/p），"
            "避免测试环境误写生产数据。"
        )
    return url.rstrip("/")


class TopoDocClient:
    """智库 doc-service 只读/写入客户端。

    每个请求透传一次用户 Bearer token，不做缓存 —— 权限以实时登录态为准。
    """

    def __init__(self, user_bearer: str, timeout: float = 20.0):
        # user_bearer 形如 "Bearer xxx" 或裸 token
        token = user_bearer.strip()
        if token and not token.lower().startswith("bearer "):
            token = f"Bearer {token}"
        self._headers = {"Authorization": token} if token else {}
        self._timeout = timeout
        self._base = _topo_base_url()

    @staticmethod
    def _validate_doc_id(doc_id: str) -> str:
        """对拼入 URL 路径的 doc_id 做强白名单校验。

        doc-service 生成的文档 id 仅含字母数字、点、下划线、连字符；
        拒绝包含 / ? # 空格 ../ 等可能操纵路径或注入查询串的字符，
        从根源消除 SSRF / 路径遍历面。
        """
        doc_id = str(doc_id or "").strip()
        if not _DOC_ID_RE.match(doc_id):
            raise ValueError(
                f"非法的需求文档 id：{doc_id!r}。仅允许字母数字、点、下划线、连字符（≤128 字符）。"
            )
        return doc_id

    @staticmethod
    def _validate_product(product: str) -> str:
        """对拼入 URL 路径的 product 做强白名单校验。

        与 doc_id 同一规则：仅允许字母数字、点、下划线、连字符，避免路径操纵。
        当前实际仅使用 "usp"，但保持防御性校验以备后续扩展其他产品线。
        """
        product = str(product or "").strip()
        if not _DOC_ID_RE.match(product):
            raise ValueError(
                f"非法的产品线标识：{product!r}。仅允许字母数字、点、下划线、连字符（≤128 字符）。"
            )
        return product

    async def _post(self, path: str, json: dict[str, Any]) -> dict[str, Any]:
        url = f"{self._base}/api/v1{path}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(url, json=json, headers=self._headers)
            resp.raise_for_status()
            return resp.json()

    async def _get(self, path: str) -> dict[str, Any]:
        url = f"{self._base}/api/v1{path}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(url, headers=self._headers)
            resp.raise_for_status()
            return resp.json()

    # ── 业务端点 ──────────────────────────────────────────────

    async def create_requirement(
        self, product: str, title: str, markdown: str
    ) -> dict[str, Any]:
        """创建需求文档，返回 doc-service 的创建结果（含 id / url）。

        对应 POST /products/{product}/requirements，body={title, markdown}。
        """
        product = self._validate_product(product)
        out = await self._post(f"/products/{product}/requirements", {
            "title": title,
            "markdown": markdown,
        })
        # 归一化返回：doc-service 返回结构 {id, title, ...}，url 按前端智库详情页规则拼。
        # TOPO_API_BASE_URL 本身已含部署前缀 + /app/kb（如 https://usp.ep-zl.com/t/app/kb），
        # 详情页地址 = {base}/{product}/requirements/{id}，禁止再追加 /app/kb 段（否则出现 /app/kb/app/kb/...）。
        req_id = str(out.get("id") or "")
        url = f"{self._base}/{product}/requirements/{req_id}" if req_id else ""
        return {
            "id": req_id,
            "title": out.get("title") or title,
            "url": url,
            "raw": out,
        }

    async def get_requirement(self, doc_id: str) -> dict[str, Any]:
        """读取单个需求文档最新版（含 markdown 正文）。

        对应 GET /products/{product}/requirements/{doc_id}。
        归一化为 {id, title, markdown, url}，供前端右屏展示与 Agent update 前取「上一版」。
        """
        doc_id = self._validate_doc_id(doc_id)
        out = await self._get(f"/products/usp/requirements/{doc_id}")
        req_id = str(out.get("id") or doc_id)
        product = "usp"
        # 与 create_requirement 同一规则：base 已含 /app/kb，禁止重复追加
        url = f"{self._base}/{product}/requirements/{req_id}"
        return {
            "id": req_id,
            "title": out.get("title") or "",
            "markdown": out.get("markdown") or "",
            "url": url,
            "raw": out,
        }

    async def update_requirement(self, doc_id: str, markdown: str) -> dict[str, Any]:
        """更新需求文档正文（PATCH）。

        对应 PATCH /products/usp/requirements/{doc_id}，body={"markdown": markdown}。
        返回归一化对象，与 create_requirement 返回结构对齐，便于前端刷新右屏。
        """
        doc_id = self._validate_doc_id(doc_id)
        url = f"{self._base}/api/v1/products/usp/requirements/{doc_id}"
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.patch(url, json={"markdown": markdown}, headers=self._headers)
            resp.raise_for_status()
            out = resp.json()
        req_id = str(out.get("id") or doc_id)
        # base 已含 /app/kb，禁止重复追加（否则出现 /app/kb/app/kb/...）
        kb_url = f"{self._base}/usp/requirements/{req_id}"
        return {
            "id": req_id,
            "title": out.get("title") or "",
            "markdown": out.get("markdown") or markdown,
            "url": kb_url,
            "raw": out,
        }

    async def list_requirements(self, product: str) -> list[dict[str, Any]]:
        """列出智库需求文档（用于去重/回填）。"""
        product = self._validate_product(product)
        out = await self._get(f"/products/{product}/requirements")
        items = out if isinstance(out, list) else out.get("items", [])
        return [
            {
                "id": str(it.get("id") or ""),
                "title": it.get("title") or "",
                "url": f"{self._base}/{product}/requirements/{it.get('id')}",
            }
            for it in items
            if it.get("id")
        ]

"""AiKnowledgeBasePlatform —— 智库 Agent 平台

职责：在工单详情页「关联需求文档」场景下，通过对话帮用户在智库（doc-service）
创建新的需求文档，并自动关联回当前工单。

核心链路：
  1. 前端跳转到独立 AI 聊天页，携带 task_id 上下文
  2. 用户描述需求要点 → Agent 整理成 {title, markdown}
  3. Agent 透传用户登录态（摇人吧 JWT）作为 Bearer，调 doc-service
     POST /api/v1/products/usp/requirements 创建需求文档
  4. 创建成功后自动回调后端 PUT /tasks/{id}/requirement-doc，
     把新文档追加进当前工单的 requirement_docs 列表（自动关联）
"""

"""令牌契约（Pydantic）。原 `app/modules/aas/schemas/token.py`，迁入底座（MIGRATION.md 阶段 1）。"""
from typing import Optional
from pydantic import BaseModel

class TokenBase(BaseModel):
    token_type: str = "bearer"

class TokenCreate(TokenBase):
    access_token: str
    expires_in: Optional[int] = None

class Token(TokenCreate):
    refresh_token: Optional[str] = None
    # 2026-12-15 新增：返回系统主账号 username（users.username）
    #   —— 登录时前端可能用 USP 外部账号登录（external_credentials.usp.username），
    #      但后续所有鉴权、权限、工单匹配都按 users.username（系统主账号）来；
    #      前端拿到这个字段后，用它初始化 store.username，避免存错账号。
    username: Optional[str] = None

class TokenData(BaseModel):
    username: Optional[str] = None

class RefreshToken(BaseModel):
    refresh_token: str

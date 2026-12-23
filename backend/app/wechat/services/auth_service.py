import logging
from datetime import timedelta
from typing import Dict, Optional
import json

from app.wechat.utils.crypto import generate_wechat_username, generate_wechat_user_password
from app.core.security import (
    create_access_token,
    create_refresh_token,
    get_password_hash,
    verify_password,
)
from app.services.user_service import user_service
from app.core.database import db_manager
from app.core.config import settings
from app.services.hmac_utils import chinese_to_pinyin, generate_password
from app.services.identity_service import IdentityService, build_upr_id

logger = logging.getLogger(__name__)

# 老密码派生策略（openid[:32]）的哨兵常量，用于迁移时检测历史用户
_LEGACY_PASSWORD_PREFIX = "__legacy_openid_prefix__"


def _is_legacy_password(openid: str, password_hash: str) -> bool:
    """检测 DB 中该用户的密码 hash 是否来自老的 openid[:32] 派生策略。"""
    if not password_hash:
        return False
    legacy_plain = openid[:32]
    return verify_password(legacy_plain, password_hash)


class AuthService:

    def __init__(self):
        pass

    def _ensure_wechat_user(self, openid: str) -> bool:
        """确保 openid 对应的 wechat_xxx 用户存在，且密码已升级为随机。

        - 不存在 → 创建 + 随机密码
        - 存在且密码是老派生值 → 升级为随机密码
        - 存在且密码已是随机值 → 不动

        返回 True 表示用户已可用（不管是新建还是升级）。
        """
        username = generate_wechat_username(openid)
        user = db_manager.get_user(username)

        if user is None:
            return self.register_wechat_user(openid)

        # 老密码检测 + 自动升级
        if _is_legacy_password(openid, user.get("password_hash", "")):
            logger.info(f"[wechat_auth] 检测到老密码派生策略，自动升级用户: {username}")
            new_hashed = get_password_hash(generate_wechat_user_password(openid))
            user_detail = user_service.get_user_detail(username)
            if user_detail:
                ok = db_manager.update_user(user_detail["id"], password_hash=new_hashed, status="active")
                if ok:
                    logger.info(f"[wechat_auth] ✅ 老密码升级完成: {username}")
                else:
                    logger.warning(f"[wechat_auth] 老密码升级失败（update_user 返回 False）: {username}")
            else:
                logger.warning(f"[wechat_auth] 老密码升级被跳过：get_user_detail 失败: {username}")

        # 兜底：确保 status 是 active（历史脏数据可能是 inactive）
        if user.get("status") != "active":
            user_detail = user_service.get_user_detail(username)
            if user_detail:
                db_manager.update_user(user_detail["id"], status="active")

        return True

    def _resolve_username_for_openid(self, openid: str) -> str:
        """公众号 openid → 平台账号 username。

        微信公众号身份原本以 openid 为键（username=wechat_<openid[:10]>）；
        ORS-1521 扫码登录引入 unionid 统一账号（可由网站应用先建号 wxqr_*），
        公众号侧首次回调/消息会回写 external_credentials.wechat.gzh_openid，
        之后同一 openid 的消息/权限解析都路由到该统一账号，避免重复建号。
        """
        mapped = IdentityService.get_user_by_wechat_gzh_openid(openid)
        if mapped and mapped.get("username"):
            if mapped.get("status") != "active":
                user_detail = user_service.get_user_detail(mapped["username"])
                if user_detail:
                    db_manager.update_user(user_detail["id"], status="active")
            return mapped["username"]
        if not self._ensure_wechat_user(openid):
            return ""
        return generate_wechat_username(openid)

    def get_token_for_username(self, username: str) -> Optional[tuple]:
        """为指定平台账号签发微信通道 JWT（扫码统一账号/公众号账号共用）。"""
        try:
            access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
            access_token = create_access_token(
                data={"sub": username, "type": "wechat"},
                expires_delta=access_token_expires,
            )
            refresh_token = create_refresh_token(data={"sub": username, "type": "wechat"})
            return access_token, refresh_token
        except Exception as e:
            logger.error(f"[wechat_auth] 签发用户token失败: username={username!r} err={e}", exc_info=True)
            return None

    def get_wechat_user_token(self, openid: str) -> Optional[tuple]:
        """为可信来源的 openid 直接签发 JWT。

        安全边界：openid 在此只来自两条可信入口：
        1. 微信 OAuth 回调（code → 微信 API → openid）
        2. 微信消息/事件回调（from_username 由微信网关 POST，签名已验证）
        不再走账密 verify 链路——那样做既冗余（openid 已可信）又危险
        （老密码 = openid[:32] 等于公开凭据）。

        返回 (access_token, refresh_token)；失败返回 None。
        """
        try:
            username = self._resolve_username_for_openid(openid)
            if not username:
                logger.error(f"[wechat_auth] 用户就绪失败，无法签发 token: openid={openid}")
                return None
            return self.get_token_for_username(username)
        except Exception as e:
            logger.error(f"获取微信用户token失败: {e}", exc_info=True)

        return None

    def register_wechat_user(self, openid: str) -> bool:
        """首次为 openid 创建 wechat_xxx 用户。密码使用随机派生（不再是 openid[:32]）。"""
        try:
            username = generate_wechat_username(openid)
            password = generate_wechat_user_password(openid)
            hashed_password = get_password_hash(password)

            default_role_id = "user"

            existing_user = db_manager.get_user(username)
            if existing_user:
                # 用户已存在（老密码升级走 _ensure_wechat_user 路径），此处直接放行
                logger.info(f"[wechat_auth] 用户已存在，跳过注册: {username}")
                return True

            success = db_manager.add_user(
                user_id=openid,
                username=username,
                hashed_password=hashed_password,
                permissions=["user"],
                status="active",
            )

            if success:
                logger.info(f"[wechat_auth] 成功注册微信用户: {username}, openid: {openid}")
                user_project_role_id = build_upr_id(openid, None, default_role_id)
                try:
                    db_manager.add_user_project_role(
                        user_project_role_id,
                        openid,
                        None,
                        default_role_id,
                    )
                except Exception as role_err:
                    logger.error(
                        f"[wechat_auth] ⚠️ 新用户默认角色分配失败（不阻塞注册）: openid={openid!r} err={role_err}"
                    )
                return True
            else:
                logger.error(f"[wechat_auth] 注册用户失败: {username}")
        except Exception as e:
            logger.error(f"注册用户时发生异常: {e}", exc_info=True)

        return False

    def get_user_permissions(self, openid: str, username: Optional[str] = None) -> Optional[Dict]:
        if username:
            token_result = self.get_token_for_username(username)
        else:
            token_result = self.get_wechat_user_token(openid)
        if token_result is None:
            return None

        token, _ = token_result
        try:
            from app.core.auth_service import AuthService as CoreAuthService, AuthServiceError
            return CoreAuthService.get_user_info(token)
        except AuthServiceError as e:
            logger.error(f"获取权限失败: {e.detail}")
        except Exception as e:
            logger.error(f"获取用户权限时发生异常: {e}", exc_info=True)

        return None

    def save_user_name(self, openid: str, name: str, usp_pwd: dict = None) -> Optional[Dict]:
        """保存用户姓名并生成 USP 凭证。

        安全设计（参考 tmp_aas）：DB 中 external_credentials.usp.password 存哈希值，
        明文密码仅通过返回值一次性回显给调用方，用于即时告知用户初始密码。
        失败返回 None。
        """
        try:
            username = generate_wechat_username(openid)
            user_detail = user_service.get_user_detail(username)

            if not user_detail:
                logger.error(f"用户不存在: {username}")
                return None

            usp_username = chinese_to_pinyin(name)

            all_users = user_service.get_user_list()
            existing_usernames = set()
            for user in all_users:
                credentials = user.get("external_credentials", {})
                if credentials.get("usp"):
                    existing_usernames.add(credentials["usp"].get("username", ""))

            if usp_username in existing_usernames:
                suffix = 2
                while f"{usp_username}{suffix}" in existing_usernames:
                    suffix += 1
                usp_username = f"{usp_username}{suffix}"

            usp_password = generate_password(usp_username)
            usp_password_hash = get_password_hash(usp_password)

            external_credentials = user_detail.get("external_credentials", {})
            external_credentials["usp"] = {
                "username": usp_username,
                "password": usp_password_hash
            }

            update_data = {
                "name": name,
                "external_credentials": external_credentials
            }

            success = db_manager.update_user(user_detail["id"], **update_data)

            if success:
                logger.info(f"成功更新用户 {username} 的名字为: {name}")
                # 仅通过返回值一次性返回明文凭证，DB 中存的是哈希
                return {"username": usp_username, "password": usp_password}
            else:
                logger.error(f"更新用户名字失败")
        except Exception as e:
            logger.error(f"保存用户名字时发生异常: {e}")

        return None

    def handle_user_unsubscribe(self, openid: str) -> bool:
        try:
            username = generate_wechat_username(openid)

            logger.info(f"处理用户 {username} 取消关注事件")

            return True
        except Exception as e:
            logger.error(f"处理用户取消关注事件时发生异常: {e}")

        return False

    def change_password(self, username: str, token: str, new_password: str) -> tuple:
        try:
            user_info = user_service.get_user_detail(username)
            if not user_info:
                logger.error(f"获取用户信息失败")
                return (False, "获取用户信息失败")

            external_credentials = user_info.get("external_credentials", {})

            if "usp" not in external_credentials:
                external_credentials["usp"] = {}
            external_credentials["usp"]["password"] = get_password_hash(new_password)

            update_data = {
                "external_credentials": external_credentials
            }

            success = db_manager.update_user(user_info["id"], **update_data)

            if success:
                logger.info(f"成功修改用户 {username} 的 USP 密码")
                return (True, "USP 密码修改成功")
            else:
                logger.error(f"修改用户 USP 密码失败")
                return (False, "修改失败")
        except Exception as e:
            logger.error(f"修改用户 USP 密码时发生异常: {e}")
            return (False, str(e))


auth_service = AuthService()

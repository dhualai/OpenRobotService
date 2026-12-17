import hashlib
import logging
import os
import base64

logger = logging.getLogger(__name__)


def verify_wechat_signature(signature: str, timestamp: str, nonce: str, token: str) -> bool:
    try:
        items = [token, timestamp, nonce]
        items.sort()
        
        temp = ''.join(items)
        hashcode = hashlib.sha1(temp.encode('utf-8')).hexdigest()
        
        logger.debug(f"签名验证参数: token={token}, timestamp={timestamp}, nonce={nonce}")
        logger.debug(f"排序后的字符串: {temp}")
        logger.debug(f"计算出的hash: {hashcode}")
        logger.debug(f"微信发送的signature: {signature}")
        
        result = hashcode == signature
        logger.info(f"签名验证结果: {'成功' if result else '失败'}")
        
        return result
    except Exception as e:
        logger.error(f"验证微信签名时发生异常: {e}", exc_info=True)
        return False


# 密码派生策略变更说明：
# 原实现 return openid[:32] —— 密码为 openid 的确定性截断，等于把登录凭据公开给任何知道 openid 的人。
# 现在改为每次调用都返回 32 字节随机值（base64url 编码，43 字符），存库即 hash。
# 由于 get_wechat_user_token 内部已不再走账密 verify 链路（openid 来自可信入口：
# 微信 OAuth code 兑换 / 微信网关消息回调），此密码仅作为 DB 中记录完整性的兜底存在，
# 不会影响正常登录流程。

def generate_wechat_user_password(openid: str) -> str:
    """为微信用户生成随机密码，不再从 openid 确定性派生。"""
    return base64.urlsafe_b64encode(os.urandom(32)).decode('ascii').rstrip('=')


def generate_wechat_username(openid: str) -> str:
    return f"wechat_{openid[:10]}"
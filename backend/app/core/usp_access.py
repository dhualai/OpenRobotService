from typing import Any


def has_usp_product_access(user: Any) -> bool:
    # 已关闭 USP 调度产品的部门/字段权限限制，所有登录活跃用户均可访问
    return True

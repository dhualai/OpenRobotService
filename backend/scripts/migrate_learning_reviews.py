import argparse
import asyncio
import json
import sys
from pathlib import Path


def install_safety_guards(engines, apply=False):
    from sqlalchemy import event

    def guard(connection, cursor, statement, parameters, context, executemany):
        command = statement.lstrip().split(None, 1)[0].upper()
        if command in {"CREATE", "ALTER", "DROP", "TRUNCATE", "RENAME", "GRANT", "REVOKE"}:
            raise RuntimeError("审核迁移禁止执行DDL，请先独立完成数据库结构部署")
        if not apply and command not in {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN", "SET"}:
            raise RuntimeError("预演禁止写入数据库，请核对报告后显式指定 --apply")

    for engine in engines:
        event.listen(engine, "before_cursor_execute", guard)


async def run(operator, apply):
    from sqlalchemy.engine import Engine

    install_safety_guards([Engine], apply=apply)
    from app.core.db import AsyncSessionLocal, async_engine, engine
    try:
        from app.services.learning_review_migration import migrate_reviews
        from app.services.permission_service import permission_service

        actor = permission_service.get_user_with_roles(operator)
        if not actor or actor.get("status") != "active":
            raise ValueError("操作人不存在或已停用，请指定有题目维护权限的有效账号")
        async with AsyncSessionLocal() as session:
            report = await migrate_reviews(session, actor, apply=apply)
            print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        await async_engine.dispose()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="统一驳回旧版待处理审核工单，修改后按文章重新提交；默认仅预演，不写入数据。")
    parser.add_argument("--operator", required=True, help="真实操作人用户名或用户ID，需在职且有题目维护权限")
    parser.add_argument("--apply", action="store_true", help="实际驳回全部旧版待处理审核工单及待审题目，不合并或复用旧工单")
    arguments = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    asyncio.run(run(arguments.operator, arguments.apply))


if __name__ == "__main__":
    main()

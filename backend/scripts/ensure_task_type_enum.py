"""给 tasks.task_type 枚举追加 FIX / REQUIREMENT / RELEASE——幂等，可重复执行。

背景：三种新工单类型（基线缺陷/需求单/版本单）已在 backend TaskType 枚举和
测试库落地，但生产 helpdesk_724 的 tasks.task_type 仍是
enum('PROBLEM','FEATURE','BUG','SUPPORT','OTHER')。schema_sync.py 不改列类型，
部署不会自动迁移；未执行本脚本前，AI/前端创建这三类工单会 1054/校验失败。

脚本读取现有 ENUM 全量值（各环境可能不同），追加缺失值后 ALTER，保留原有
顺序/默认值/注释。

用法（backend/ 目录，部署前执行）：
    DATABASE_URL='mysql+pymysql://user:pass@127.0.0.1:3306/helpdesk' \
        .venv/bin/python scripts/ensure_task_type_enum.py
"""
import os
import re
import sys

import pymysql

NEW_TYPES = ("FIX", "REQUIREMENT", "RELEASE")


def _db_config() -> dict:
    url = os.environ.get("DATABASE_URL")
    if url:
        m = re.match(r"mysql\+pymysql://([^:]+):([^@]+)@([^:]+):(\d+)/([^?]+)", url)
        if m:
            return {"user": m.group(1), "password": m.group(2), "host": m.group(3),
                    "port": int(m.group(4)), "database": m.group(5), "charset": "utf8mb4"}
    return {"user": "root", "password": "123456", "host": "127.0.0.1",
            "port": 3306, "database": "helpdesk", "charset": "utf8mb4"}


def main() -> int:
    conn = pymysql.connect(**_db_config())
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW FULL COLUMNS FROM tasks LIKE 'task_type'")
            row = cur.fetchone()
            if not row:
                print("ERROR: tasks.task_type 不存在", file=sys.stderr)
                return 1
            # SHOW FULL COLUMNS: Field, Type, Collation, Null, Key, Default, Extra, Privileges, Comment
            col_type, nullable, default, comment = row[1], row[3], row[5], row[8]
            m = re.match(r"enum\((.*)\)$", col_type, re.I | re.S)
            if not m:
                print(f"ERROR: tasks.task_type 不是 ENUM：{col_type}", file=sys.stderr)
                return 1
            values = re.findall(r"'([^']*)'", m.group(1))
            missing = [v for v in NEW_TYPES if v not in values]
            if not missing:
                print("OK: tasks.task_type 已包含 FIX/REQUIREMENT/RELEASE，无需修改")
                return 0
            values.extend(missing)
            enum_sql = "ENUM(" + ", ".join("'%s'" % v.replace("'", "''") for v in values) + ")"
            ddl = f"ALTER TABLE tasks MODIFY COLUMN task_type {enum_sql}"
            ddl += " NULL" if nullable == "YES" else " NOT NULL"
            if default is not None:
                ddl += " DEFAULT '%s'" % str(default).replace("'", "''")
            if comment:
                ddl += " COMMENT '%s'" % str(comment).replace("'", "''")
            print("执行:", ddl)
            cur.execute(ddl)
            conn.commit()
            print(f"OK: tasks.task_type 已追加 {', '.join(missing)}")
            return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

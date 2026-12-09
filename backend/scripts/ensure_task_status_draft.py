"""给 tasks.status 枚举追加 DRAFT（草稿）——幂等，可重复执行。

背景：快速提单「保存草稿」需要一个任务状态。tasks.status 是 MySQL ENUM，
SQLAlchemy 只按成员名读写，不会自动改列；schema_sync.py 也明确不改列类型。
本脚本读取现有 ENUM 全量值（测试库比生产多 PLANNING/TESTING/PUBLISHING/PUBLISHED，
不能写死一份值），再追加 'DRAFT' 后 ALTER，保留原有顺序/默认值/注释。

用法（backend/ 目录，部署前执行）：
    DATABASE_URL='mysql+pymysql://user:pass@127.0.0.1:3306/helpdesk' \
        .venv/bin/python scripts/ensure_task_status_draft.py

不传 DATABASE_URL 时沿用本机开发默认 root/123456@127.0.0.1/helpdesk。
"""
import os
import re
import sys

import pymysql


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
            cur.execute("SHOW FULL COLUMNS FROM tasks LIKE 'status'")
            row = cur.fetchone()
            if not row:
                print("ERROR: tasks.status 不存在", file=sys.stderr)
                return 1
            # SHOW FULL COLUMNS: Field, Type, Collation, Null, Key, Default, Extra, Privileges, Comment
            col_type, nullable, default, comment = row[1], row[3], row[5], row[8]
            m = re.match(r"enum\((.*)\)$", col_type, re.I | re.S)
            if not m:
                print(f"ERROR: tasks.status 不是 ENUM：{col_type}", file=sys.stderr)
                return 1
            values = re.findall(r"'([^']*)'", m.group(1))
            if "DRAFT" in values:
                print("OK: tasks.status 已包含 DRAFT，无需修改")
                return 0
            values.append("DRAFT")
            enum_sql = "ENUM(" + ", ".join("'%s'" % v.replace("'", "''") for v in values) + ")"
            ddl = f"ALTER TABLE tasks MODIFY COLUMN status {enum_sql}"
            ddl += " NULL" if nullable == "YES" else " NOT NULL"
            if default is not None:
                ddl += " DEFAULT '%s'" % str(default).replace("'", "''")
            if comment:
                ddl += " COMMENT '%s'" % str(comment).replace("'", "''")
            print("执行:", ddl)
            cur.execute(ddl)
            conn.commit()
            print("OK: tasks.status 已追加 DRAFT")
            return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

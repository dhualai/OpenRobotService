"""「与我相关」已读/移除表 task_related_dismissals 建表命令（幂等，可重复运行）。

结构与 `backend/app/models/task.py::TaskRelatedDismissal` 的 ORM 定义保持一致。
用法（backend 目录，项目 venv）：
    DATABASE_URL=mysql+pymysql://user:pass@host:port/db .venv/bin/python scripts/create_task_related_dismissals.py
"""
import os
import re
import sys

import pymysql

TABLE = "task_related_dismissals"

DDL = f"""
CREATE TABLE IF NOT EXISTS `{TABLE}` (
  `id` BIGINT NOT NULL AUTO_INCREMENT COMMENT '自增ID',
  `task_id` BIGINT NOT NULL COMMENT '工单ID（tasks.id）',
  `username` VARCHAR(100) NOT NULL COMMENT '用户 username',
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '标记已读时间',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_task_related_dismissals` (`task_id`, `username`),
  KEY `ix_task_related_dismissals_id` (`id`),
  KEY `ix_task_related_dismissals_task_id` (`task_id`),
  KEY `ix_task_related_dismissals_username` (`username`),
  CONSTRAINT `fk_task_related_dismissals_task` FOREIGN KEY (`task_id`)
    REFERENCES `tasks` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='「与我相关」已读/移除记录'
"""

REQUIRED_COLUMNS = {"id", "task_id", "username", "created_at"}


def _db_config() -> dict:
    url = os.environ.get("DATABASE_URL")
    if url:
        m = re.match(r"mysql\+pymysql://([^:]+):([^@]+)@([^:]+):(\d+)/([^?]+)", url)
        if m:
            return {
                "user": m.group(1), "password": m.group(2),
                "host": m.group(3), "port": int(m.group(4)), "database": m.group(5),
            }
    return {"user": "root", "password": "123456", "host": "127.0.0.1",
            "port": 3306, "database": "helpdesk"}


def main() -> int:
    cfg = _db_config()
    conn = pymysql.connect(charset="utf8mb4", autocommit=True, **cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(DDL)
            cur.execute(f"SHOW COLUMNS FROM `{TABLE}`")
            cols = {row[0] for row in cur.fetchall()}
            missing = REQUIRED_COLUMNS - cols
            if missing:
                print(f"[FAIL] {TABLE} 缺列: {sorted(missing)}")
                return 1
            print(f"[OK] {TABLE} 已就绪（columns={sorted(cols)}）")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

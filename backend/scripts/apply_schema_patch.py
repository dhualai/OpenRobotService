"""数据库结构补丁命令 —— 直接对库执行迁移（幂等，可重复运行）。

背景：本项目的 alembic 迁移链与存量库状态不一致（部分列由 create_all/手工
补上、链上仍记录为未应用），`alembic upgrade head` 会因 Duplicate column 报错
中断（如 users.company_id）。本命令绕过 alembic，按代码模型定义直接补齐缺失的
列/索引（PATCHES），并删除模型已移除的废弃列（DROPS，删前做必要的数据收尾），
效果等同对应的迁移脚本，适用于本机与部署服务器。

用法（在 backend/ 目录下，用项目 venv）：
    .venv/Scripts/python.exe scripts/apply_schema_patch.py

连接参数默认同 app/core/config.py 的 DB_CONFIG（root/123456@127.0.0.1:3306/helpdesk），
可用 DATABASE_URL 环境变量覆盖：mysql+pymysql://user:pass@host:port/db
"""
import os
import re
import sys

import pymysql

# 与 app/core/config.py DB_CONFIG 保持一致；DATABASE_URL 可覆盖
def _db_config() -> dict:
    url = os.environ.get("DATABASE_URL")
    if url:
        m = re.match(r"mysql\+pymysql://([^:]+):([^@]+)@([^:]+):(\d+)/([^?]+)", url)
        if m:
            return {
                "user": m.group(1), "password": m.group(2),
                "host": m.group(3), "port": int(m.group(4)),
                "database": m.group(5),
            }
    return {"user": "root", "password": "123456", "host": "127.0.0.1",
            "port": 3306, "database": "helpdesk"}

# 待补齐的列（与模型定义一致）：{表: [(列名, DDL 片段, 索引名或 None)]}
PATCHES = {
    "users": [
        ("phone", "VARCHAR(20) NULL COMMENT '用户手机号（企业微信通知 @ 人用）'", "ix_users_phone"),
    ],
    "departments": [
        ("profile_text", "TEXT NULL COMMENT '部门职责描述（AI 派单部门分类用）'", None),
        ("examples", "JSON NULL COMMENT '典型工单示例（[{title, dept}]）'", None),
    ],
    "tasks": [
        # 步骤协商（step negotiation）相关列：模型见 app/models/task.py，无对应 alembic 迁移，
        # 存量库缺列时会让项目列表/任务指标查询报 1054 Unknown column
        ("step_last_updated_by", "VARCHAR(100) NULL COMMENT '最近一次改step的操作人：assigned/creator侧标识，用于判定待处理回合'", None),
        ("step_last_updated_at", "DATETIME NULL COMMENT '最近一次step更新时间'", None),
        ("step_negotiation_round", "INT NOT NULL DEFAULT 0 COMMENT '协商回合数：初始0，对手回应一次+1'", None),
        ("step_phase_round", "INT NOT NULL DEFAULT 0 COMMENT '阶段回合数：complete-step 推进+1，初始0=第一轮；0时协商节点不受sequence下限限制'", None),
        ("curr_step_agreed", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '当前协商节点是否已协商一致：respond 置 True；negotiate-step/complete-step 重置为 False'", None),
        ("escalate_count", "INT NOT NULL DEFAULT 0 COMMENT '升级上报次数：>0 表示已升级，协商回合重置为1且不再受限'", None),
        # 归档工作流（9726d417）：更完整补齐请跑 scripts/ensure_archive_schema.py
        ("archived_by", "VARCHAR(50) NULL COMMENT '归档审核人ID（users.id）'", "ix_tasks_archived_by"),
        ("archived_at", "DATETIME NULL COMMENT '归档完成时间'", None),
    ],
    "conversations": [
        ("is_deleted", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '逻辑删除：1=用户已删除（列表隐藏，数据保留供 AI 统计）'", "ix_conversations_is_deleted"),
        ("deleted_at", "DATETIME NULL COMMENT '逻辑删除时间（UTC）'", None),
    ],
    "dataqa_conversations": [
        ("is_deleted", "TINYINT(1) NOT NULL DEFAULT 0 COMMENT '逻辑删除：1=用户已删除（列表隐藏，数据保留供 AI 统计）'", "ix_dataqa_conversations_is_deleted"),
        ("deleted_at", "DATETIME NULL COMMENT '逻辑删除时间（UTC）'", None),
    ],
    # 项目列表 GET /api/admin/projects/ 500 的根因列：模型有、存量库无，
    # 缺列时 select 报 1054 Unknown column 'project.project_manager_id'
    "project": [
        ("project_manager_id", "VARCHAR(64) NULL COMMENT '项目经理ID（与 users.id 同长度，用于关联角色）'", None),
        # 2026-09-14 项目信息改造（alembic a7b8c9d0e1f2）：缺列时项目查询/update 全部 1054
        ("ext_info", "JSON NULL COMMENT '项目扩展信息(递归嵌套 JSON)'", None),
        ("version", "INT NOT NULL DEFAULT 1 COMMENT '乐观锁版本号'", None),
    ],
    "task_operation_logs": [
        ("ended_at", "DATETIME NULL COMMENT '查看结束时间（仅 VIEW 有值）'", None),
        ("duration_seconds", "INT NULL COMMENT '查看时长（秒，仅 VIEW 有值）'", None),
    ],
    # 二维码管理：录入信息相关列（2026-09-29）。
    # 表整体由启动 create_all 负责（模型已带这些列）；只有「先跑过旧代码、
    # wechat_qrcodes 表已建出来」的库才需要这里补列。
    # 注：project_id 与 scene_str 两列均已废弃（2026-09-30 口径：项目id 就是行 id
    # str(id)，scene 由 str(id) 自动生成、不再落列），不在这里补，
    # 存量库由下方 DROPS 负责删除（删前有 WARN 统计）。
    "wechat_qrcodes": [
        # 录入信息（其他项目登记）：一条信息一行，六个字段和行 id 同行存
        ("project_code", "VARCHAR(64) NULL COMMENT '项目编号（录入信息行；唯一由接口层查重）'", "ix_wechat_qrcodes_project_code"),
        ("project_name", "VARCHAR(128) NULL COMMENT '项目名（录入信息行自带）'", None),
        ("project_location", "VARCHAR(128) NULL COMMENT '项目地点（录入信息行）'", None),
        ("customer_name", "VARCHAR(128) NULL COMMENT '客户名（录入信息行）'", None),
        ("vehicle_model", "VARCHAR(128) NULL COMMENT '车型（录入信息行）'", None),
    ],
    # 知识补充改提单制（2026-11-30，接 #531 共创下线）：知识点 ↔ 补充工单
    "kb_supplement_questions": [
        ("ticket_id", "BIGINT NULL COMMENT '关联补充工单 tasks.id'", "ix_kb_supplement_questions_ticket_id"),
        ("ticket_no", "INT NULL COMMENT '补充工单专属号（界面显示「知识补充 #n」）'", None),
        ("assignee_id", "VARCHAR(64) NULL COMMENT '接单人 users.id（快照）'", None),
        ("assignee_name", "VARCHAR(128) NULL COMMENT '接单人显示名（快照）'", None),
        ("review_comment", "VARCHAR(512) NULL COMMENT '最近一次审核意见（驳回原因）'", None),
        ("reward_cents", "INT NOT NULL DEFAULT 0 COMMENT '补充奖励（分），0=无奖励'", None),
    ],
    # 注：project_info_node 不再需要补列兜底。2026-09 项目信息结构改造
    # （alembic 7c1e9a4b2d38）把该表整体重建为「节点定义 + 项目值」两表结构，
    # 旧列 template_node_id 已废弃，建表与索引一律由迁移负责。
}


def _warn_qrcode_project_id(cur) -> None:
    """wechat_qrcodes.project_id 删除前的提示（2026-09-30：项目id 就是行 id，不再单独占列）。

    旧列是「扫码关联 USP 项目」的业务键（企微表格同步过来），该用法随列移除；
    录入信息行的项目id 现在是行 id（str(id)），与本列无关，无需数据搬迁。
    只统计带值行数供部署时人工确认。
    """
    cur.execute(
        "SELECT COUNT(*) FROM wechat_qrcodes WHERE project_id IS NOT NULL AND project_id <> ''"
    )
    n = cur.fetchone()[0]
    if n:
        print(f"[WARN] wechat_qrcodes.project_id 有值的行 {n} 条：该关联随列删除（项目id 现为行 id）")


def _warn_qrcode_scene_str(cur) -> None:
    """wechat_qrcodes.scene_str 删除前的提示（2026-09-30：scene 改 str(id) 自动生成、不落列）。

    扫码/跳转一律用 str(id)。需注意已生成 ticket 且 scene_str ≠ str(id) 的行：
    微信侧那张码绑定的还是旧 scene，扫码 EventKey 解析出的不是行 id、会失配，
    统计出来供部署时人工确认这些码是否需重印。
    """
    cur.execute("SELECT id, scene_str, ticket FROM wechat_qrcodes")
    rows = cur.fetchall()
    mismatch = [(rid, s) for rid, s, t in rows if t and s and s != str(rid)]
    if mismatch:
        sample = ", ".join(f"{rid}(scene={s})" for rid, s in mismatch[:10])
        print(f"[WARN] 已生成 ticket 且 scene_str≠str(id) 的行 {len(mismatch)} 条（扫码会失配，需人工确认是否重印）：{sample}")


# 待删除的废弃列：{表: [(列名, 删前提示/收尾函数或 None)]}
# 列不存在时跳过（幂等）；函数只在列存在时执行一次，跑完再 DROP。
DROPS = {
    "wechat_qrcodes": [
        ("project_id", _warn_qrcode_project_id),
        ("scene_str", _warn_qrcode_scene_str),
    ],
}


def _table_exists(cur, database: str, table: str) -> bool:
    cur.execute(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_schema = %s AND table_name = %s",
        (database, table),
    )
    return bool(cur.fetchone()[0])


def _fix_collection_data_primary_key(cur, database: str) -> bool:
    """collection_data 主键/自增修复（DAS 侧重建表曾丢失 AUTO_INCREMENT）。

    表结构漂移后 id 列既无主键也无自增，导入插入报
    1364 Field 'id' doesn't have a default value（前端显示「插入数据失败」）。
    幂等：只在确实缺失时修改（ADD PRIMARY KEY 放在 MODIFY 前，
    MySQL 要求 AUTO_INCREMENT 列必须是键）。
    """
    if not _table_exists(cur, database, "collection_data"):
        return False
    cur.execute("SHOW COLUMNS FROM `collection_data`")
    cols = {row[0]: row for row in cur.fetchall()}
    cur.execute("SHOW INDEX FROM `collection_data`")
    indexes = {row[2] for row in cur.fetchall()}

    has_autoincr = "id" in cols and "auto_increment" in str(cols["id"][5]).lower()
    has_primary = "PRIMARY" in indexes
    missing_indexes = [
        n for n in ("idx_coll_unique_key", "idx_coll_time") if n not in indexes
    ]
    if has_autoincr and has_primary and not missing_indexes:
        return False

    statements = []
    if not has_primary:
        statements.append("ADD PRIMARY KEY (`id`)")
    if not has_autoincr:
        statements.append("MODIFY COLUMN `id` INT NOT NULL AUTO_INCREMENT")
    if "idx_coll_unique_key" in missing_indexes:
        statements.append(
            "ADD INDEX `idx_coll_unique_key` (`project`, `indicator`, `start_time_int`, `end_time_int`)"
        )
    if "idx_coll_time" in missing_indexes:
        statements.append("ADD INDEX `idx_coll_time` (`start_time_int`)")

    cur.execute(f"ALTER TABLE `collection_data` {', '.join(statements)}")
    print(f"[FIX] collection_data 结构修复: {', '.join(statements)}")
    return True


def _fix_collection_data_column(cur, database: str) -> bool:
    """collection_data.data 列扩容 TEXT -> LONGTEXT。

    导入含地图数据的大数据包（如跨楼层搬运项目的 mapName 等字段）时，
    单行 JSON 可超 TEXT 的 65535 字节上限，插入报
    1406 Data too long for column 'data'（前端显示「插入数据失败」）。
    幂等：仅在 data 列仍为小容量 TEXT 时修改。
    """
    if not _table_exists(cur, database, "collection_data"):
        return False
    cur.execute("SHOW COLUMNS FROM `collection_data`")
    cols = {row[0]: row for row in cur.fetchall()}
    if "data" not in cols:
        return False
    raw_type = cols["data"][1]
    if isinstance(raw_type, bytes):
        raw_type = raw_type.decode()
    col_type = raw_type.lower()
    if "text" not in col_type or any(t in col_type for t in ("medium", "long")):
        return False

    cur.execute("ALTER TABLE `collection_data` MODIFY COLUMN `data` LONGTEXT NOT NULL")
    print("[FIX] collection_data.data 扩容 TEXT -> LONGTEXT")
    return True


def main() -> int:
    cfg = _db_config()
    conn = pymysql.connect(
        host=cfg["host"], user=cfg["user"], password=cfg["password"],
        port=cfg["port"], database=cfg["database"], charset="utf8mb4",
    )
    cur = conn.cursor()
    changed = False
    try:
        for table, patches in PATCHES.items():
            # 表还不存在（比 PATCHES 清单晚引入的表，如 wechat_qrcodes）：
            # 跳过而非报错——应用启动 create_all 会按模型整表新建，自带新列
            if not _table_exists(cur, cfg["database"], table):
                print(f"[SKIP] 表 {table} 不存在（启动 create_all 时会按模型新建，含新列）")
                continue
            cur.execute(f"SHOW COLUMNS FROM `{table}`")
            existing_cols = {row[0] for row in cur.fetchall()}
            cur.execute(f"SHOW INDEX FROM `{table}`")
            existing_idx = {row[2] for row in cur.fetchall()}
            for col, ddl, index in patches:
                if col in existing_cols:
                    print(f"[SKIP] {table}.{col} 已存在")
                else:
                    cur.execute(f"ALTER TABLE `{table}` ADD COLUMN `{col}` {ddl}")
                    print(f"[ADD] {table}.{col} {ddl}")
                    changed = True
                if index and index not in existing_idx:
                    cur.execute(f"CREATE INDEX `{index}` ON `{table}` (`{col}`)")
                    print(f"[ADD] 索引 {index} on {table}({col})")
                    changed = True

        # ── 表结构漂移修复：collection_data 主键自增（导入「插入数据失败」根因） ──
        if _fix_collection_data_primary_key(cur, cfg["database"]):
            changed = True

        # ── collection_data.data 扩容 TEXT -> LONGTEXT（大数据包导入 1406 根因） ──
        if _fix_collection_data_column(cur, cfg["database"]):
            changed = True

        # ── 删除模型已移除的废弃列（删前先跑收尾函数） ──
        for table, cols in DROPS.items():
            if not _table_exists(cur, cfg["database"], table):
                print(f"[SKIP] 表 {table} 不存在（无需删列）")
                continue
            cur.execute(f"SHOW COLUMNS FROM `{table}`")
            existing_cols = {row[0] for row in cur.fetchall()}
            for col, before in cols:
                if col not in existing_cols:
                    print(f"[SKIP] {table}.{col} 不存在（无需删除）")
                    continue
                if before is not None:
                    before(cur)
                # 单列索引随列一起删除（MySQL DROP COLUMN 自动清理）
                cur.execute(f"ALTER TABLE `{table}` DROP COLUMN `{col}`")
                print(f"[DROP] {table}.{col}")
                changed = True

        conn.commit()
    finally:
        conn.close()
    print("完成：数据库结构已与代码模型对齐" if changed else "完成：无需改动（无缺失、无废弃列）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

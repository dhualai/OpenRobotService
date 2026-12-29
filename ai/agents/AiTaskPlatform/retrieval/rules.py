"""任务 Agent 附件类型。"""

# ── 附件类型（diagnose / discuss 共用）──
# 直通日志管线（不走 parse_attachments，直接解压/建索引）
PIPED_LOG_EXTS = (".log", ".txt", ".csv", ".zip", ".tar", ".tgz", ".gz")

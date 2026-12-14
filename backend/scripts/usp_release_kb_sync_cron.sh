#!/usr/bin/env bash
# USP 已发版版本 -> KB 发行说明 + 向量库增量同步（crontab 包装）
#
# 安装示例（生产服务器，部署用户）：
#   cp backend/scripts/usp_release_kb_sync_cron.sh ~/bin/
#   chmod +x ~/bin/usp_release_kb_sync_cron.sh
#   crontab -e
#   17 */4 * * * $HOME/bin/usp_release_kb_sync_cron.sh
#
# 脚本优先使用部署仓库里的 backend/scripts/usp_release_kb_sync.py；
# 尚未部署时回退到 $HOME/usp_release_kb_sync.py。
set -u

LOG="${HOME}/usp_release_kb_sync.log"
ROOT="${ORS_ROOT:-/data/apps/OpenRobotService}"
SCRIPT="${ROOT}/backend/scripts/usp_release_kb_sync.py"
[ -f "$SCRIPT" ] || SCRIPT="${HOME}/usp_release_kb_sync.py"

cd "$ROOT" || exit 1

if [ -f "$LOG" ] && [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 5242880 ]; then
  mv -f "$LOG" "$LOG.1"
fi

{
  echo "===== $(date '+%F %T') ====="
  /usr/bin/flock -n "${HOME}/.usp_release_sync.lock" \
    /usr/bin/env HF_HUB_OFFLINE=1 PYTHONPATH="$ROOT" \
    /data/workspace/ai/bin/python "$SCRIPT" --ingest \
    --state "${ROOT}/ai/kb/usp_release_sync_state.json"
  echo "rc=$?"
} >> "$LOG" 2>&1

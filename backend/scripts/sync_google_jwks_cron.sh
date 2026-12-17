#!/usr/bin/env bash
# 谷歌登录 JWKS 本地镜像同步（ORS-1521 B 方案）
# ----------------------------------------------------------------------------
# 背景：服务器直连 Google 证书端点不通，后端原本从 GitHub 镜像仓（api.github.com）
# 拉取 Google 公开公钥。为避免每次验签都依赖 GitHub 可用性与匿名 API 限流（60 次/小时/IP），
# 改为「本机 nginx 静态文件 + 定时同步」：
#   GitHub 镜像仓（Zhangjlfdf/google-jwks-mirror，Actions 每小时同步 Google 官方证书）
#     ── 本脚本每 10 分钟拉取 → 校验结构 → 原子替换 ──▶ /data/apps/.../nginx/jwks/google-jwks.json
#     ── nginx location ^~ /{t,p}/jwks/ alias 到该目录 ──▶ 后端 GOOGLE_JWKS_URL 指向自家地址
# 失败策略：拉取失败 / 校验失败一律保留旧文件（绝不覆盖），脚本退出非零并记日志。
# 代价：Google 换密钥后的恢复依赖下一次成功同步（≤10 分钟，可在服务器手动跑一次本脚本立即恢复）。
#
# 安装步骤（一次性，usp-a 身份，参照 usp_release_kb_sync_cron.sh 的落地习惯）：
#   1) cp backend/scripts/sync_google_jwks_cron.sh ~/bin/sync_google_jwks_cron.sh && chmod +x ~/bin/sync_google_jwks_cron.sh
#   2) mkdir -p /data/apps/OpenRobotService/nginx/jwks && ~/bin/sync_google_jwks_cron.sh   # 首次手动执行
#   3) crontab -e 加一行（每 10 分钟；输出与脚本日志都追加到同一日志文件）：
#        */10 * * * * $HOME/bin/sync_google_jwks_cron.sh >> $HOME/google_jwks_sync.log 2>&1
#   4) mmp nginx（443 server 内）加静态 location（也可先加到仓库 deploy/nginx/conf/nginx.conf 台账）：
#        location ^~ /t/jwks/ { alias /data/apps/OpenRobotService/nginx/jwks/; add_header Cache-Control "no-store"; }
#        location ^~ /p/jwks/ { alias /data/apps/OpenRobotService/nginx/jwks/; add_header Cache-Control "no-store"; }
#        （^~ 前缀匹配优先于全局 (\.env|\.config|\.json)$ deny 正则，否则 .json 会 403）
#      reload mmp nginx 后验证：curl -s https://usp.ep-zl.com/t/jwks/google-jwks.json | head -c 80
#   5) 后端 .env 改 GOOGLE_JWKS_URL=https://usp.ep-zl.com/t/jwks/google-jwks.json（prod 用 /p/），重启后端
#   6) 回滚：GOOGLE_JWKS_URL 改回
#        https://api.github.com/repos/Zhangjlfdf/google-jwks-mirror/contents/public/google-jwks.json
#
# 可用环境变量覆盖（便于本地测试）：JWKS_SOURCE_URL / JWKS_OUT_FILE / JWKS_LOG_FILE / JWKS_PYTHON
# ----------------------------------------------------------------------------
set -u

LOG_FILE="${JWKS_LOG_FILE:-$HOME/google_jwks_sync.log}"
OUT_FILE="${JWKS_OUT_FILE:-/data/apps/OpenRobotService/nginx/jwks/google-jwks.json}"
SOURCE_URL="${JWKS_SOURCE_URL:-https://api.github.com/repos/Zhangjlfdf/google-jwks-mirror/contents/public/google-jwks.json}"
PY="${JWKS_PYTHON:-python3}"
LOCK_FILE="${JWKS_LOCK_FILE:-$HOME/.google_jwks_sync.lock}"
MAX_LOG_BYTES=5242880

log() {
  echo "[$(date '+%F %T')] $*" >> "$LOG_FILE"
}

# 日志轮转：超 5MB 备份一份（与 usp_release_kb_sync_cron.sh 约定一致）
if [ -f "$LOG_FILE" ] && [ "$(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0)" -gt "$MAX_LOG_BYTES" ]; then
  mv -f "$LOG_FILE" "$LOG_FILE.1"
fi

# 防重入（cron 间隔 10 分钟远大于耗时，正常情况下不会撞，仍加锁兜底；本机无 flock 时跳过）
if command -v flock >/dev/null 2>&1; then
  exec 9>"$LOCK_FILE" || exit 1
  flock -n 9 || { log "already running, skip"; exit 0; }
fi

if ! command -v "$PY" >/dev/null 2>&1; then
  log "python not found: $PY"
  exit 1
fi

OUT_DIR=$(dirname "$OUT_FILE")
if ! mkdir -p "$OUT_DIR" 2>/dev/null; then
  log "mkdir failed: $OUT_DIR"
  exit 1
fi

# 拉取到同目录临时文件（同目录才能保证下面 mv 是原子替换）：
# - -f：HTTP 非 2xx 即失败；--retry 3 网络抖动自动重试；--max-time 20 防挂死
# - Accept 头：GitHub contents API 返回 raw 文件内容（对 raw.githubusercontent.com 等其它源无副作用）
TMP_FILE=$(mktemp "$OUT_DIR/.google-jwks.XXXXXX" 2>/dev/null) || { log "mktemp failed in $OUT_DIR"; exit 1; }
trap 'rm -f "$TMP_FILE"' EXIT

if ! curl -fsSL --max-time 20 --retry 3 --retry-delay 2 \
    -H 'Accept: application/vnd.github.raw+json' \
    -o "$TMP_FILE" "$SOURCE_URL"; then
  log "fetch failed url=$SOURCE_URL (keep old file)"
  exit 1
fi

# 结构校验：JSON 可解析、keys 非空数组、每个 key 必含 kty/kid/alg/use/n/e（防坏数据覆盖好镜像）
if ! KEYS_INFO=$("$PY" - "$TMP_FILE" 2>>"$LOG_FILE" <<'PY'
import json, sys

data = json.load(open(sys.argv[1], encoding="utf-8"))
keys = data.get("keys") if isinstance(data, dict) else None
if not isinstance(keys, list) or not keys:
    raise SystemExit("invalid payload: keys missing or empty")
for k in keys:
    if not isinstance(k, dict):
        raise SystemExit("invalid payload: key entry is not an object")
    for f in ("kty", "kid", "alg", "use", "n", "e"):
        if not k.get(f):
            raise SystemExit(f"invalid payload: key missing {f}")
print(f"keys={len(keys)}")
PY
); then
  log "validate failed url=$SOURCE_URL (keep old file)"
  exit 1
fi

# 内容未变：不替换（保持 mtime 稳定，日志只记 unchanged）
if [ -f "$OUT_FILE" ] && cmp -s "$TMP_FILE" "$OUT_FILE"; then
  log "unchanged ($KEYS_INFO)"
  exit 0
fi

chmod 644 "$TMP_FILE" 2>/dev/null || true
# 同文件系统内 mv 为原子 rename：读方（nginx）要么看到旧文件要么看到新文件，不会读到半截
if ! mv -f "$TMP_FILE" "$OUT_FILE"; then
  log "mv failed: $OUT_FILE (keep old file)"
  exit 1
fi
log "updated $OUT_FILE ($KEYS_INFO, $(stat -c%s "$OUT_FILE" 2>/dev/null || echo '?') bytes)"

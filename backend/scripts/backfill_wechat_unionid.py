"""公众号存量微信用户 unionid 回填（ORS-1521 二期扫码登录前置，幂等）。

背景：
- 扫码登录（开放平台网站应用）只能拿到网站应用 openid + unionid；存量公众号用户
  的 users.id 存的是公众号 openid 且 external_credentials.wechat.unionid 为空，
  直接扫码会因匹配不到 unionid 被当成新用户自动建号（重复账号）。
- 本脚本用公众号基础 access_token 调 /cgi-bin/user/info/batchget（每次≤100），
  按公众号 openid（users.id）拉取 unionid，写回
  external_credentials.wechat = {unionid, gzh_openid}；已关注用户一般能拿到，
  未关注/取关/非开放平台绑定的用户微信不返回 unionid，计入 no_unionid，不影响运行。

用法（在 backend 目录、用对应环境 venv 执行）：
    python -m scripts.backfill_wechat_unionid              # 默认 dry-run，只统计不写库
    python -m scripts.backfill_wechat_unionid --execute    # 实际写库
    python -m scripts.backfill_wechat_unionid --execute --limit 50
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

# 确保 backend 包可导入（与 backend/scripts 其它脚本口径一致）
sys.path.insert(0, ".")

from app.core.database import db_manager
from app.models.identity import UserDB
from app.wechat.services.wechat_service import wechat_service


def _load_missing(db):
    rows = db.query(UserDB).filter(UserDB.username.like("wechat_%")).all()
    missing = []
    for row in rows:
        ec = {}
        if row.external_credentials:
            try:
                parsed = json.loads(row.external_credentials)
                if isinstance(parsed, dict):
                    ec = parsed
            except Exception:
                ec = {}
        wechat = ec.get("wechat")
        if isinstance(wechat, dict) and wechat.get("unionid"):
            continue
        missing.append((row.id, row.username, ec))
    return missing


async def _fetch_batch(openids):
    return await wechat_service.batch_get_user_info(
        [{"openid": oid, "lang": "zh_CN"} for oid in openids]
    )


def backfill(execute: bool = False, limit: int = 0) -> dict:
    db = db_manager.get_db()
    try:
        missing = _load_missing(db)
    finally:
        db.close()

    if limit and limit > 0:
        missing = missing[:limit]

    stats = {"total": len(missing), "would_update": 0, "updated": 0, "no_unionid": 0, "errors": 0}
    if not missing:
        return stats

    for start in range(0, len(missing), 100):
        chunk = missing[start:start + 100]
        result = asyncio.run(_fetch_batch([item[0] for item in chunk]))
        if not result or "user_info_list" not in result:
            stats["errors"] += len(chunk)
            print(f"[ERROR] batch_get_user_info 失败: {str(result)[:200]}")
            continue
        info_map = {
            str(item.get("openid") or ""): item
            for item in (result.get("user_info_list") or [])
        }
        for user_id, username, ec in chunk:
            info = info_map.get(user_id) or {}
            unionid = str(info.get("unionid") or "").strip()
            if not unionid:
                stats["no_unionid"] += 1
                continue
            if not execute:
                stats["would_update"] += 1
                print(f"[DRY-RUN] would backfill unionid: {username}")
                continue
            wechat = ec.get("wechat") if isinstance(ec.get("wechat"), dict) else {}
            wechat["unionid"] = unionid
            wechat["gzh_openid"] = user_id
            ec["wechat"] = wechat
            if db_manager.update_user(user_id, external_credentials=ec):
                stats["updated"] += 1
            else:
                stats["errors"] += 1
                print(f"[ERROR] update_user 失败: {username}")
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="回填公众号存量用户 unionid（默认 dry-run）")
    parser.add_argument("--execute", action="store_true", help="实际写库（不加只统计）")
    parser.add_argument("--limit", type=int, default=0, help="最多处理多少条（0=全部）")
    args = parser.parse_args()
    stats = backfill(execute=args.execute, limit=args.limit)
    print(json.dumps(stats, ensure_ascii=False))
    return 0 if stats["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

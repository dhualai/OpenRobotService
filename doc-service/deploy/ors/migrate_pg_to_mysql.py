#!/usr/bin/env python3
"""把旧智库 Postgres 数据迁到摇人吧 MySQL 的 kb_* 表（一次性脚本）。

只读旧 PG，写入目标 MySQL；保留密文、主键、UTC 时间，不改写正文密钥。
运行前请停止目标环境的 kb API 进程，目标库的 kb_* 表须为空
（先在同一目标库执行 alembic upgrade head 建表）。

用法（在 doc-service/server 目录下用该环境 venv 执行）：
  SOURCE_DATABASE_URL='postgresql+psycopg://...' \
  TARGET_DATABASE_URL='mysql+pymysql://kb_env:...@127.0.0.1:3306/helpdesk_test?charset=utf8mb4' \
  TOPO_CONTENT_KEY='<该环境的正文密钥>' \
  .venv/bin/python ../deploy/ors/migrate_pg_to_mysql.py --dry-run
去掉 --dry-run 即正式迁移。

- 源表名去掉 kb_ 前缀（users -> kb_users ...），跳过旧 sessions。
- pg timestamptz 统一转为 UTC naive；MySQL 会话固定 UTC。
- 不碰 kb_supplement_* 等摇人吧自己的表（脚本只会写 Base.metadata 里的 kb_* 表）。
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import BigInteger, Integer, MetaData, create_engine, event, func, inspect, select, text
from sqlalchemy.engine import make_url

SERVER_ROOT = Path(__file__).resolve().parents[2] / "server"
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.infra.crypto import ContentCrypto, CryptoError  # noqa: E402
from app.infra.db import create_db_engine  # noqa: E402
from app.infra.models import Base  # noqa: E402

SKIP_SOURCE = {"alembic_version"}
SKIP_TARGET = {"kb_sessions"}


def _norm(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    return value


def _table_rows(conn, table):
    rows = conn.execute(select(table)).mappings().all()
    return [{k: _norm(v) for k, v in r.items()} for r in rows]


def _verify_decrypt(dst_conn, crypto: ContentCrypto) -> list[str]:
    problems: list[str] = []
    mods = dst_conn.execute(
        text("SELECT product, id, title_blob, sub_blob FROM kb_modules")
    ).mappings()
    for m in mods:
        if m["title_blob"]:
            try:
                crypto.decrypt_text(bytes(m["title_blob"]), aad=f"module.title:{m['product']}:{m['id']}")
            except CryptoError:
                problems.append(f"module.title:{m['product']}:{m['id']}")
        if m["sub_blob"]:
            try:
                crypto.decrypt_text(bytes(m["sub_blob"]), aad=f"module.sub:{m['product']}:{m['id']}")
            except CryptoError:
                problems.append(f"module.sub:{m['product']}:{m['id']}")
    docs = dst_conn.execute(
        text("SELECT product, module_id, version, body_blob FROM kb_documents")
    ).mappings()
    for d in docs:
        try:
            crypto.decrypt(bytes(d["body_blob"]), aad=f"document:{d['product']}:{d['module_id']}:{d['version']}")
        except CryptoError:
            problems.append(f"document:{d['product']}:{d['module_id']}:{d['version']}")
    reqs = dst_conn.execute(text("SELECT requirement_id, body_blob FROM kb_requirement_docs")).mappings()
    for r in reqs:
        try:
            crypto.decrypt(bytes(r["body_blob"]), aad=f"requirement:{r['requirement_id']}")
        except CryptoError:
            problems.append(f"requirement:{r['requirement_id']}")
    if "kb_drafts" in Base.metadata.tables:
        drafts_tbl = Base.metadata.tables["kb_drafts"]
        if "body_blob" in drafts_tbl.c:
            drafts = dst_conn.execute(text("SELECT id, body_blob FROM kb_drafts")).mappings()
            for d in drafts:
                if not d["body_blob"]:
                    continue
                try:
                    crypto.decrypt(bytes(d["body_blob"]), aad=f"draft:{d['id']}")
                except CryptoError:
                    problems.append(f"draft:{d['id']}")
    revs = dst_conn.execute(
        text("SELECT product, module_id, version, body_blob FROM kb_document_revisions")
    ).mappings()
    for r in revs:
        try:
            crypto.decrypt(
                bytes(r["body_blob"]),
                aad=f"document:{r['product']}:{r['module_id']}:{r['version']}",
            )
        except CryptoError:
            problems.append(f"document_revision:{r['product']}:{r['module_id']}:{r['version']}")
    rrevs = dst_conn.execute(
        text("SELECT requirement_id, body_blob FROM kb_requirement_revisions")
    ).mappings()
    for r in rrevs:
        try:
            crypto.decrypt(bytes(r["body_blob"]), aad=f"requirement:{r['requirement_id']}")
        except CryptoError:
            problems.append(f"requirement_revision:{r['requirement_id']}")
    rels = dst_conn.execute(
        text("SELECT id, added_blob, fixed_blob, remark_blob FROM kb_product_releases")
    ).mappings()
    for rel in rels:
        for field in ("added", "fixed", "remark"):
            blob = rel[f"{field}_blob"]
            if not blob:
                continue
            try:
                crypto.decrypt_text(bytes(blob), aad=f"release.{field}:{rel['id']}")
            except (CryptoError, UnicodeDecodeError):
                problems.append(f"release.{field}:{rel['id']}")
    notes = dst_conn.execute(
        text("SELECT release_id, module_id, explanation_blob FROM kb_release_notes")
    ).mappings()
    for n in notes:
        blob = n["explanation_blob"]
        if not blob:
            continue
        try:
            crypto.decrypt_text(
                bytes(blob), aad=f"release.note:{n['release_id']}:{n['module_id']}"
            )
        except (CryptoError, UnicodeDecodeError):
            problems.append(f"release.note:{n['release_id']}:{n['module_id']}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只对比列与行数，不写目标库")
    ap.add_argument("--skip-decrypt-check", action="store_true")
    args = ap.parse_args()

    source_url = os.environ.get("SOURCE_DATABASE_URL", "").strip()
    target_url = os.environ.get("TARGET_DATABASE_URL", "").strip()
    content_key = os.environ.get("TOPO_CONTENT_KEY", "").strip()
    if not source_url or not target_url:
        print("error: 需要 SOURCE_DATABASE_URL 与 TARGET_DATABASE_URL", file=sys.stderr)
        return 2
    src_db = (make_url(source_url).database or "").lower()
    dst_db = (make_url(target_url).database or "").lower()
    if not src_db.startswith("topo") or "helpdesk" in src_db or "helpdesk" in source_url.lower().split("@")[-1].split("/")[0]:
        print(f"error: 源库名异常 {src_db!r}，拒绝执行", file=sys.stderr)
        return 2
    if dst_db == "helpdesk_724":
        if os.environ.get("ALLOW_PROD", "") != "1":
            print("error: 目标为生产库 helpdesk_724；如确实要迁移请显式加 ALLOW_PROD=1", file=sys.stderr)
            return 2
    elif dst_db != "helpdesk_test" and not dst_db.startswith("kb_test"):
        print(
            f"error: 目标库名 {dst_db!r} 不在允许范围（仅 helpdesk_test / kb_test*；"
            "生产 helpdesk_724 需 ALLOW_PROD=1）",
            file=sys.stderr,
        )
        return 2

    src_engine = create_engine(source_url)

    @event.listens_for(src_engine, "connect")
    def _set_utc(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("SET TIME ZONE 'UTC'")
        cur.close()

    dst_engine = create_db_engine(target_url)
    src_meta = MetaData()
    src_meta.reflect(bind=src_engine)

    targets = [t for t in Base.metadata.sorted_tables if t.name not in SKIP_TARGET]
    print(f"source db={src_db} target db={dst_db} tables={len(targets)} dry_run={args.dry_run}")

    plan = []
    for t in targets:
        sname = t.name[3:] if t.name.startswith("kb_") else t.name
        if sname in SKIP_SOURCE:
            continue
        st = src_meta.tables.get(sname)
        if st is None:
            print(f"error: 源库缺少表 {sname}（对应 {t.name}）", file=sys.stderr)
            return 2
        scol = {c.name for c in st.columns}
        tcol = {c.name for c in t.columns}
        if scol != tcol:
            print(
                f"error: {t.name} 列不一致: 源多 {sorted(scol - tcol)} 目标多 {sorted(tcol - scol)}",
                file=sys.stderr,
            )
            return 2
        plan.append((t, st))

    with src_engine.connect() as sconn, dst_engine.connect() as dconn:
        trans = dconn.begin()
        all_rows: dict[str, list[dict]] = {}
        for t, st in plan:
            scount = sconn.execute(select(func.count()).select_from(st)).scalar_one()
            dcount = dconn.execute(select(func.count()).select_from(t)).scalar_one()
            print(f"  {t.name:<28} source={scount:<6} target={dcount}")
            if dcount != 0:
                print(f"error: 目标表 {t.name} 非空（{dcount} 行），拒绝覆盖；请先备份并清空", file=sys.stderr)
                trans.rollback()
                return 2
            if not args.dry_run and scount:
                all_rows[t.name] = _table_rows(sconn, st)
        if args.dry_run:
            trans.rollback()
            print("dry-run 完成，未写入目标库")
            return 0

        for t in targets:
            if t.name in SKIP_TARGET:
                continue
            rows = all_rows.get(t.name) or []
            if rows:
                dconn.execute(t.insert(), rows)
        print("数据已插入事务，开始校验…")

        for t, st in plan:
            scount = sconn.execute(select(func.count()).select_from(st)).scalar_one()
            dcount = dconn.execute(select(func.count()).select_from(t)).scalar_one()
            if scount != dcount:
                print(f"error: {t.name} 行数不一致 source={scount} target={dcount}，回滚", file=sys.stderr)
                trans.rollback()
                return 2
        if not args.skip_decrypt_check:
            if not content_key:
                print("error: 未提供 TOPO_CONTENT_KEY，无法做解密校验（或加 --skip-decrypt-check）", file=sys.stderr)
                trans.rollback()
                return 2
            problems = _verify_decrypt(dconn, ContentCrypto(content_key))
            if problems:
                print(f"error: 解密校验失败 {len(problems)} 处（前 10）：{problems[:10]}，回滚", file=sys.stderr)
                trans.rollback()
                return 2
            print("解密校验通过")
        trans.commit()

    # 显式把自增主键的 AUTO_INCREMENT 拨到 max+1。
    with dst_engine.begin() as dconn:
        insp = inspect(dst_engine)
        for t, _st in plan:
            pk_cols = list(insp.get_pk_constraint(t.name).get("constrained_columns") or [])
            if len(pk_cols) != 1 or pk_cols[0] not in t.c:
                continue
            col = t.c[pk_cols[0]]
            if not isinstance(col.type, (Integer, BigInteger)):
                continue
            if col.autoincrement is False:
                continue
            mx = dconn.execute(select(func.max(col))).scalar()
            if mx is not None:
                dconn.execute(text(f"ALTER TABLE `{t.name}` AUTO_INCREMENT = {int(mx) + 1}"))

    with dst_engine.connect() as dconn:
        for t, _st in plan:
            n = dconn.execute(select(func.count()).select_from(t)).scalar_one()
            print(f"  done {t.name:<28} {n}")
    print("迁移完成")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

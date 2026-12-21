#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USP 已发版版本 → 知识库发行说明 + 向量库增量同步。

数据源：知识库门户的发版表（product_releases / 老库 kb_product_releases）。
只有 published_at 非空的版本才算「已确认发版」，才会生成 KB 文件并入库。

首次接入：
    python backend/scripts/usp_release_kb_sync.py --init

日常（建议每周发版确认后跑一次）：
    HF_HUB_OFFLINE=1 python backend/scripts/usp_release_kb_sync.py --ingest

只写 KB 文件、不入向量库：
    python backend/scripts/usp_release_kb_sync.py

预览：
    python backend/scripts/usp_release_kb_sync.py --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CHINA = timezone(timedelta(hours=8), "Asia/Shanghai")
DEFAULT_KB_ROOT = "/data/apps/OpenRobotService-Data/kb"
DEFAULT_PORTAL_CONF = "/etc/supervisor/conf.d/test-open-robot-kb.conf"
DEFAULT_BACKEND_ENV = "/data/apps/OpenRobotService/backend/.env"


# ─────────────────────── 发版内容加解密（与知识库门户一致） ───────────────────────


class ContentCrypto:
    """AES-256-GCM envelope，blob 格式与 kb-portal/server/app/infra/crypto.py 一致。"""

    MAGIC = b"TP1"
    NONCE_LEN = 12
    DEK_LEN = 32
    TAG_LEN = 16
    WRAPPED_DEK_LEN = DEK_LEN + TAG_LEN

    def __init__(self, kek_material: str):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401

        raw = (kek_material or "").strip()
        key = None
        for decoder in (
            lambda x: base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)),
            lambda x: bytes.fromhex(x),
            lambda x: x.encode("utf-8"),
        ):
            try:
                candidate = decoder(raw)
            except Exception:
                continue
            if len(candidate) >= 32:
                key = hashlib.sha256(candidate).digest()
                break
        if key is None:
            raise ValueError("content key too short")
        self._kek = key

    def decrypt(self, blob: bytes, *, aad: str) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        if not blob or not blob.startswith(self.MAGIC):
            raise ValueError("unknown blob")
        bound = aad.encode("utf-8")
        p = len(self.MAGIC)
        wrap_nonce = blob[p:p + self.NONCE_LEN]
        p += self.NONCE_LEN
        wrapped = blob[p:p + self.WRAPPED_DEK_LEN]
        p += self.WRAPPED_DEK_LEN
        body_nonce = blob[p:p + self.NONCE_LEN]
        p += self.NONCE_LEN
        ciphertext = blob[p:]
        try:
            dek = AESGCM(self._kek).decrypt(wrap_nonce, wrapped, b"dek|" + bound)
            return AESGCM(dek).decrypt(body_nonce, ciphertext, bound)
        except InvalidTag as exc:
            raise ValueError("decrypt failed") from exc

    def decrypt_text(self, blob: bytes, *, aad: str) -> str:
        return self.decrypt(blob, aad=aad).decode("utf-8")


# ─────────────────────────── 配置 ───────────────────────────


def _read_env_file(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    p = Path(path)
    if not p.is_file():
        return out
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def _read_portal_conf(path: str) -> dict[str, str]:
    p = Path(path)
    try:
        if not p.is_file():
            return {}
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        # conf 可能被改成 root 600（usp-a 读不了）：给出可读告警而不是 traceback
        print(f"[WARN] 无法读取门户配置 {path}: {exc}")
        return {}
    return dict(re.findall(r'([A-Z_]+)="([^"]*)"', text))


def resolve_settings(args: argparse.Namespace) -> tuple[str, str]:
    db_url = args.db_url or os.getenv("DATABASE_URL", "")
    content_key = os.getenv("TOPO_CONTENT_KEY", "")
    if args.env_file:
        env = _read_env_file(args.env_file)
        db_url = db_url or env.get("DATABASE_URL", "")
        content_key = content_key or env.get("TOPO_CONTENT_KEY", "")
    if args.portal_conf:
        conf = _read_portal_conf(args.portal_conf)
        db_url = db_url or conf.get("DATABASE_URL", "")
        content_key = content_key or conf.get("TOPO_CONTENT_KEY", "")
    if not db_url and Path(DEFAULT_BACKEND_ENV).is_file():
        db_url = _read_env_file(DEFAULT_BACKEND_ENV).get("DATABASE_URL", "")
    if not db_url:
        raise SystemExit("缺少 DATABASE_URL（--db-url / --env-file / 环境变量）")
    if not content_key:
        raise SystemExit("缺少 TOPO_CONTENT_KEY（--env-file / --portal-conf / 环境变量）")
    return db_url, content_key


# ─────────────────────────── 发版表 ───────────────────────────


def table_names(engine) -> dict[str, str]:
    from sqlalchemy import inspect

    names = set(inspect(engine).get_table_names())
    prefix = "kb_" if "kb_product_releases" in names else ""
    required = {key: f"{prefix}{key}" for key in ("product_releases", "release_notes", "modules")}
    missing = [value for value in required.values() if value not in names]
    if missing:
        raise SystemExit(f"数据库缺表: {', '.join(missing)}（现有表: {sorted(names)[:20]}）")
    return required


def _as_bytes(value: Any) -> bytes | None:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return str(value).encode("utf-8")


def _decrypt(crypto, blob: Any, aad: str) -> str:
    raw = _as_bytes(blob)
    if not raw:
        return ""
    try:
        return crypto.decrypt_text(raw, aad=aad)
    except Exception as exc:  # 密钥不匹配时不要把整轮同步打断
        print(f"[WARN] 解密失败 aad={aad}: {exc}")
        return ""


def _local_date(published_at: Any) -> str:
    if isinstance(published_at, datetime):
        value = published_at
    else:
        value = datetime.fromisoformat(str(published_at))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(CHINA).date().isoformat()


def load_published(engine, crypto) -> list[dict]:
    from sqlalchemy import text

    tables = table_names(engine)
    with engine.connect() as conn:
        rows = conn.execute(text(
            f"SELECT id, semver, published_at, added_blob, fixed_blob, remark_blob "
            f"FROM {tables['product_releases']} WHERE product='usp' AND published_at IS NOT NULL"
        )).mappings().all()
        release_ids = [str(row["id"]) for row in rows]
        notes: dict[str, list[dict]] = {}
        if release_ids:
            placeholders = ",".join(f":r{i}" for i in range(len(release_ids)))
            params = {f"r{i}": rid for i, rid in enumerate(release_ids)}
            note_rows = conn.execute(text(
                f"SELECT n.release_id, n.module_id, n.relative, n.explanation_blob, m.title_blob "
                f"FROM {tables['release_notes']} n "
                f"LEFT JOIN {tables['modules']} m ON m.product='usp' AND m.id=n.module_id "
                f"WHERE n.release_id IN ({placeholders})"
            ), params).mappings().all()
            for note in note_rows:
                rid = str(note["release_id"])
                module_id = str(note["module_id"] or "")
                title = _decrypt(crypto, note["title_blob"], f"module.title:usp:{module_id}") or module_id
                body = _decrypt(crypto, note["explanation_blob"], f"release.note:{rid}:{module_id}")
                if body:
                    notes.setdefault(rid, []).append({
                        "module_id": module_id,
                        "title": title,
                        "relative": str(note["relative"] or ""),
                        "note": body,
                    })
    out = []
    for row in rows:
        rid = str(row["id"])
        out.append({
            "id": rid,
            "version": str(row["semver"]).strip().lstrip("vV"),
            "date": _local_date(row["published_at"]),
            "added": _decrypt(crypto, row["added_blob"], f"release.added:{rid}"),
            "fixed": _decrypt(crypto, row["fixed_blob"], f"release.fixed:{rid}"),
            "remark": _decrypt(crypto, row["remark_blob"], f"release.remark:{rid}"),
            "notes": notes.get(rid, []),
        })
    out.sort(key=lambda item: tuple(int(p) for p in re.findall(r"\d+", item["version"])))
    return out


# ─────────────────────────── KB 文档 ───────────────────────────


def _split_section(text: str, title: str) -> tuple[int, str]:
    """把 DB 里「标题（N）+ 列表」的文本拆成数量和正文。"""
    body = (text or "").strip()
    if not body:
        return 0, ""
    lines = body.splitlines()
    count = 0
    match = re.match(rf"^{re.escape(title)}\s*[（(](\d+)[）)]\s*$", lines[0].strip())
    if match:
        count = int(match.group(1))
        lines = lines[1:]
    body = "\n".join(lines).strip()
    if not count:
        count = sum(1 for line in body.splitlines() if line.strip().startswith("- "))
    return count, body


def build_markdown(release: dict) -> str:
    version = release["version"]
    add_count, add_body = _split_section(release["added"], "新增与优化功能")
    fix_count, fix_body = _split_section(release["fixed"], "修复的问题")
    _, remark_body = _split_section(release["remark"], "其他缺陷处理")
    lines = [
        f"## v{version}（{release['date']}）",
        "",
        f"v{version} 版本新增 {add_count} 项功能、修复 {fix_count} 个问题。",
        "",
        f"### 新增与优化功能（{add_count}）",
        "",
        add_body or "- 本版本数据库未记录新增功能。",
        "",
        f"### 修复的问题（{fix_count}）",
        "",
        fix_body or "- 本版本数据库未记录修复问题。",
    ]
    if remark_body:
        lines += ["", "### 备注", "", remark_body]
    if release["notes"]:
        lines += ["", f"### 模块变更说明（{len(release['notes'])}）", ""]
        for note in release["notes"]:
            label = note["title"]
            if note["relative"]:
                label += f"（{note['relative']}）"
            lines.append(f"- {label}：{note['note'].strip()}")
    return "\n".join(lines).rstrip() + "\n"


def find_existing(history_dir: Path, version: str) -> Path | None:
    matches = sorted(history_dir.glob(f"* v{version} 功能与问题.md"))
    return matches[0] if matches else None


def has_release_items(release: dict) -> bool:
    """门户库该版本是否有实质内容（新增/修复/其他缺陷）。

    2026-12-17 事故：门户库迁移后旧版本说明为空（或解密失败），脚本按空数据
    生成「新增 0 项、修复 0 个问题」文件并 upsert 覆盖了 KB 里原有的版本历史。
    内容为空时一律跳过——不覆盖 KB 文件、不入库、不记入状态，等门户数据补全后再同步。
    模块变更说明（notes）不算实质内容：旧版本可能只有几条短备注、没有新增/修复清单。
    """
    add_count, _ = _split_section(release.get("added", ""), "新增与优化功能")
    fix_count, _ = _split_section(release.get("fixed", ""), "修复的问题")
    _, remark_body = _split_section(release.get("remark", ""), "其他缺陷处理")
    return add_count > 0 or fix_count > 0 or bool(remark_body.strip())


def write_document(history_dir: Path, release: dict) -> tuple[Path, str, bool]:
    existing = find_existing(history_dir, release["version"])
    target = existing or history_dir / f"{release['date']} v{release['version']} 功能与问题.md"
    content = build_markdown(release)
    changed = not target.is_file() or target.read_text(encoding="utf-8") != content
    return target, content, changed


# ─────────────────────────── 增量入库 ───────────────────────────


def ingest_document(path: Path, kb_root: Path) -> None:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from ai.config import get_ai_config
    from ai.ingestion.parsers.kb_markdown import KBDomainIngester
    from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

    ingester = KBDomainIngester(domain="team", kb_root=kb_root)
    ingester.rebuild = False
    ingester.source_paths = [path]
    entries = ingester.parse()
    if not entries:
        raise RuntimeError(f"未解析出任何 chunk: {path}")
    chunks = [ingester.to_chunk(entry) for entry in entries]
    collection = ingester.pointer_reader()
    if not collection:
        raise RuntimeError("没有活跃 team 集合指针")
    client = ingester._make_qdrant_client(get_ai_config())
    try:
        if not client.collection_exists(collection):
            raise RuntimeError(f"集合不存在: {collection}")
        rel = path.resolve().relative_to(ingester._domain_dir.resolve()).as_posix()
        client.delete(
            collection_name=collection,
            points_selector=FilterSelector(filter=Filter(must=[
                FieldCondition(key="source_file", match=MatchValue(value=rel)),
            ])),
        )
        asyncio.run(ingester.embed_and_upsert(chunks, collection, client=client))
    finally:
        try:
            client.close()
        except Exception:
            pass


# ─────────────────────────── 状态 ───────────────────────────


def load_state(path: Path) -> dict:
    if not path.is_file():
        return {"version": 1, "synced": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data.setdefault("version", 1)
        data.setdefault("synced", {})
        return data
    except Exception as exc:
        raise SystemExit(f"状态文件损坏: {path}: {exc}")


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def content_hash(release: dict) -> str:
    payload = json.dumps({key: release[key] for key in ("version", "date", "added", "fixed", "remark", "notes")},
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# ─────────────────────────── 主流程 ───────────────────────────


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-url", default="")
    parser.add_argument("--env-file", default="")
    parser.add_argument("--portal-conf", default=DEFAULT_PORTAL_CONF)
    parser.add_argument("--kb-root", default=os.getenv("KB_DIR") or DEFAULT_KB_ROOT)
    parser.add_argument("--state", default="")
    parser.add_argument("--version", action="append", default=[], help="只处理指定版本，可重复")
    parser.add_argument("--init", action="store_true", help="把当前已发布版本记为已同步，不生成文件")
    parser.add_argument("--force", action="store_true", help="忽略状态，强制重新生成")
    parser.add_argument("--ingest", action="store_true", help="写入后增量入向量库")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    db_url, content_key = resolve_settings(args)
    kb_root = Path(args.kb_root).resolve()
    history_dir = kb_root / "team" / "USP" / "release_notes" / "版本历史"
    if not history_dir.is_dir():
        raise SystemExit(f"版本历史目录不存在: {history_dir}")
    state_path = Path(args.state).resolve() if args.state else PROJECT_ROOT / "ai" / "kb" / "usp_release_sync_state.json"

    from sqlalchemy import create_engine

    try:
        crypto = ContentCrypto(content_key)
    except Exception as exc:
        raise SystemExit(f"TOPO_CONTENT_KEY 无效: {exc}")

    engine = create_engine(db_url)
    releases = load_published(engine, crypto)
    engine.dispose()
    if args.version:
        wanted = {str(v).lstrip("vV") for v in args.version}
        releases = [item for item in releases if item["version"] in wanted]
    state = load_state(state_path)

    if args.init:
        for release in releases:
            state["synced"][release["version"]] = {
                "published_at": release["date"],
                "hash": content_hash(release),
            }
        if not args.dry_run:
            save_state(state_path, state)
        print(f"[INIT] 已登记 {len(releases)} 个已发布版本 -> {state_path}")
        return 0

    pending = []
    for release in releases:
        digest = content_hash(release)
        saved = state["synced"].get(release["version"])
        target = find_existing(history_dir, release["version"])
        if not args.force and saved and saved.get("hash") == digest and target and target.is_file():
            continue
        pending.append((release, target, digest))

    print(f"[INFO] 已发布 {len(releases)} 个版本，待生成 {len(pending)} 个")
    failed = 0
    skipped = 0
    for release, target, digest in pending:
        if not has_release_items(release):
            print(f"  [SKIP] v{release['version']}：门户库该版本无新增/修复内容（疑似未填入或解密失败），"
                  f"不覆盖 KB、不入库、不记状态")
            skipped += 1
            continue
        target, content, changed = write_document(history_dir, release)
        action = "CREATE" if not target.is_file() else ("UPDATE" if changed else "KEEP")
        print(f"  [{action}] v{release['version']} ({release['date']}) -> {target.name}")
        if args.dry_run:
            continue
        if changed:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        if args.ingest:
            try:
                ingest_document(target, kb_root)
                print(f"    [INGEST] ok: {target.name}")
            except Exception as exc:
                failed += 1
                print(f"    [INGEST][ERR] {target.name}: {exc}")
                continue
        state["synced"][release["version"]] = {
            "published_at": release["date"],
            "file": target.name,
            "hash": digest,
        }
        if not args.dry_run:
            save_state(state_path, state)
    print(f"[DONE] 生成 {len(pending) - failed - skipped} 个，跳过 {skipped} 个，失败 {failed} 个；状态: {state_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

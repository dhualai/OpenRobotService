# -*- coding: utf-8 -*-
"""kb_sync 的服务器端按篇增量入库 worker（由 ai/scripts/kb_sync.py 上传到 /tmp 执行）。

用法（在服务器应用根目录、PYTHONPATH=应用根目录 下）：
    python kb_sync_ingest_remote.py <files_list.txt> <kb_root>

- files_list.txt 每行一个 KB 相对路径（如 team/USP/diagnosis_cards/task/KB-TASK-002.md）
- 按 domain 分批（每批 ≤120 文件）：parse → to_chunk → 按 source_file 删除旧点 → embed_and_upsert
- 幂等：重复执行结果一致；文件被清空/解析不出 chunk 时也会清掉旧点
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

BATCH_FILES = 120
INGEST_DOMAINS = ("team", "company", "industry", "project", "personal")


def _log(msg: str):
    print(msg, flush=True)


def main() -> int:
    if len(sys.argv) < 3:
        _log("用法: kb_sync_ingest_remote.py <files_list.txt> <kb_root>")
        return 2
    list_path = Path(sys.argv[1])
    kb_root = Path(sys.argv[2])
    rels = [ln.strip() for ln in list_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not rels:
        _log("[DONE] 空文件列表，无需入库")
        return 0

    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from ai.config import get_ai_config
    from ai.ingestion.parsers.kb_markdown import KBDomainIngester
    from qdrant_client.models import FieldCondition, Filter, FilterSelector, MatchValue

    by_domain: dict[str, list[str]] = {}
    for rel in rels:
        dom = rel.split("/", 1)[0]
        if dom not in INGEST_DOMAINS:
            _log(f"[WARN] 跳过未知/不入库域: {rel}")
            continue
        by_domain.setdefault(dom, []).append(rel)

    failed = 0
    total_chunks = 0
    for dom in sorted(by_domain):
        items = sorted(by_domain[dom])
        ing = KBDomainIngester(domain=dom, kb_root=kb_root)
        ing.rebuild = False
        collection = ing.pointer_reader()
        if not collection:
            _log(f"[ERR] {dom} 域没有活跃集合指针，跳过 {len(items)} 个文件")
            failed += len(items)
            continue
        client = ing._make_qdrant_client(get_ai_config())
        _log(f"[{dom}] collection={collection} files={len(items)}")
        try:
            for start in range(0, len(items), BATCH_FILES):
                batch = items[start:start + BATCH_FILES]
                ing.source_paths = [kb_root / r for r in batch]
                try:
                    entries = ing.parse()
                    chunks = [ing.to_chunk(e) for e in entries]
                    # 删除本批所有文件的旧 chunk（含解析不出内容被清空的文件）
                    del_rels = sorted({
                        (kb_root / r).relative_to(kb_root / dom).as_posix() for r in batch
                    } | {e.source_file for e in entries})
                    for rel in del_rels:
                        client.delete(
                            collection_name=collection,
                            points_selector=FilterSelector(filter=Filter(must=[
                                FieldCondition(key="source_file", match=MatchValue(value=rel)),
                            ])),
                        )
                    if chunks:
                        asyncio.run(ing.embed_and_upsert(chunks, collection, client=client))
                    total_chunks += len(chunks)
                    _log(f"  [{dom}] {min(start + len(batch), len(items))}/{len(items)} "
                         f"files={len(batch)} chunks={len(chunks)}")
                except Exception as exc:
                    failed += len(batch)
                    _log(f"  [ERR] {dom} batch@{start}: {type(exc).__name__}: {exc}")
        finally:
            try:
                client.close()
            except Exception:
                pass
    _log(f"[DONE] domains={sorted(by_domain)} chunks={total_chunks} failed={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

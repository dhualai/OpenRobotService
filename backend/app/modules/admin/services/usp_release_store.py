"""Database-backed USP Release drafts and published Markdown."""

from datetime import datetime, timezone
from pathlib import PurePosixPath
from uuid import uuid4

from fastapi import HTTPException

from app.modules.admin.services.usp_release_content import (
    MAX_CONTENT_BYTES, PUBLIC_NOTICE, digest, locked_row, public_version_id,
)

from app.modules.admin.services.usp_release_features import publish_catalog_changes, release_bullets


def utc_timestamp():
    return datetime.now(timezone.utc).isoformat()


def published_release(meta):
    published = meta.get("release_state") or {}
    return published if not published.get("sync_pending") else {}


def release_view(row, *, can_edit=False, db=None):
    meta = row.version_meta or {}
    published = published_release(meta)
    reference = meta.get("release") or {}
    path = reference.get("path")
    if path:
        relative = PurePosixPath(path)
        parts = tuple(part.casefold() for part in relative.parts)
        if (len(parts) < 5 or parts[0] not in {"team", "团队知识"} or parts[1] != "usp"
                or parts[2] not in {"release_notes", "版本升级须知"} or parts[3] != "版本历史"
                or any(part.startswith(".") for part in parts[4:]) or relative.suffix.lower() != ".md"
                or "\\" in path or ":" in path):
            raise HTTPException(400, "版本 Release 引用无效，请核对历史导入")
    result = {
        **reference,
        "version_id": public_version_id(row),
        "content": published.get("content"),
        "tip": published.get("tip", ""),
        "updated_at": published.get("updated_at"),
        "updated_by": published.get("updated_by"),
        "updated_by_name": published.get("updated_by_name"),
        "published_at": published.get("published_at"),
        "can_edit": can_edit,
        "public_notice": PUBLIC_NOTICE,
    }
    if can_edit:
        draft = meta.get("release_draft") or {}
        if not draft and (meta.get("release_state") or {}).get("sync_pending"):
            draft = meta["release_state"]
        customer = meta.get("customer_release_state") or {}
        customer_draft = meta.get("customer_release_draft") or {}
        handoff = meta.get("release_handoff") or {}
        previous = meta.get("previous_release_drafts")
        if previous:
            result["previous_drafts"] = {
                "content": (previous.get("release_draft") or {}).get("content", ""),
                "customer_content": (previous.get("customer_release_draft") or {}).get("content", ""),
            }
        # 打回重进可能仍然使用同一份草稿。旧编辑器不能完成新一轮交接。
        handoff_key = f"|{handoff['id']}" if handoff.get("id") else ""
        if meta.get("evolution_enabled"):
            handoff_key += f"|{meta['analysis_id']}|{meta['analysis_revision']}"
            if db is not None:
                from app.modules.admin.services.usp_release_review import view
                result["evolution"] = view(db, meta)
        if meta.get("draft_attributions"):
            from app.modules.admin.services.usp_release_inputs import digest as input_digest
            handoff_key += "|" + input_digest(meta["draft_attributions"])
        # 卡片发送后交付仍可能变化。保留两份人工草稿，只让旧编辑器失效。
        if (db is not None and not meta.get("delivery_scope_id")
                and meta.get("release_snapshot") and handoff.get("task_id")):
            from app.modules.admin.services.usp_release_generation import delivery_snapshot
            current = delivery_snapshot(db, row, int(handoff["task_id"]))
            if current != meta["release_snapshot"]:
                handoff_key += f"|{current}"
        result.update(
            customer_content=customer.get("content"),
            customer_published_at=customer.get("published_at"),
            customer_draft_content=customer_draft.get("content"),
            draft_supported=True,
            draft_content=draft.get("content"),
            draft_tip=draft.get("tip"),
            change_records=(draft if "content" in draft else published).get("change_records", []),
            feature_changes=(draft if "content" in draft else published).get("feature_changes", []),
            review_items=draft.get("review_items") or (meta.get("release_generation") or {}).get("review_items", []),
            generation_status=(meta.get("release_generation") or {}).get("status"),
            revision=digest(f"{row.version_id}|{published.get('head', '')}|{draft.get('head', '')}|{customer.get('head', '')}|{customer_draft.get('head', '')}{handoff_key}"),
        )
    return result


def draft_record(content, tip, actor, *, source, task_ids=(), feature_changes=(), trusted_task_ids=(), change_records=(), review_items=()):
    record = {
        "head": uuid4().hex,
        "content": content,
        "tip": tip,
        "source": source,
        "task_ids": list(task_ids),
        "updated_at": utc_timestamp(),
        "updated_by": actor.get("id") or actor.get("username"),
        "updated_by_name": actor.get("name") or actor.get("username"),
    }
    if review_items:
        record["review_items"] = list(review_items)
    if change_records:
        record["change_records"] = list(change_records)
    if feature_changes:
        record["feature_changes"] = list(feature_changes)
    if trusted_task_ids:
        record["trusted_task_ids"] = list(trusted_task_ids)
    return record


# 保留最近 20 次发布前的正文，不复制工单、生成依据或其他版本元数据。
HISTORY_LIMIT = 20


def publication_snapshot(meta):
    dev = published_release(meta)
    customer = meta.get("customer_release_state") or {}
    last = max((dev, customer), key=lambda item: item.get("published_at") or "")
    if not last.get("published_at") or not last.get("head"):
        return None
    return {
        "id": last["head"], "updated_at": last["published_at"], "source": "usp_editor",
        "updated_by": last.get("updated_by"), "updated_by_name": last.get("updated_by_name"),
        "content": dev.get("content") or "", "tip": dev.get("tip") or "",
        "customer_content": customer.get("content") or "",
    }


def publication_history(db, row, root, *, before, limit, can_edit):
    from app.modules.admin.services.usp_release_content import release_history

    meta = row.version_meta or {}
    current = publication_snapshot(meta)
    if meta.get("evolution_enabled") and meta.get("publication_seq"):
        # Database publications are permanent. Only legacy entries use the bounded JSON history.
        from sqlalchemy import select
        from app.models.usp_release import Publication
        current = None
        stmt = select(Publication).where(Publication.version_key == meta["version_key"])
        cursor = db.get(Publication, before) if before else None
        if cursor and cursor.version_key != meta["version_key"]:
            raise HTTPException(404, "未找到本版本的发布记录")
        if not before or cursor:
            if cursor:
                stmt = stmt.where(Publication.seq <= cursor.seq)
            rows = list(db.scalars(stmt.order_by(Publication.seq.desc()).limit(limit + 1)))
            page = [{"id": r.publication_id, "source": "usp_editor",
                     "updated_by": r.published_by, "updated_at": r.published_at.isoformat() + "Z",
                     "content": r.editions["development"], "tip": r.editions["tip"],
                     **({"customer_content": r.editions["customer"]} if can_edit else {})}
                    for r in rows[:limit]]
            older = meta.get("release_publications") or []
            next_id = (rows[limit].publication_id if len(rows) > limit else
                       older[0]["id"] if older else (meta.get("release_state") or {}).get("history_head"))
            return {"items": page, "next_before": next_id}
    records = ([current] if current else []) + list(meta.get("release_publications") or [])
    if before is not None:
        start = next((i for i, item in enumerate(records) if item["id"] == before), None)
        if start is None:
            return release_history(db, row, root, before=before, limit=limit, read_only=True)
        records = records[start:]
    items = [dict(item) for item in records[:limit]]
    for item in items:
        if not can_edit:
            item.pop("customer_content", None)
    if len(records) > limit:
        return {"items": items, "next_before": records[limit]["id"]}
    state = meta.get("release_state") or {}
    legacy = state.get("history_head") if state.get("published_at") else state.get("head")
    if items:
        # 旧知识库单独翻页，历史文件不可用也不影响读取数据库中的发布记录。
        return {"items": items, "next_before": legacy}
    return release_history(db, row, root, limit=limit, read_only=True)


def save_draft(db, row, actor, content, tip, revision, *, publish=False, feature_changes=None,
               customer_content=None, publish_customer=False, change_records=None, commit=True, completing_task=False):
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES or len(tip) > 10000:
        raise HTTPException(422, "Release 不超过 128 KiB，版本 tip 不超过 10000 字")
    if publish and not content.strip():
        raise HTTPException(422, "发布前请填写 Release 正文")
    row = locked_row(db, row)
    if release_view(row, can_edit=True, db=db)["revision"] != revision:
        raise HTTPException(409, "Release 或交付内容已更新，请载入最新版本后核对")
    meta = dict(row.version_meta or {})
    previous = published_release(meta)
    evolving = meta.get("evolution_enabled")
    if evolving and not publish:
        # Even an explicitly emptied draft is protected from late generation results.
        meta["manual_editions"] = {"development": True, "customer": customer_content is not None
                                   or (meta.get("manual_editions") or {}).get("customer", False)}
    if evolving and publish != publish_customer:
        raise HTTPException(422, "研发版和客户版必须一起发布")
    # A paired request confirms a complete snapshot. Only changed editions get new heads.
    prior_customer = meta.get("customer_release_state") or {}
    updating = (publish and publish_customer and not completing_task
                and previous.get("published_at") and prior_customer.get("published_at"))
    write_dev = not updating or (content, tip) != (previous.get("content"), previous.get("tip", ""))
    write_customer = not updating or (customer_content or "").strip() != prior_customer.get("content")
    if updating and not write_dev and not write_customer:
        raise HTTPException(409, "已是最新版本，无需重复发布")
    if publish or publish_customer:
        snapshot = publication_snapshot(meta)
        if snapshot and not previous.get("publication_id"):
            meta["release_publications"] = [snapshot, *meta.get("release_publications", [])][:HISTORY_LIMIT]
    if publish_customer and not (customer_content or "").strip():
        raise HTTPException(422, "发布前请填写客户版发布说明")
    if customer_content is not None:
        if len(customer_content.encode("utf-8")) > MAX_CONTENT_BYTES:
            raise HTTPException(422, "客户版发布说明不能超过 128 KiB")
        customer = {"head": uuid4().hex, "content": customer_content.strip(),
                    "updated_by": actor.get("id") or actor.get("username")}
        if publish_customer:
            if not publish and not previous.get("content"):
                raise HTTPException(422, "请先发布研发版或同时发布两版")
            if write_customer:
                meta["customer_release_state"] = {**customer, "source": "usp_editor", "published_at": utc_timestamp()}
            meta.pop("customer_release_draft", None)
            if not publish:
                # 单独发布客户版不触碰研发草稿、功能表及生成任务。
                row.version_meta = meta
                if commit:
                    db.commit()
                return release_view(row, can_edit=True)
        elif customer_content.strip() != (meta.get("customer_release_state") or {}).get("content", ""):
            meta["customer_release_draft"] = customer
        else:
            meta.pop("customer_release_draft", None)
    draft = meta.get("release_draft") or previous
    suggestions = draft.get("feature_changes", []) if feature_changes is None else feature_changes
    trusted = draft.get("trusted_task_ids", ())
    bullets = release_bullets(content)
    suggestions = [change for change in suggestions if change["bullet"] in bullets]
    task_ids = dict.fromkeys([*draft.get("task_ids", ()), *(task_id for change in suggestions for task_id in change["task_ids"])])
    record = draft_record(content, tip, actor, source="usp_editor", task_ids=task_ids,
                          feature_changes=suggestions, trusted_task_ids=trusted, review_items=draft.get("review_items", ()),
                          change_records=draft.get("change_records", ()) if change_records is None else change_records)
    if evolving:
        record["task_ids"] = list(draft.get("task_ids", []))
        record["item_text"] = draft.get("item_text", {})
        record.pop("feature_changes", None)
        record.pop("trusted_task_ids", None)
    if publish:
        if not write_dev:
            # Keep attribution evidence, author and timestamp of the official development edition.
            record = dict(previous)
        if evolving:
            from app.modules.admin.services import usp_release_review
            usp_release_review.publish(db, row, meta, record, customer_content.strip(), actor, revision)
            catalog_changes = []
        elif write_dev:
            catalog_changes = publish_catalog_changes(db, row, content, suggestions, previous.get("catalog_changes", []), actor, set(trusted))
        else:
            catalog_changes = []
        if catalog_changes:
            record["catalog_changes"] = catalog_changes
            resolved = {tuple(change["task_ids"]): change for change in catalog_changes}
            record["feature_changes"] = [
                {**change, "feature_id": resolved[key]["feature_id"], "change_type": resolved[key]["change_type"]}
                if (key := tuple(sorted(set(change["task_ids"])))) in resolved else change
                for change in suggestions
            ]
        previous_state = meta.get("release_state") or {}
        history_head = previous_state.get("history_head") if previous_state.get("published_at") else previous_state.get("head")
        if write_dev:
            meta["release_state"] = {**record, "published_at": record["updated_at"], "history_head": history_head}
        meta.pop("release_draft", None)
        meta.pop("previous_release_drafts", None)
    else:
        meta["release_draft"] = record
    generation = meta.get("release_generation")
    if generation and generation.get("status") != "completed" and publish:
        meta["release_generation"] = {"task_id": generation["task_id"], "status": "superseded"}
    if publish or publish_customer:
        meta["configuration_locked"] = True
    row.version_meta = meta
    if commit:
        db.commit()
    return release_view(row, can_edit=True)

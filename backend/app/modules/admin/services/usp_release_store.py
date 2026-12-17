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


def release_view(row, *, can_edit=False):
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
        result.update(
            draft_supported=True,
            draft_content=draft.get("content"),
            draft_tip=draft.get("tip"),
            feature_changes=(draft if "content" in draft else published).get("feature_changes", []),
            generation_status=(meta.get("release_generation") or {}).get("status"),
            revision=digest(f"{row.version_id}|{published.get('head', '')}|{draft.get('head', '')}"),
        )
    return result


def draft_record(content, tip, actor, *, source, task_ids=(), feature_changes=(), trusted_task_ids=()):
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
    if feature_changes:
        record["feature_changes"] = list(feature_changes)
    if trusted_task_ids:
        record["trusted_task_ids"] = list(trusted_task_ids)
    return record


def save_draft(db, row, actor, content, tip, revision, *, publish=False, feature_changes=None):
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES or len(tip) > 10000:
        raise HTTPException(422, "Release 不超过 128 KiB，版本 tip 不超过 10000 字")
    if publish and not content.strip():
        raise HTTPException(422, "发布前请填写 Release 正文")
    row = locked_row(db, row)
    if release_view(row, can_edit=True)["revision"] != revision:
        raise HTTPException(409, "Release 已更新，请载入最新版本后核对")
    meta = dict(row.version_meta or {})
    previous = published_release(meta)
    draft = meta.get("release_draft") or previous
    suggestions = draft.get("feature_changes", []) if feature_changes is None else feature_changes
    trusted = draft.get("trusted_task_ids", ())
    bullets = release_bullets(content)
    suggestions = [change for change in suggestions if change["bullet"] in bullets]
    task_ids = dict.fromkeys([*draft.get("task_ids", ()), *(task_id for change in suggestions for task_id in change["task_ids"])])
    record = draft_record(content, tip, actor, source="usp_editor", task_ids=task_ids,
                          feature_changes=suggestions, trusted_task_ids=trusted)
    if publish:
        catalog_changes = publish_catalog_changes(db, row, content, suggestions, previous.get("catalog_changes", []), actor, set(trusted))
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
        meta["release_state"] = {**record, "published_at": record["updated_at"], "history_head": history_head}
        meta.pop("release_draft", None)
    else:
        meta["release_draft"] = record
    generation = meta.get("release_generation")
    if generation and generation.get("status") != "completed":
        meta["release_generation"] = {"task_id": generation["task_id"], "status": "superseded"}
    row.version_meta = {**meta, "configuration_locked": True}
    db.commit()
    return release_view(row, can_edit=True)

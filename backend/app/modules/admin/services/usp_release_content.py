import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.modules.admin.services.usp_version_releases import discover_releases, find_manual_release, release_directory, release_file
from app.modules.admin.services.usp_version_schedule import canonical_id, local_time, utcnow
from app.modules.admin.services.product_versions import display_version_id, version_product


PUBLIC_NOTICE = "Release 将公开，请勿包含敏感信息"
MAX_CONTENT_BYTES = 131072
SNAPSHOT_ID = re.compile(r"^[a-f0-9]{32}$")


def digest(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest() if content is not None else None


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".usp-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def history_path(root, snapshot_id):
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise HTTPException(400, detail="无效的变更记录标识")
    root = Path(root).resolve()
    folder = root / ".usp-release-history"
    path = folder / f"{snapshot_id}.json"
    if folder.is_symlink() or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise HTTPException(400, detail="变更记录目录不安全")
    return path


def locked_row(db, row):
    model = type(row)
    current = db.scalar(select(model).where(model.version_id == row.version_id).with_for_update().execution_options(populate_existing=True))
    if current is None:
        raise HTTPException(404, detail="版本不存在或已改号，请刷新版本列表后重试")
    return current


def reference_path(root, reference):
    try:
        return release_file(root, reference.get("path", ""), product=reference.get("product", "usp"))
    except (TypeError, ValueError):
        raise HTTPException(400, detail="版本 Release 引用无效，请核对知识库关联") from None


def disk_content(root, reference):
    if not reference:
        return None
    path = reference_path(root, reference)
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > MAX_CONTENT_BYTES:
        raise HTTPException(400, detail="Release 文件无效或超过 128 KiB")
    try:
        return path.read_bytes().decode("utf-8-sig")
    except UnicodeError:
        raise HTTPException(400, detail="Release 需要使用 UTF-8 编码") from None


def state_of(row):
    return dict((row.version_meta or {}).get("release_state") or {})


def public_version_id(row):
    return display_version_id(row.version_id) if version_product(row.version_id) == "ors" else canonical_id(row.version_id)


def validate_reference(row, root):
    reference = (row.version_meta or {}).get("release")
    if reference:
        if reference.get("product", "usp") != version_product(row.version_id):
            raise HTTPException(400, detail="Release 不能跨产品关联")
        reference_path(root, reference)


def associate_manual_release(row, root):
    if version_product(row.version_id) != "ors" or (row.version_meta or {}).get("release"):
        return
    try:
        references = {}
        for version_id in [public_version_id(row), *(row.version_meta or {}).get("previous_ids", [])]:
            reference = find_manual_release(root, version_id)
            if reference:
                references[reference["path"]] = reference
        if len(references) > 1:
            raise ValueError("ORS 版本与历史旧号匹配多份 Release，请先核对知识库版本历史")
        reference = next(iter(references.values()), None)
    except ValueError as error:
        raise HTTPException(409, detail=str(error)) from None
    if reference:
        row.version_meta = {**(row.version_meta or {}), "release": reference}
        return True


def attach_state(row, state):
    row.version_meta = {**(row.version_meta or {}), "release_state": state, "configuration_locked": True}


def append_snapshot(db, row, root, content, tip, actor, source, *, pending=False, baseline_hash=None):
    previous = state_of(row)
    snapshot_id = uuid4().hex
    event = {
        "id": snapshot_id, "parent_id": previous.get("head"), "version_id": public_version_id(row), "product": version_product(row.version_id),
        "content": content, "tip": tip, "source": source,
        "updated_at": local_time(utcnow()).isoformat(),
        "updated_by": actor.get("id") or actor.get("username"),
        "updated_by_name": actor.get("name") or actor.get("username") or "外部修改（人员未知）",
    }
    atomic_write(history_path(root, snapshot_id), json.dumps(event, ensure_ascii=False))
    if actor.get("id") or actor.get("username"):
        row.updated_by = actor.get("id") or actor["username"]
    state = {**event, "head": snapshot_id, "sync_pending": pending, "file_hash": baseline_hash if pending else digest(content)}
    attach_state(row, state)
    db.commit()
    return state


def ensure_reference(row, root):
    associate_manual_release(row, root)
    validate_reference(row, root)
    meta = dict(row.version_meta or {})
    reference = meta.get("release")
    if reference:
        reference_path(root, reference)
        return reference
    product = version_product(row.version_id)
    version_id = public_version_id(row)
    for record in discover_releases(root) if product == "usp" else []:
        if record.version_id == version_id:
            meta["release"] = record.reference()
            row.version_meta = meta
            return meta["release"]
    if product == "usp" and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version_id):
        raise HTTPException(400, detail="请先将版本号规范为年.月.周，再创建 Release")
    folder = release_directory(root, product=product)
    if folder is None:
        raise HTTPException(409, detail=f"知识库尚未配置 {product.upper()} 版本历史目录")
    day = str(meta.get("development_start") or local_time(utcnow()).isoformat())[:10]
    title = f"{day} v{version_id} Release"
    path = folder / f"{title}.md"
    meta["release"] = {"path": path.relative_to(Path(root)).as_posix(), "date": day, "title": title, "version_id": version_id}
    if product != "usp":
        meta["release"]["product"] = product
    row.version_meta = meta
    return meta["release"]


def publish_markdown(root, reference, content, baseline_hash, recovery_id=None):
    recovery_id = recovery_id or uuid4().hex
    if not SNAPSHOT_ID.fullmatch(recovery_id):
        raise HTTPException(400, detail="Release 同步标识无效")
    path = reference_path(root, reference)
    preimage = path.parent / f".usp-preimage-{recovery_id}"
    if preimage.is_symlink():
        raise HTTPException(400, detail="Release 恢复文件不安全")
    current = disk_content(root, reference)
    if digest(current) == digest(content):
        if preimage.exists() and digest(preimage.read_bytes().decode("utf-8-sig")) == baseline_hash:
            preimage.unlink()
        return
    recovering = current is None and preimage.exists()
    if digest(current) != baseline_hash and not recovering:
        raise HTTPException(409, detail="知识库内容已变化，未覆盖外部修改，请刷新后核对")
    if preimage.exists() and current is not None:
        if digest(preimage.read_bytes().decode("utf-8-sig")) != baseline_hash:
            raise HTTPException(409, detail="Release 恢复文件包含外部修改，请联系管理员核对")
        preimage.unlink()
    candidate = path.parent / f".usp-candidate-{uuid4().hex}"
    probe = path.parent / f".usp-probe-{uuid4().hex}"
    atomic_write(candidate, content or "")
    try:
        mode_source = path if path.exists() else preimage if preimage.exists() else None
        os.chmod(candidate, stat.S_IMODE(mode_source.stat().st_mode) if mode_source else 0o644)
        os.link(candidate, probe)
        probe.unlink()
        if not recovering:
            try:
                os.replace(path, preimage)
            except FileNotFoundError:
                if baseline_hash is not None:
                    raise HTTPException(409, detail="知识库文档已被移动或删除，请刷新后核对") from None
        if preimage.exists():
            actual = preimage.read_bytes().decode("utf-8-sig")
            if digest(actual) != baseline_hash:
                raise HTTPException(409, detail="知识库内容在发布时发生修改，已保留原文，请刷新后核对")
        try:
            os.link(candidate, path)
        except FileExistsError:
            raise HTTPException(409, detail="知识库文档被并发更新，未覆盖新内容，请刷新后核对") from None
    except Exception:
        if preimage.exists():
            try:
                os.link(preimage, path)
            except OSError:
                pass
            else:
                preimage.unlink()
        raise
    else:
        if preimage.exists():
            preimage.unlink()
    finally:
        candidate.unlink(missing_ok=True)
        probe.unlink(missing_ok=True)


def flush_pending(db, row, root):
    state = state_of(row)
    if not state.get("sync_pending"):
        return None
    try:
        publish_markdown(root, row.version_meta["release"], state["content"], state.get("file_hash"), state["head"])
    except HTTPException as error:
        if error.status_code != 409:
            raise
        return "已保存的内容与知识库外部修改冲突，未自动覆盖；请核对历史记录和待同步内容后重新保存"
    except OSError:
        return "内容已保存，知识库同步暂时失败；请稍后刷新重试"
    state.update(sync_pending=False, file_hash=digest(state["content"]))
    attach_state(row, state)
    db.commit()
    return None


def make_response(row, content, warning=None):
    state = state_of(row)
    reference = (row.version_meta or {}).get("release") or {}
    revision = digest(json.dumps([canonical_id(row.version_id), reference.get("path"), state.get("head"), digest(content), state.get("tip", "")], ensure_ascii=False))
    result = {**reference, "version_id": public_version_id(row), "content": content, "tip": state.get("tip", ""), "revision": revision, "public_notice": PUBLIC_NOTICE}
    result.update({key: state.get(key) for key in ("updated_at", "updated_by", "updated_by_name")})
    if warning:
        result.update(sync_warning=warning, pending_content=state.get("content"))
    return result


def read_release(db, row, root):
    row = locked_row(db, row)
    associated = associate_manual_release(row, root)
    validate_reference(row, root)
    if associated:
        db.flush()
    warning = flush_pending(db, row, root)
    row = locked_row(db, row)
    reference = (row.version_meta or {}).get("release")
    content = disk_content(root, reference)
    state = state_of(row)
    if not warning and content != state.get("content"):
        append_snapshot(db, row, root, content, state.get("tip", ""), {}, "knowledge_base_external" if state else "knowledge_base_import")
    return make_response(row, content, warning)


def save_release(db, row, root, actor, content, tip, revision, *, source="usp"):
    if len(content.encode("utf-8")) > MAX_CONTENT_BYTES or len(tip) > 10000:
        raise HTTPException(422, detail="Release 不超过 128 KiB，版本 tip 不超过 10000 字")
    row = locked_row(db, row)
    current = read_release(db, row, root)
    row = locked_row(db, row)
    fresh = make_response(row, disk_content(root, (row.version_meta or {}).get("release")), current.get("sync_warning"))
    if fresh["revision"] != revision:
        db.rollback()
        raise HTTPException(409, detail="Release 或版本 tip 已被其他人修改，请刷新后核对；当前草稿未保存")
    if not fresh.get("sync_warning") and content == fresh["content"] and tip == fresh["tip"]:
        return fresh
    if fresh.get("sync_warning"):
        append_snapshot(db, row, root, fresh["content"], fresh["tip"], {}, "knowledge_base_external")
        row = locked_row(db, row)
    reference = ensure_reference(row, root)
    existing = disk_content(root, reference)
    if existing is not None and existing != fresh["content"]:
        db.rollback()
        raise HTTPException(409, detail="发现尚未关联的知识库 Release，请刷新版本关联后再编辑")
    append_snapshot(db, row, root, content, tip, actor, source, pending=True, baseline_hash=digest(existing))
    row = locked_row(db, row)
    warning = flush_pending(db, row, root)
    if warning:
        raise HTTPException(503, detail=warning)
    return make_response(row, content)


def release_history(db, row, root, *, limit=20, before=None, read_only=False):
    if not read_only:
        read_release(db, row, root)
    state = state_of(row)
    head = state.get("history_head") if state.get("published_at") else state.get("head")
    if before is not None:
        history_path(root, before)
    items = []
    cursor = head
    found = before is None
    visited = set()
    while cursor:
        if cursor in visited:
            raise HTTPException(409, detail="变更记录链异常，请联系管理员")
        visited.add(cursor)
        try:
            event = json.loads(history_path(root, cursor).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HTTPException(503, detail="变更记录不可用，请检查知识库历史快照备份") from None
        if event.get("product", "usp") != version_product(row.version_id):
            raise HTTPException(409, detail="变更记录不能跨产品关联")
        if found:
            items.append(event)
            if len(items) >= min(max(limit, 1), 100):
                return {"items": items, "next_before": event.get("parent_id")}
        elif cursor == before:
            found = True
            items.append(event)
            if len(items) >= min(max(limit, 1), 100):
                return {"items": items, "next_before": event.get("parent_id")}
        cursor = event.get("parent_id")
    if not found:
        raise HTTPException(400, detail="变更记录不属于当前版本")
    return {"items": items, "next_before": None}

"""主动讨论专用的 Backend 内部接口。网络错误不能回退到直连业务库。"""
import httpx

from ai.config import get_ai_config


async def request(task_id: int | None, *, after=0, **change):
    cfg = get_ai_config()
    if not cfg.backend_base_url or not cfg.internal_api_key:
        raise RuntimeError("主动回复缺少 Backend 内部接口配置")
    path = f"{int(task_id)}/internal/proactive" if task_id is not None else f"internal/proactive/due?after={after}"
    url = f"{cfg.backend_base_url.rstrip('/')}/api/tasks/{path}"
    async with httpx.AsyncClient(timeout=10, headers={"X-API-Key": cfg.internal_api_key}) as client:
        response = await client.post(url, json=change) if change else await client.get(url)
        if not change and response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()


async def load_snapshot(task_id):
    return await request(task_id)


async def due_tasks(after):
    return await request(None, after=after)


async def retry_task(task_id, token, *, anchor, reason):
    return await request(task_id, operation="retry", token=token, anchor=anchor, reason=reason)


async def claim_task(task_id, *, expected_checked, token, revision=""):
    return (await request(task_id, operation="claim", revision=revision, expected_checked=expected_checked, token=token))["ok"]


async def checkpoint_skip(task_id, *, expected_checked, anchor_id, reason, revision=""):
    return await request(task_id, operation="checkpoint", revision=revision, expected_checked=expected_checked,
                         anchor=anchor_id, reason=reason)


async def finish_task(task_id, token, *, advance_to, reason, action="skip"):
    return await request(task_id, operation="finish", token=token, anchor=advance_to, reason=reason, action=action)


async def renew_claim(task_id, token):
    return (await request(task_id, operation="renew", token=token))["ok"]


async def release_claim(task_id, token):
    return await request(task_id, operation="release", token=token)


async def publish_comment(task_id, content, *, token, anchor, decision):
    result = await request(task_id, operation="publish", token=token, anchor=anchor, content=content,
                           action=decision["action"], reason=decision["reason"], query=decision["query"])
    return result.get("comment_id") if result["ok"] else None


def task_context(snapshot):
    from ..schemas import TaskContext

    task = dict(snapshot["task"])
    changed = set(snapshot.get("pending_ids") or [])
    rows = sorted(snapshot["comments"], key=lambda row: row["id"] not in changed)
    attachments = [item for row in rows for item in row.get("attachments") or []]
    attachments.extend(task.pop("attachments", None) or [])
    files = []
    for item in attachments:
        if isinstance(item, str) and item:
            item = dict(path=item, object_path=item, filename=item.rsplit("/", 1)[-1])
        if isinstance(item, dict):
            files.append(item)
    return TaskContext(task_id=str(task.pop("id")), attachments=files,
                       ai_summary=snapshot["metadata"].get("ai_summary") or "", **task)

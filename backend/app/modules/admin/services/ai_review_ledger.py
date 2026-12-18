"""AI 检视台账：PR 评论处置标记回写。

标记格式与 `.github/ai-review/scripts/verdict.py` / `ai_review_common.py` 保持一致：
  意见行尾追加 ` ✅ **采纳**（@user MM-DD）`
  或 ` ❌ **不予采纳**：原因（@user MM-DD）`
重复判定会先剥离旧标记再追加。安全约束：token 只走 settings/请求头，不落日志。
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

import httpx

from app.core.config import settings

GITHUB_API = "https://api.github.com"
ADOPT_MARK = "✅ **采纳**"
REJECT_MARK = "❌ **不予采纳**"
MARK_START_RE = re.compile(r"\s*(?:✅ \*\*采纳\*\*|❌ \*\*不予采纳\*\*：)")
ITEM_LINE_RE = re.compile(r"^- (?:📍 )?`([^`]+)`：")
ITEM_LINE_FULL_RE = re.compile(r"^- (?:📍 )?`([^`]+)`：(.+)$")
TZ_CN = timezone(timedelta(hours=8))


def strip_verdict_marks(text: str) -> str:
    """剥离行尾处置标记区（从第一个标记起点截断）。"""
    m = MARK_START_RE.search(text)
    return text[:m.start()].rstrip() if m else text.rstrip()


def item_line_indices(body: str) -> list[int]:
    return [i for i, ln in enumerate(body.split("\n"))
            if ITEM_LINE_RE.match(ln.strip())]


def build_tail(verdict: str, reason: Optional[str], by: str,
               date_cn: Optional[str] = None) -> str:
    date = date_cn or datetime.now(TZ_CN).strftime("%m-%d")
    if verdict == "adopt":
        return " ✅ **采纳**（@%s %s）" % (by, date)
    r = (reason or "").strip().replace("\r", " ").replace("\n", " ")
    return " ❌ **不予采纳**：%s（@%s %s）" % (r, by, date)


def _line_matches(line: str, location: str, desc: str) -> bool:
    m = ITEM_LINE_FULL_RE.match(line.strip())
    if not m or m.group(1) != location:
        return False
    cand = strip_verdict_marks(m.group(2)).strip()
    want = (desc or "").strip()
    if not want:
        return True
    probe = min(len(cand), len(want), 80)
    return cand[:probe] == want[:probe]


def apply_verdict_to_body(body: str, item_index: int, location: str, desc: str,
                          verdict: str, reason: Optional[str], by: str,
                          date_cn: Optional[str] = None) -> str:
    """给指定意见行打标返回新评论体；条目已变化时抛 ValueError。"""
    if verdict not in ("adopt", "reject"):
        raise ValueError("非法判定值")
    lines = body.split("\n")
    rows = item_line_indices(body)
    if not rows:
        raise ValueError("报告评论中未解析到意见条目")

    pos = None
    if 1 <= item_index <= len(rows):
        cand = rows[item_index - 1]
        if _line_matches(lines[cand], location, desc):
            pos = cand
    if pos is None:
        hits = [i for i in rows if _line_matches(lines[i], location, desc)]
        if len(hits) == 1:
            pos = hits[0]
        elif not hits:
            raise ValueError("报告评论已更新或条目已变化，请先重新同步台账")
        else:
            raise ValueError("报告评论中匹配到多条相同意见，请刷新后重试")
    new_line = strip_verdict_marks(lines[pos]) + build_tail(
        verdict, reason, by, date_cn)
    lines[pos] = new_line
    return "\n".join(lines)


def _repo() -> str:
    return (settings.AI_REVIEW_GITHUB_REPO or "dhualai/OpenRobotService").strip()


def _token() -> str:
    return (settings.AI_REVIEW_GITHUB_TOKEN or "").strip()


async def _gh_request(method: str, path: str, token: str,
                      payload: Optional[dict] = None) -> Tuple[int, Any]:
    url = f"{GITHUB_API}/repos/{_repo()}/{path.lstrip('/')}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.request(method, url, headers=headers, json=payload)
            status = resp.status_code
            try:
                data = resp.json() if resp.content else {}
            except ValueError:
                data = resp.text[:500]
            return status, data
    except httpx.HTTPError as exc:
        # 不把 token 写进错误信息
        return 599, str(exc)


async def write_verdict_comment(comment_id: int, item_index: int,
                                location: str, desc: str, verdict: str,
                                reason: Optional[str], by: str
                                ) -> Tuple[bool, int, Any]:
    """读取 PR 评论 → 打标 → 回写 GitHub，返回 (ok, http_status, detail)。"""
    token = _token()
    if not token:
        return False, 503, "未配置 AI_REVIEW_GITHUB_TOKEN，无法回写 PR 评论"
    status, data = await _gh_request(
        "GET", f"issues/comments/{int(comment_id)}", token)
    if status != 200 or not isinstance(data, dict):
        return False, 502, f"读取 PR 评论失败（HTTP {status}）"
    try:
        new_body = apply_verdict_to_body(
            data.get("body") or "", item_index, location, desc,
            verdict, reason, by)
    except ValueError as exc:
        return False, 409, str(exc)
    status, data = await _gh_request(
        "PATCH", f"issues/comments/{int(comment_id)}", token,
        payload={"body": new_body})
    if status not in (200, 201):
        return False, 502, f"回写 PR 评论失败（HTTP {status}）"
    return True, status, data

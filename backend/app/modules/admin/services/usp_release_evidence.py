"""Read-only enrichment of approved USP delivery sources. No additional model calls."""
import re
from collections import defaultdict
from datetime import date

from sqlalchemy import inspect, select

from app.models.usp_release_workbench import UspReleaseSourceItem as Archive
from app.models.usp_version import UspVersionSettings
from app.modules.admin.services.usp_feature_catalog import _pairs
from app.modules.admin.services.usp_release_documents import read_pages



def archive_sources(db, version, tasks, clean):
    """One-off ZenTao replay. Never reuse a ZenTao number as an ORS task ID."""
    row = db.get(UspVersionSettings, version)
    meta = (row.version_meta or {}) if row else {}
    start = _day(meta.get("development_start"))
    end = _day((meta.get("release") or {}).get("date"))
    by_parent = defaultdict(dict)
    for t in tasks:
        finished = _day(t.get("finished_date"))
        if not (t.get("task_status") == "done" and t.get("task_type") in {"devel", "test"}
                and start and end and finished and start <= finished <= end):
            continue
        key = ("bug", str(t["from_bug_id"])) if t.get("from_bug_id") else ("requirement", str(t.get("story_id")))
        number = str(t.get("task_id"))
        title = clean(t.get("task_title") or "")
        if number.isdecimal() and title:
            by_parent[key][number] = (t["task_type"], title[:220])

    statuses = {"requirement": {"已发布", "测试通过"}, "bug": {"已修复"}}
    sources = []
    seen = set()
    rows = db.scalars(select(Archive).where(
        Archive.product.in_(["USP", "usp"]), Archive.source_system == "zentao",
        Archive.version_id == version,
    ).order_by(Archive.source_type.desc(), Archive.platform_name, Archive.id))
    for item in rows:
        key = (item.source_type, item.source_id)
        if item.source_status not in statuses.get(item.source_type, ()) or key in seen:
            continue
        seen.add(key)
        title = clean(item.source_title)
        if item.db_adapter in {"达梦", "PG", "PostgreSQL"}:
            title += f"（{item.db_adapter}）"
        sources.append(dict(id=str(len(sources) + 1), _archive_id=item.source_id,
                            title=title, description="", type=item.source_type,
                            status=item.source_status, platform=clean(item.platform_name),
                            _tasks=by_parent[key] if _day(item.release_date) == end else {}))
    return sources


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


async def linked_documents(db, row, *, authorization=None, job_token=None):
    if not row:
        return []
    docs = [(f"technical/{d['id']}", d.get("revision", ""), d.get("title", ""), d.get("content", ""))
            for d in (row.version_meta or {}).get("managed_documents") or []
            if d.get("kind") == "technical" and d.get("id")]
    docs.extend(await read_pages(db, row, authorization=authorization, job_token=job_token))
    return docs


def _passages(documents, clean):
    for key, revision, title, body in documents:
        if not isinstance(body, str) or not isinstance(title, str):
            continue
        # Drop code blocks, HTML, embedded assets and links before selecting prose.
        body = re.sub(r"(?ms)^\s*(?:```|~~~).*?(?:^\s*(?:```|~~~)|\Z)", "", body[:65536])
        for line in body.splitlines()[:500]:
            line = line.strip()
            if len(line) < 8 or "<" in line or "](" in line or line.startswith("#"):
                continue
            excerpt = clean(line)[:260]
            if "[REDACTED]" not in excerpt:
                yield key, revision, clean(title)[:90], excerpt, _pairs(excerpt), _pairs(title or "")


async def enrich(db, version, sources, context, features, clean, *, authorization=None, job_token=None):
    """Attach short excerpts to individual sources. Full documents stay out of model input."""
    passages = []
    if inspect(db.connection()).has_table(UspVersionSettings.__tablename__):
        row = db.get(UspVersionSettings, version)
        docs = await linked_documents(db, row, authorization=authorization, job_token=job_token)
        passages = list(_passages(docs, clean))
    names = {f["feature_id"]: f["name"] for f in features}
    evidence = {}
    for s in sources:
        items = []
        if s.get("_resolution"):
            items.append({"ref": "resolution/" + s["id"], "kind": "resolution", "text": s["_resolution"]})
        if s.get("_approved"):
            items.append({"ref": "approved/" + s["id"], "kind": "approved", "text": s["_approved"]})
        for number, (kind, text) in s.get("_tasks", {}).items():
            items.append({"ref": f"zentao/{number}", "kind": kind, "text": clean(text)[:220]})
        if passages:
            link = context.get("by_source", {}).get(s["id"], {})
            labels = [names.get(fid, "") for fid in link.get("direct", [])]
            terms = _pairs(" ".join([s["title"], *labels, *(v["text"] for v in items if v["kind"] == "devel")]))
            best = sorted(passages, key=lambda p: (len(terms & p[4]) + len(terms & p[5])) /
                          max(1, len(p[4])) ** .5, reverse=True)
            for key, revision, title, excerpt, pairs, heading in best[:2]:
                if len(terms & pairs) >= 2 and len(terms & (pairs | heading)) >= 3:
                    items.append({"ref": key, "revision": revision, "kind": "background",
                                  "title": title, "text": excerpt})
        if items:
            evidence[s["id"]] = items
    if evidence:
        context["evidence"] = evidence

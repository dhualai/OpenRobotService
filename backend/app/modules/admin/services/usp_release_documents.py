"""Resolve USP release links in the shared DB. Plaintext is obtained only from doc-service."""
import asyncio
import logging
from urllib.parse import urlsplit

import httpx
from sqlalchemy import bindparam, inspect, text

from app.core.config import settings
from app.modules.admin.services.usp_version_schedule import canonical_id

logger = logging.getLogger(__name__)


def references(db, row):
    """Only select IDs, revision hashes and lifecycle metadata, never encrypted content."""
    meta = row.version_meta or {}
    requirements = set(row.document_ids or ())
    modules = set()
    for link in (meta.get("topology_document_links") or {}).get("technical", []):
        if isinstance(link, dict) and isinstance(link.get("id"), str):
            if link.get("type") == "requirement":
                requirements.add(link["id"])
            elif link.get("type") == "module":
                modules.add(link["id"])

    tables = inspect(db.connection())
    available = lambda *names: all(tables.has_table(name) for name in names)
    pins = {}
    version = canonical_id(row.version_id)
    if available("kb_product_releases", "kb_release_covers"):
        for mid, ver in db.execute(text("""
            SELECT c.module_id, c.module_version FROM kb_product_releases r
            JOIN kb_release_covers c ON r.id=c.release_id
            WHERE r.product='usp' AND r.semver IN (:version,:prefixed)
        """), {"version": version, "prefixed": "v" + version}):
            if pins.setdefault(mid, ver) != ver:
                pins[mid] = None

    refs = []
    if requirements and available("kb_requirements", "kb_requirement_docs"):
        found = db.execute(text("""
            SELECT r.id, d.content_hash FROM kb_requirements r
            JOIN kb_requirement_docs d ON d.requirement_id=r.id
            WHERE r.product='usp' AND r.status='done' AND r.id IN :ids ORDER BY r.id
        """).bindparams(bindparam("ids", expanding=True)), {"ids": sorted(requirements)})
        refs.extend(dict(kind="requirement", id=k, revision=h, version="") for k, h in found)
        if refs and available("kb_requirement_feature_links"):
            modules.update(db.scalars(text("""
                SELECT feature_id FROM kb_requirement_feature_links
                WHERE product='usp' AND requirement_id IN :ids
            """).bindparams(bindparam("ids", expanding=True)), {"ids": [r["id"] for r in refs]}))

    ids = modules | pins.keys()
    if ids and available("kb_modules", "kb_module_versions", "kb_documents"):
        rows = db.execute(text("""
            SELECT m.id, m.current_version, v.semver, d.content_hash FROM kb_modules m
            JOIN kb_module_versions v ON v.product=m.product AND v.module_id=m.id
            JOIN kb_documents d ON d.product=m.product AND d.module_id=m.id AND d.version=v.semver
            WHERE m.product='usp' AND m.kind='feature' AND v.lifecycle_band='done'
              AND m.id IN :ids ORDER BY m.id, v.semver
        """).bindparams(bindparam("ids", expanding=True)), {"ids": sorted(ids)})
        for key, current, ver, digest in rows:
            # Never substitute a newer document for a pinned revision.
            if ver == pins.get(key, current):
                refs.append(dict(kind="module", id=key, version=ver, revision=digest))
    return [r for r in refs if r["revision"] and r["id"] not in {".", ".."}]


def _trusted_base():
    url = settings.USP_RELEASE_DOC_URL.rstrip("/")
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.username or parts.query or parts.fragment:
            return None
        if parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}):
            return url
    except ValueError:
        return None


async def read_pages(db, row, *, authorization=None, job_token=None):
    url = _trusted_base()
    if not url or bool(authorization) == bool(job_token):
        return []
    if job_token:
        token = settings.USP_RELEASE_INTERNAL_TOKEN
        if not token or not token.get_secret_value().strip():
            return []
        headers = {"X-Release-Service": token.get_secret_value(), "X-Release-Job": job_token}
    elif authorization.startswith("Bearer ") and authorization[7:].strip():
        headers = {"Authorization": authorization}
    else:
        return []
    refs = references(db, row)
    if not refs:
        return []
    async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False, headers=headers) as client:
        async def fetch(batch):
            route = "internal/usp-release" if job_token else "products/usp/release-evidence"
            try:
                response = await client.post(f"{url}/api/v1/{route}", json={
                    "release": row.version_id, "documents": batch,
                })
                response.raise_for_status()
                pages = response.json()["items"]
                expected = {(r["kind"], r["id"], r["version"], r["revision"]) for r in batch}
                result = []
                for page in pages:
                    key = (page["kind"], page["id"], page["version"], page["revision"])
                    if key in expected and page.get("markdown"):
                        result.append((f"{key[0]}/{key[1]}", key[3], page["title"], page["markdown"]))
                return result
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError):
                logger.warning("USP Release 智库正文读取失败，跳过该批文档")
                return []
        try:
            batches = await asyncio.wait_for(asyncio.gather(*(
                fetch(refs[i:i+25]) for i in range(0, min(len(refs), 200), 25)
            )), 10)
        except asyncio.TimeoutError:
            logger.warning("USP Release 智库读取超时")
            return []
        return [page for batch in batches for page in batch]

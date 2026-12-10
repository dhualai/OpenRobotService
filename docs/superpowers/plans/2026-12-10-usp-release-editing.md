# USP Release Editing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement task-by-task.

**Goal:** Deliver approved Release/tip editing, reviewed AI drafts, knowledge-base synchronization, auditable history and configurable USP visibility.

**Architecture:** Keep version identity and current content/outbox in `usp_version_settings.version_meta`. Store immutable, parent-linked history snapshots under the persistent KB root, outside browsable Markdown; only committed DB heads are history roots. The associated Markdown is shared with the knowledge-base editor. Use optimistic revisions and row locks; persist intent before publishing Markdown, retry interrupted synchronization without overwriting unexpected external edits.

**Tech Stack:** FastAPI, SQLAlchemy, existing LLM client, React/TypeScript, pytest and Vitest.

**Spec:** User-approved scope in this task (2026-12-10).

## Global Constraints

- No anonymous access, audience management, new release business table, destructive DDL, production DB writes, real AI calls in tests, commit or push.
- Release warning: `Release 将公开，请勿包含敏感信息`.
- USP visibility requires active employment: nullable user override defaults to 智能规划研究院; explicit show/hide remains configurable by user administrators.
- Keep existing knowledge-base department restrictions. USP-specific read access must not grant general KB access.
- Existing historical associations, manual renames, Monday 09:00 scheduling and configuration locks remain intact.
- All tests use SQLite/temp KB and mocked LLM. All code changes use apply_patch.

## Contracts

- `require_usp_access` in `admin/api/usp_scope.py` returns authorized actor; `usp_product_visible` is nullable override, `usp_product_access` effective boolean in auth/user responses.
- GET `/usp/versions/{id}/release`: existing reference fields plus `content`, `tip`, `revision`, `can_edit`, `updated_at`, `updated_by`, `updated_by_name`, `public_notice`, optional synchronization warning.
- PUT same path: `{content, tip, revision}`; stale revision returns 409 without overwrite; returns current snapshot.
- GET same path + `/history`: `{items: [{id, parent_id, content, tip, updated_at, updated_by, updated_by_name, source}]}` (paginated via `before`, `limit`).
- GET `/usp/release-work-orders?query=`: `{items: [{id: string, title, status}]}` permission-filtered candidates.
- POST `/usp/versions/{id}/release-draft`: `{task_ids: string[]}` returns `{content, task_ids}` only; never publishes.
- GET `/usp/knowledge-release?path=` resolves an associated KB Markdown and returns the same snapshot or null; PUT `/usp/knowledge-release` takes `{path, content, revision}` and uses the same writer with source `knowledge_base`, preserving tip.

## Task 1: Visibility and user configuration

Files: identity/user schemas and user management services/API, auth store, Dashboard/router/UserManage, new `usp_scope.py`, additive nullable-column migration and focused tests.

- [x] Write failing active/default/override/inactive/API and management tests.
- [x] Run focused tests and confirm expected failures.
- [x] Add nullable Boolean override and effective policy; administrators configure override, nobody bypasses inactive status.
- [x] Expose policy to auth and enforce frontend button/route; backend USP router uses same scoped dependency.
- [x] Run relevant user/auth/UI/schema tests.

## Task 2: Version content, synchronization and history

Files: new `usp_release_content.py`, `usp.py`, schedule preservation tests, new content/API tests.

- [x] Write failing temporary-KB tests for save/read/tip, external edits, stale revisions, safe paths, authors/history and interrupted sync.
- [x] Implement immutable snapshots and DB outbox, bounded content, safe atomic writes, conflict handling and chain pagination.
- [x] Add shared USP/KB read and edit endpoints; preserve metadata through rename and schedule sync.
- [x] Verify transactional failures do not lose content or silently overwrite external changes.

## Task 3: Reviewed AI drafts

Files: new `usp_release_ai.py`, API endpoints and tests.

- [x] Test permission-filtered selection, invalid IDs, input bounds, mocked generation, failures and zero publication.
- [x] Read only allowlisted work-order fields; bound/redact prompt and explicitly treat task text as data.
- [x] Return draft Markdown through configured shared LLM client.

## Task 4: Editing UI and KB integration

Files: `api/usp.ts`, release component, `UspProduct.tsx`, `KnowledgeBase.tsx` and component/API tests.

- [x] Test editing, warning, stale-conflict retention, cancel, AI selection/draft and history.
- [x] Implement Release/tip form, author/time, history snapshots/comparison and AI candidate picker.
- [x] Pin active version while editing; integrate same editor into linked KB documents without opening unrelated knowledge.
- [x] Verify targeted frontend tests/lint/build.

## Task 5: Review and handoff

- [x] Run backend regression and affected frontend suites.
- [x] Independently review access, concurrency, paths, failure recovery and deployment compatibility; fix findings.
- [x] Document additive user column, persistent audit storage/backups, permissions, AI prerequisites and validation evidence.
- [x] Report remaining deployment actions; do not commit/push.

## Execution and Review Record

- Backend: 377 passed, one known pre-existing KB permission-registration test explicitly deselected. Expanded run reproduces its unchanged write/admin capture mismatch.
- Frontend: 181 passed across 15 files; final TypeScript/Vite staging build passed. Main entry has a pre-existing explicit-any lint error on an unchanged line; other changed TypeScript files have no lint errors (one existing unused-variable warning).
- Content/security review resolved over-broad media signatures, post-recovery lock refresh, file preimage validation/exclusive publication, and durable restart recovery tied to the committed head. Scheduler restores pending publication in an independent transaction. Final scoped review approved.
- UI/auth review resolved lost drafts after remote renames, same-username session response races and profile hydration interrupted by token rotation. Added red/green tests, final scoped review approved.
- Final deployment/backup steps and validation limitations are recorded in `docs/usp-release-editing.md`. No production database, real LLM, deployment, commit or push was performed.

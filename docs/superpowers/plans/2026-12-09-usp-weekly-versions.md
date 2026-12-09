# USP Weekly Versions Implementation Plan

> **For agentic workers:** Execute tasks in order with test-driven development and verification before completion. Do not commit or push without a new user request.

**Goal:** Persist USP history and a rolling month of planned versions, associate knowledge-base Release documents, and advance development versions at Monday 09:00 China time with manual numbering taking precedence.

**Architecture:** Extend the existing settings table with one nullable JSON field for schedule, Release references, and renamed identifiers. Reuse the backend startup/background-task lifecycle and read-only version APIs. Keep knowledge-base Markdown as the Release source and retain the existing topology integration only for topology, requirements, and legacy member compatibility.

**Tech Stack:** FastAPI, SQLAlchemy, MySQL-compatible additive schema synchronization, React, pytest, Vitest.

**Spec:** User-approved design in this task on 2026-12-09: Monday 09:00 Asia/Shanghai rollover; manual version numbers take precedence; historical and planned versions are persisted in usp_version_settings.

## Global Constraints

- Do not create a new business table, run real database operations, or rely on deployment-time Alembic execution.
- Keep existing people/document configurations and the transitional usp_version_members mirror.
- Historical Release identifiers come from document titles, not calendar renumbering or directory position.
- A release dated during a week is associated with that week's Monday 09:00 development slot.
- Future rows cover one calendar month from the active weekly slot. Repeat runs are idempotent and restart runs catch up.
- Manual renames retain their slot, Release binding, and suppressed old identifiers; automatic synchronization must not resurrect those identifiers.
- New manual versions apply to the current development slot. Renaming a future/historical version retains its original slot.
- Read APIs do not insert rows. Initialization and periodic synchronization run through the application scheduler.
- Access to knowledge-base Release content obeys the existing knowledge-base visibility rules and safe path resolution.

## Task 1: Schedule and persistence regression tests

**Files:** Create backend/tests/test_usp_version_schedule.py; extend backend/tests/test_usp_version_members.py and backend/tests/test_usp_version_migration.py.

**Interfaces:** Test pure Monday cutoff/month horizon calculations and sync_versions(session, now, kb_root), plus existing version endpoints.

- [x] Write failing tests for Sunday, Monday 08:59/09:00, cross-month/year, restart catch-up, and China timezone conversion.
- [x] Write failing tests for dated Release discovery, excluded index files, duplicate-version conflicts, path safety, historical number preservation, and persisted planned rows.
- [x] Cover repeat runs, non-overwrite of configured data, manual overrides/renames, and read-only GET behavior.
- [x] Run new tests and confirm expected failures before implementation.

## Task 2: Additive model and synchronization service

**Files:** Modify backend/app/models/usp_version.py; create backend/app/modules/admin/services/usp_version_schedule.py and backend/app/modules/admin/services/usp_version_releases.py; add a nullable-only Alembic revision.

**Interfaces:** version_meta nullable JSON; current_slot(now), next_refresh(now), sync_versions(session, now, kb_root), version_listing(session, now), and safe Release discovery/read helpers.

- [x] Implement weekly calculations, dated knowledge-base source discovery, and deterministic Release references.
- [x] Implement idempotent insert/update of actual history and planned slots, retaining manual configuration and aliases.
- [x] Verify only nullable columns are needed by the existing schema gate; downgrade preserves data.
- [x] Run the schedule, API, and migration tests.

## Task 3: API and application lifecycle

**Files:** Modify backend/app/modules/admin/api/usp.py and backend/app/__init__.py; create backend/app/modules/admin/services/usp_version_tasks.py.

**Interfaces:** Existing GET/POST/PATCH versions endpoints gain server-calculated status and next_refresh_at; GET /usp/versions/{version_id}/release returns associated knowledge-base Markdown.

- [x] Return the active slot's version instead of the numerically greatest planned version.
- [x] Preserve schedule and Release metadata on rename, including manual override history.
- [x] Reuse startup/shutdown hooks for immediate initialization and periodic retries, with transaction rollback on failure.
- [x] Test knowledge visibility, absent/deleted files, rollback, and scheduler recovery without real database access.

## Task 4: Frontend display and rollover refresh

**Files:** Modify frontend/src/api/usp.ts, frontend/src/pages/admin/UspProduct.tsx, frontend/src/pages/admin/components/UspVersionEditor.tsx, and relevant existing tests; add a focused Release component if needed.

**Interfaces:** Consume server statuses and knowledge Release endpoint; refresh the version list at the weekly boundary and on page visibility without discarding an explicitly selected historical version.

- [x] First add failing API/page tests for knowledge Markdown, default current version, Monday refresh, and historical-selection retention.
- [x] Replace topology Release display with independent knowledge-base content loading and existing safe media URL handling.
- [x] Update manual-numbering copy and preserve existing member/document behaviors.
- [x] Run targeted frontend tests and the configured type/build validation where feasible.

## Task 5: Verification and deployment guidance

**Files:** Update docs/business_rules.md, docs/database-erd.md, and docs/CODEBASE_OVERVIEW.md.

- [x] Document version_meta, source directory, Monday cutoff, manual precedence, catch-up, and nullable-column rollout.
- [x] Run focused backend/deployment and frontend regressions, review diffs, and check whitespace.
- [x] Report verification evidence and database/deployment steps, explicitly noting no real database write or deployment was performed.

## Verification and rollout record

- Backend schedule/API/migration/schema-artifact regressions: 184 passed, using in-memory SQLite and temporary Markdown files only.
- Frontend USP and adjacent regression suites: 124 passed across 10 files; targeted ESLint and `npm run build:test` passed.
- Review regressions protect legacy member aliases, reserved old identifiers, canonical row preference in synchronization and listing, persistent supersession after canonical cleanup, self-restoration, repeated-sync future-month boundaries, and strict version-history directory scope.
- Before rollout, back up and verify the existing settings table, add nullable `members` if still absent and `version_meta` through the existing schema-sync workflow, then deploy with schema check enabled. Do not execute the entire Alembic history or bypass the gate.
- Ensure `KB_DIR` points to the deployed knowledge files and the service can read the USP release-notes directory. Application startup initializes rows; Monday 09:00 China time advances the active slot and extends the future window.
- No real database operation or deployment was performed. Git publication is handled separately after the user's explicit branch-and-push request.

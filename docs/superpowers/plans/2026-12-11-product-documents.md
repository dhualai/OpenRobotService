# Product Documents and ORS Storage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Work locally on the existing branch; do not commit or push without a new user request.

**Goal:** Add editable/uploadable technical and Bug documents with reviewed AI meeting summaries to both products, and store all ORS version configuration in one independent table.

**Architecture:** Add only `ors_version_settings`; keep existing internal identities and JSON metadata to preserve release history. Reuse AI document conversion and original attachment storage, and share a product-scoped document API/editor with optimistic updates.

**Tech Stack:** FastAPI, SQLAlchemy, Pydantic, existing httpx/LLM/MinIO services, React, TypeScript, Vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-product-documents-design.md`

## Global Constraints

- No second ORS business table, no automatic destructive DDL, no production database/model calls in tests.
- Preserve USP scheduling, product visibility, existing release associations and audit chains.
- AI drafts require explicit adoption and saving; errors and conflicts retain user edits.

### Task 1: ORS physical isolation and deployment

**Files:** `backend/app/models/ors_version.py`, model registry, ORS API, shared release/member helpers, recovery worker, `backend/scripts/migrate_ors_versions.py`, schema gate; corresponding ORS/task/migration tests.

- [x] Add failing isolation and migration tests; run them to observe failure.
- [x] Add one model and select it consistently for ORS reads, writes, locks and recovery. Keep stored identities unchanged for history compatibility.
- [x] Add explicit dry-run migration with conflict-safe copy and separately requested legacy cleanup; block missing ORS table in schema gate.
- [x] Run ORS/USP release, scheduling, members and migration regressions.

### Task 2: Product-scoped document API

**Files:** new shared document service/router and tests; product router registration.

- [x] Add failing tests for document CRUD, conflicts, permissions and source isolation.
- [x] Store document items and original-source bindings inside each version's existing metadata, enforcing type/size/count bounds.
- [x] Proxy existing conversion after authentication; return previews; bind original sources server-side and authorize downloads.
- [x] Generate redacted read-only AI drafts using the existing LLM client; test failures and untrusted input.

### Task 3: Shared product document UI

**Files:** new typed product-document API, shared list/editor, existing `UspDocuments`, styles and frontend tests.

- [x] Add failing UI/API tests for USP and ORS, upload preview, AI adoption, save and conflict preservation.
- [x] Add separate technical/Bug lists and upload/new/edit actions; do not alter topology requirement selection.
- [x] Use a dialog with Markdown source editing, preview, original download, explicit upload/AI adoption and save; preserve draft on errors.
- [x] Run targeted frontend tests, lint and TypeScript/staging build.

### Task 4: Delivery verification

- [x] Run full adjacent USP/ORS backend and frontend regression suites and whitespace checks.
- [x] Document exact migration/deploy/rollback order and attachment backup/dependency requirements.
- [x] Report verified results and unverified live integration, without claiming production migration or deployment.

**Verification:** 389 related backend tests and 145 frontend tests passed; targeted ESLint and `npm run build:test` passed. Tracked/new-file whitespace checks passed. No real database migration, live AI/MinIO/topology integration or browser interaction was performed. Changes remain uncommitted on the existing branch.

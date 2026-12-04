# Feature Fc — Settings backend seams (memory, account, integration health)

The backend endpoints the deferred F1.7 **Account** + **Privacy** sections and the **reconnect-required**
signal need (frontend PRD §5.5 + §error-states line 158; backend §11 open question). Three independent
groups, one migration, one branch (`feature/phase1-frontend`). **Do NOT commit** — hand back green.

**Context:** single-tenant personal assistant. The global CLAUDE.md "four logging services" rule: decision
log / redaction / PHI-access all **N/A** (no model call here, single-user own-data); LLM budget N/A. State
that in the handback.

---

## Group 1 — Privacy: view/delete stored memory
`core/memory/` + the 1.3 memory model/CRUD already exist (`write_memory_ingest` is the only endpoint).
Find the memory model (the per-item store with summary/entities/embedding) + its CRUD; **do not** redesign it.

- `GET /api/v1/memory` — paginated list of the current user's memory items (newest first). Return a read
  schema with **id, kind/source, summary, created_at** — enough to show + pick; **do not** return raw
  embeddings (large, useless to the UI). Use the standard `compute_offset` + `paginated_response` pattern
  (mirror `GET /tasks`). `user_id`-scoped like every other list.
- `DELETE /api/v1/memory/{id}` — hard-delete one item (404 if missing / another user's — same opaque-404
  rule as tasks). Memory has no soft-delete; a delete is a real delete (privacy is the point).
- `DELETE /api/v1/memory` — delete **all** of the current user's memory items. Returns a count. This is the
  "clear my memory" action; it does not touch the account.
- If embeddings / entities live in a separate table with a FK to the item, confirm the FK cascades (or
  delete both) so a deleted item leaves nothing orphaned.

## Group 2 — Account: password change + delete account
In `users.py` (only `register` + `GET /users/me` exist today).
- `PATCH /api/v1/users/me/password` — body `{current_password, new_password}`. Verify `current_password`
  with the existing `verify_password`/`authenticate_user`; reject with `UnauthorizedException` if wrong.
  Hash the new one with the existing `get_password_hash`; update the row. **OAuth-only users** (no
  `hashed_password`) → `BadRequestException("…set via Google")`. Blacklist is not needed (password change
  doesn't invalidate the current session by itself in this app — keep it simple; note the shortcut).
- `DELETE /api/v1/users/me` — delete the account. The user rows cascade (`integration_connection`,
  conversations/messages, memory, etc. all FK `ondelete=CASCADE` on `users.id` — **verify** this before
  relying on it; if any table lacks the cascade, delete it explicitly in the same transaction). Blacklist
  the current access token (reuse the logout path's blacklist) so it can't be replayed. This is the PRD's
  "memory-deletion path" — deleting the user removes their memory with it. Hard delete (not soft): account
  deletion means gone. Return 204.

## Group 3 — Integration health ("reconnect required")
Today `connected: false` can't tell "never connected" from "token died." Add a real signal.
- **Model:** one column on `integration_connection` — `reconnect_required_at: datetime | None` (nullable,
  `DateTime(timezone=True)`, default None — follow the D-05 tz-aware pattern already in that model).
- **Set it** where a token refresh fails because the provider revoked/rejected the grant: **grep every
  caller of the Google token-refresh** (`core/oauth/google.py` refresh fn + wherever ingestion/calendar
  jobs call it) — on an `invalid_grant` / 400/401 from the refresh endpoint, set `reconnect_required_at =
  now(UTC)` on that connection row. **Clear it** (`= None`) on any **successful** token refresh or use, so a
  later reconnect/clears recovers silently. Do the same for Notion **only if** Notion has a refresh/validate
  path that can 401; Notion tokens don't expire, so if there's no such path, leave Notion's signal always
  False and note the `shortcut:`.
- **Expose it:** add `needs_reconnect: bool` to `GoogleIntegrationStatus` and `NotionIntegrationStatus` in
  `schemas/integration_status.py`, computed in `integrations_status.py` as
  `revoked_at is None and reconnect_required_at is not None` (a live-but-unhealthy connection). A row that's
  revoked (disconnected) stays `connected: false, needs_reconnect: false`; a healthy one is
  `connected: true, needs_reconnect: false`; a dead-token one is `connected: true, needs_reconnect: true`.
  Update the docstring on line 3 ("health … is not part of it yet") — it is now.

---

## Migration
One hand-written Alembic migration adding `integration_connection.reconnect_required_at` (nullable, no
backfill). Current head is `f2d7a4c8e913` — **verify** with `alembic heads` first. Round-trip it
(`downgrade -1` → `upgrade head`) on the real Postgres **if Docker is up**; if not, hand back noting the
migration is unapplied (Docker is down this session — that's expected, say so).

## Conventions (mirror the codebase exactly)
- FastAPI handlers function-based, `response_model=` + explicit status, deps via `Depends`; schemas in
  `schemas/`, one read/update schema per shape (`extra="forbid"` on inputs); FastCRUD instances.
- Exceptions from the existing `http_exceptions` module. `user_id`-scope every query. Opaque 404s.
- Register new routes in `api/v1/__init__.py`.
- **Regenerate the API types** for the frontend: `pnpm gen:api` needs a running server (Docker's down), so
  use the documented offline fallback (`web/` — dump `app.openapi()` then `pnpm gen:api:offline`), exactly
  as the earlier Fb agent did; **do not** change `config.py`; confirm `openapi.json` `info` stays
  `{title, version}`. The new paths + `needs_reconnect` + the memory/password schemas must land in
  `web/src/lib/api/schema.d.ts`.

## Tests (colocated, mirror existing style)
- Memory: list is user-scoped + paginates; delete-one 404s on another user's; delete-all returns the count
  and leaves none.
- Account: wrong current password → 401; OAuth-only user → 400; success re-hashes; delete-account blacklists
  the token and removes the row (+ a cascade spot-check on one child table).
- Health: a refresh failure sets `reconnect_required_at` and the status shows `needs_reconnect: true`; a
  success clears it; a revoked row shows both false.
- Full gate: `uv run ruff check src tests`, `uv run mypy src` (baseline 12 — add none), `uv run pytest`
  (capture the exit code explicitly — `| tail` masks it). All green at handback.

## Handback must state
Every file added/modified; the new route paths; final gate numbers + exit status; whether the migration was
applied live (Docker); every `shortcut:` (esp. Notion health, password-change-doesn't-blacklist); confirm
the four-logging-services are N/A and why; confirm config.py untouched + openapi `info` clean. **No commit.**

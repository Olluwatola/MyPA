# Feature 1.13 — Notifications

**Definition (PRD §6.8 / §6.4):** two channels in Phase 1 — **in-app/chat (always on)** and
**Telegram (opt-in once linked)**. The user can enable/disable Telegram delivery **per notification
type** (briefing, interrupts, task-confirmations, Scouring) independently of the in-app stream. And
Telegram **rate-limits / delivery failures** (e.g. the user blocked the bot) are **logged and
surfaced in-app as a channel-health warning**, not silently dropped. Generic push/email is an
explicit **stretch** item (PRD §6.8), out of scope here.

**Branch:** `feature/1.13-notifications` off **`main`**. Independent of 1.11/1.12 at the design
level, but it **consolidates the per-type gates those features each introduced**, so it must be built
on a base that already has 1.10 (briefing) + 1.12 (scouring) — i.e. the engine-rebuild consolidation
tip or wherever those landed. **§1 call** on the exact base.

**Not a rebuild** — this is the small cross-cutting feature that *unifies* delivery gating + exposes
channel health. Most of it already exists.

---

## The big reuse (why most of this is already built)

- **Channel-health TRACKING is done.** `telegram_link` already has `consecutive_failure_count` +
  `last_failure_at`, and `send_telegram_message` (`core/telegram/jobs.py`) already **increments +
  Retries on failure and resets to 0 on success**. The missing half is only **surfacing** it in-app.
- **Per-type gates already exist, each read in exactly one place, by design.** `briefing_telegram_enabled`
  (`briefing/jobs.py:_deliver_to_telegram`) and `scouring_telegram_enabled` (`scouring/jobs.py`) each
  carry a comment saying *"the ONE place this is read, so 1.13 can swap it for the per-type
  notification switch here."* 1.13 is cashing that cheque.
- **In-app is already "always on"** — every proactive producer writes the in-app message
  unconditionally first (`_save_briefing`, the scouring save), *then* optionally mirrors to Telegram.
  So **there is no in-app delivery work** in 1.13 — the "always on" channel already is.
- **A settings endpoint pattern exists** (`/briefing/settings` GET/PATCH, built for F1.7) to copy for
  the notifications settings surface.

Genuinely new: one preference helper, one settings endpoint (schema + router), and a computed
channel-health block on a read. That's the whole feature.

---

## §1 — Calls to confirm before building

1. **Base branch.** Build on the base that already has briefing + scouring (so both gates exist to
   unify). Confirm which tip (the engine-rebuild consolidation / wherever 1.12 landed).
2. **Only the two PROACTIVE types get a real toggle; interrupts + task-confirmations don't.** The
   PRD lists four types, but in the built system only **briefing** and **scouring** are *proactive
   pushes*. **Interrupts** (1.11 `ask`) and **confirms** are replies **inside a live agent turn** —
   the user just messaged on that channel, and silencing an interrupt mid-run would **hang the run**
   waiting for an answer that never comes. So they aren't independently opt-outable the way a
   proactive push is. **Recommend:** the toggle matrix exposes **briefing + scouring** (the two that
   gate a send today); interrupts/task-confirmations are documented as **"delivered on the channel
   you're conversing on — not a separate opt-out"**, with **no inert columns added**. Confirm (or
   add the two inert columns + always-true toggles for F1.7 UI completeness).
3. **Channel health = surface, don't suppress.** The PRD requires failures be *"surfaced in-app… not
   silently dropped"* — it does **not** ask us to stop sending. So 1.13 **surfaces** a warning
   (computed from the already-tracked failure columns) and keeps attempting sends. **Recommend** no
   auto-disable of the channel. Confirm (or add an auto-pause-after-N-failures — more state, not
   required).
4. **Settings home = a dedicated `/notifications/settings`** GET/PATCH (the per-type matrix + the
   health block), leaving `/briefing/settings` as the briefing **schedule** (time/zone/enabled).
   Recommend the dedicated endpoint. Confirm (or fold into `/briefing/settings`).

---

## Mechanism

- **One preference read.** `core/notifications/preferences.py: telegram_type_enabled(user, notif_type)`
  maps a `NotificationType` to its column (`briefing → briefing_telegram_enabled`,
  `scouring → scouring_telegram_enabled`). Each existing proactive Telegram gate calls it instead of
  reading its column inline — one source of truth, so the settings API and the delivery paths can
  never disagree.
- **In-app** path is untouched (always writes the message). Telegram mirror stays gated, now via the
  helper.
- **Settings API** (`/notifications/settings`): GET returns `{briefing: bool, scouring: bool, telegram_linked: bool, telegram_health: {...}}`;
  PATCH updates the per-type booleans (`extra="forbid"`, only real types). Built on `crud_users.update`
  the same way `patch_briefing_settings` is (response from user+changes, never `update()`'s return —
  the D-06 lesson).
- **Channel health** is **computed, not stored**: `telegram_channel_health(link, now)` →
  `{healthy: consecutive_failure_count < NOTIFICATION_UNHEALTHY_AFTER_FAILURES, consecutive_failures, last_failure_at}`.
  The frontend (F1.7 settings badge / F1.8 integration-failure state) renders the warning. No new
  table, no new write path — the send job already maintains the counters.

---

## Slices (read-along, verify each)

### Slice 1 — the unified preference read
- `schemas/notification.py`: `NotificationType = Literal["briefing", "scouring"]` (the proactive two;
  §1 call 2). `core/notifications/preferences.py: telegram_type_enabled(user, notif_type)`.
- Swap `briefing/jobs.py:_deliver_to_telegram` and `scouring/jobs.py`'s inline column reads to call
  the helper; drop the "1.13 will swap this" comments (now swapped).
- Unit tests: each type resolves to its column; a disabled type returns False.

### Slice 2 — the settings endpoint
- `schemas/notification.py`: `NotificationSettingsRead` (per-type booleans + `telegram_linked` +
  `telegram_health`), `NotificationSettingsUpdate` (per-type booleans, `extra="forbid"`).
- `api/v1/notifications.py`: `GET` + `PATCH /notifications/settings`, mirroring `briefing.py`; register
  on `v1/__init__.py`.
- Tests (`TestReadNotificationSettings` / `TestPatchNotificationSettings`): GET returns the matrix;
  PATCH flips a toggle and the next proactive send respects it; unknown field 422.

### Slice 3 — channel-health surface
- `core/config.py`: `NOTIFICATION_UNHEALTHY_AFTER_FAILURES` (default 3) on a settings mixin.
- `core/notifications/health.py: telegram_channel_health(link, now)`; include it in the GET above.
- Tests: `consecutive_failure_count` at/above the threshold → `healthy=False` with the timestamp; 0 →
  healthy; no link → `telegram_linked=False`, no health block.
- (Tracking is already built + tested on the send job — **not re-touched** here.)

### Slice 4 — frontend (F1.7 / F1.8, separate track — noted, not built here)
- The Settings screen renders the per-type toggles against `/notifications/settings`; the
  integration/channel-health badge renders the `telegram_health` warning. Rides the F-track like the
  other `web/` work; 1.13's backend is complete and testable without it (the API + the delivery gates).

---

## Four-logging-services check (CLAUDE.md)
1.13 **calls no model** — it's delivery gating + a settings read + a computed health flag. All four
are N/A, named:
- **Decision log** — **N/A.** Flipping a Telegram toggle is a *user* setting change, not an AI
  decision; channel-health counters are operational telemetry on the send job, not an AI-action audit.
- **Redaction audit** — **N/A.** No LLM, no de-identification; nothing new reads user content.
- **PHI/PII access audit** — **N/A.** The settings endpoint reads only the user's own notification
  preferences + their own link's health counters (their own account row), not personal records via AI.
- **LLM budget** — **N/A.** No model call anywhere in the feature.

## Laziness ledger
- **Reused:** the already-built channel-health tracking (`telegram_link` counters + the send job's
  increment/reset), the two one-place per-type gates (built *expecting* this feature), the always-on
  in-app write path (no work), the `/briefing/settings` endpoint pattern, `crud_users.update`.
- **New and no more:** `telegram_type_enabled`, the `/notifications/settings` endpoint (schema +
  router), `telegram_channel_health` + one threshold setting.
- **NOT built:** inert interrupt/task-confirmation toggle columns (they're conversational, not
  proactive — §1 call 2), channel auto-suppression on failure (surface only — §1 call 3), generic
  push/email (PRD stretch), any new table or delivery adapter, the frontend (F-track).

## Risk
- **The "four types" mismatch is the one judgement call** (§1 call 2): the PRD names four toggleable
  types but only two are proactive pushes in the built system. Exposing only the two that act is
  honest and avoids dead toggles; if you want the full four in the UI, say so and we add two
  always-true, never-read columns.
- **Health is a snapshot, not an alert** — the user sees the warning when they open Settings / the
  integration badge; there's no push *about* the dead push-channel (that would need a working
  channel). In-app surfacing is exactly what the PRD asks for.
- No live smoke owed that isn't already owed — the send-job failure path is covered by existing
  tests; the new code is pure/unit-testable.

# Feature 1.12 — Free-Time Scouring

**Definition (PRD §5.8 / §6.10):** a background job scans each user's calendar for an upcoming
**free-time gap** (≥ a minimum duration, within a lookahead window), then proactively offers a
**varied set of open tasks** — one per effort level — plus an always-present **Rest** option, so
the dimension being varied is *effort*, not urgency. Up to **4 options** (a deliberate exception to
the 2–3-option interrupt rule). Delivered via the user's proactive channels (Telegram primarily,
in-app). **Silence = Rest** (no nag). Picking a task **creates a calendar event** for the gap, links
the Task to it, and finalises its Notion tag; Rest creates nothing. Every suggestion + outcome is
logged (auditability is a product requirement).

**Branch:** `feature/1.12-scouring` off **`main` (`c59c273`)**. Scouring is a **briefing twin**, not
an agent tool — it needs 1.10.5 (message/conversation), 1.10.7 (feed resolution + Telegram
callbacks), the calendar read, the unified task list, and the Notion tag primitives, all on main. It
does **not** depend on 1.11 interrupts or the engine-rebuild consolidation. **§1 call** if you'd
rather stack it on the 1.11 branch or the consolidation tip.

**Not a rebuild** — net-new feature, but it leans almost entirely on briefing-era machinery.

---

## The big reuse (why this is mostly wiring)

Already built, 1.12 leans on it:
- **`MessageType` already has `"scouring_suggestion"`** and `Task` already has `effort_level` **and
  `scheduled_event_id`** (the latter's comment literally says "Set when a Free-Time Scouring
  suggestion is accepted — not wired this slice"). `FeedOption` is the code-assigned option shape.
- **The whole briefing delivery spine is the template:** `enqueue_due_briefings` (cron) →
  `run_morning_briefing` (scan → compose → save-under-lock → Telegram) → `briefing_callback_data` /
  `parse_briefing_callback` / `record_briefing_pick` → `resolve_message` (generic, already reused by
  1.11). Scouring is the same shape with a calendar-gap trigger instead of a daily clock.
- **Calendar read exists:** `calendar_list_events(access_token, time_min, time_max)` +
  `get_valid_access_token` + the `crud_integration_connections` lookup (copy
  `_load_todays_calendar`'s connection/refresh/try-except pattern).
- **Notion write-back primitives exist, with NO caller yet:** `tag_block` / `untag_block`
  (`core/notion/tagging.py`) — built explicitly *for this feature*. "Make the tag permanent on
  choice" = simply **don't** `untag_block` it.
- **Telegram callback dispatch** is a prefix table in `process_telegram_callback` — add a `scr:`
  branch beside `brf:`/`agi:`/`agr:`, mirroring `_handle_briefing_callback`.
- **Audit mirror:** `record_briefing_audit` is the exact shape to copy (decision-log + access-audit,
  metadata-only).

Genuinely new: the **gap-finding function**, the **candidate bucketing**, **one new calendar
primitive** (`calendar_create_event` — the integration has list/watch/stop but no insert), the `scr:`
Telegram handler, and the accept-side write (event + Task link + tag finalise).

---

## §1 — Calls to confirm before building

1. **Branch off `main`** (above), independent of 1.11 and the consolidation. Confirm, or stack.
2. **No LLM — deterministic selection.** Recommend scouring makes **zero model calls**: bucket open
   tasks by `effort_level`, break ties by `urgency` (both already on `Task`), fixed message copy
   ("I noticed you have some free time coming up…"), and a **small static wellness pool** for the
   ambient slot when no task fits (PRD explicitly allows a generic, non-task ambient suggestion).
   This drops budget/redaction entirely and makes the engine fully unit-testable without a provider.
   Confirm (or ask for an LLM to phrase the ambient suggestion — adds the 1.14 meter + a prompt).
3. **Silence = Rest, with no expiry sweep.** An unanswered scouring message **is** the Rest signal —
   same as an unanswered briefing; we write no "resolved as rest" row when the gap passes, and send
   no follow-up. (Matches PRD §5.8.5/.7: silence is a valid answer, not a failed prompt.) Confirm.
4. **Gap-fit is best-effort / effectively skipped.** `Task` has **no duration field**, so "roughly
   size the candidate to the gap" can't be done precisely — effort-level bucketing is the real
   selection, and a 30-min gap and a 2-hr gap offer the same deep-focus task. Confirm we ship that
   (a `shortcut:` comment), not add a duration/estimate field now.
5. **Two new `User` columns now (briefing parity):** `scouring_enabled` +
   `scouring_telegram_enabled`, mirroring `briefing_enabled`/`briefing_telegram_enabled`, each read
   in **one** place so 1.13 folds them into its per-type notification switch. Confirm, or defer
   enablement entirely to 1.13 (then 1.12 scans every calendar-connected user).
6. **Frontend deferred to the F-track.** Backend lands fully **Telegram-first** (tap-to-choose works
   end-to-end there). The in-app feed-render path (SSE/feed component) isn't built yet (F1.2/F1.3
   NOT STARTED), so the `scouring_suggestion` in-app component rides that track rather than this one —
   unlike 1.11, where you asked for the component in-plan. Confirm defer, or pull it in here.

---

## Mechanism (how a gap becomes a suggestion)

1. **`enqueue_due_scouring`** (ARQ cron, every 5 min, `unique=True`): select scouring-enabled users
   with a live `calendar`+`google` connection; enqueue one `run_scouring_scan` each. (Phase-1 size:
   per-tick full scan, same note as `enqueue_due_briefings`.)
2. **`run_scouring_scan(user_id)`**: read the calendar for `[now, now + SCOURING_LOOKAHEAD_HOURS]`
   (reuse `calendar_list_events` + the connection/refresh/try-except from `_load_todays_calendar`;
   any failure → skip this tick, no suggestion). Compute **free gaps** from the timed events.
3. Take the **earliest qualifying gap** (≥ `SCOURING_MIN_GAP_MINUTES`) that hasn't already had a
   suggestion. **Dedupe without a new table:** query this user's recent `scouring_suggestion`
   messages and skip a gap whose start matches one already sent (the gap window lives in the
   payload). None qualifies → return.
4. **Bucket candidates:** load open tasks (reuse the `_load_open_tasks` query shape), group by
   `effort_level` → **deep-focus / light-focus / passive-ambient**; within a bucket, higher `urgency`
   wins the slot. Ambient falls back to the **static wellness pool** if no task fits. Build ≤4
   `FeedOption`s (ids "1".."n" by code) + always a **Rest** option.
5. **Save** a `scouring_suggestion` message (payload = gap start/end + the task id behind each
   option) into today's conversation (`get_or_create_todays_conversation`), under the same style of
   guard as briefing but keyed on the gap (one suggestion per gap, not per day). **Deliver** to
   Telegram when `scouring_telegram_enabled` + a link exists: inline keyboard, `scr:` callback;
   snap the Telegram head to the conversation (`on_conversation_selected`) so a typed reply routes
   here. One decision-log + one access-audit row (mirror `record_briefing_audit`).
6. **Answer** (`scr:<message_id>:<option_id>` tap, or in-app later): `record_scouring_pick` →
   `resolve_message` (the generic one-winner UPDATE). If the option is a **task**, enqueue
   `apply_scouring_choice`; if **Rest**, done (the resolved row is the stored signal).
7. **`apply_scouring_choice`**: `calendar_create_event(access_token, gap_start, gap_end, task.title)`
   → persist the returned id on `Task.scheduled_event_id`; if the task is Notion-linked, **leave its
   tag** (finalised). Does **not** mark the task done (PRD §5.8.6). Idempotent: skip if
   `scheduled_event_id` already set for this message.

---

## Slices (read-along, verify each)

### Slice 1 — gap finding + candidate bucketing (pure, no delivery)
- `core/scouring/gaps.py`: `free_time_gaps(events, window_start, window_end, min_minutes) -> list[(start, end)]`
  — timed events only (all-day ignored), overlaps merged, gaps below the threshold dropped.
- `core/scouring/candidates.py`: `bucket_candidates(open_tasks) -> {deep, light, ambient}` with the
  urgency tiebreak, and `AMBIENT_POOL` (static) for the empty-ambient case.
- **Unit tests** (the one piece of real logic): back-to-back events → no gap; a lunch gap → one gap;
  overlapping/all-day events handled; bucketing + urgency tiebreak + ambient fallback.

### Slice 2 — schemas + config + columns
- `schemas/message.py`: `ScouringPayload(gap_start, gap_end, option_tasks: dict[str, uuid|None])`
  added to the `payload` union (`extra="forbid"`, disjoint from Briefing/Interrupt).
- `core/config.py`: a `ScouringSettings` mixin — `SCOURING_MIN_GAP_MINUTES=30`,
  `SCOURING_LOOKAHEAD_HOURS`, `SCOURING_MAX_* ` caps, scan interval.
- Migration: `users.scouring_enabled` + `scouring_telegram_enabled` (server_default true); `Task`
  already has `scheduled_event_id`/`effort_level` (no column work there).
- `calendar_create_event(access_token, start, end, summary) -> str` in `integrations/google_calendar.py`
  (POST `…/events`; the one new primitive) + a unit test with the HTTP client mocked.

### Slice 3 — the scan job + compose + save (in-app record, no Telegram yet)
- `core/scouring/jobs.py`: `enqueue_due_scouring` (cron) + `run_scouring_scan`; `compose.py` builds
  the message content + `ScouringPayload` + `FeedOption`s; save mirrors `_save_briefing` (dedupe on
  the gap). `core/scouring/audit.py` = `record_briefing_audit`'s twin. Register jobs on `worker.py`.
- Tests: a gap with candidates produces a saved message with ≤4 options incl. Rest; a re-scan of the
  same gap writes nothing (dedupe); no connection / no gap → nothing.

### Slice 4 — Telegram delivery + answer (end-to-end)
- `picks.py`: `scouring_callback_data` / `parse_scouring_callback` (`scr:` prefix, ≤42 bytes) +
  `record_scouring_pick` (today-gap check + `resolve_message` + enqueue `apply_scouring_choice` for a
  task option). Wire the `scr:` branch into `process_telegram_callback` beside `brf:`.
- `apply_scouring_choice` job: `calendar_create_event` → `Task.scheduled_event_id` → leave Notion tag;
  idempotent.
- Live Ollama/Docker smoke is **not needed** (no LLM); a **live Google Calendar** smoke (create a real
  event on accept) is owed with the rest of the live-smoke debt.
- Tests: a tap resolves the message + creates one event + links the task; Rest resolves with nothing
  created; a second tap is a no-op (one-winner UPDATE).

### Slice 5 — in-app frontend (`web/`) — only if §1 call 6 pulls it in; else F-track
- `scouring_suggestion` renders the ≤4 option buttons incl. Rest against `GET /feed` + the resolve
  endpoint (`shortcut: renders via GET /feed poll until F1.3 SSE lands`, same as 1.11 slice 5).

---

## Four-logging-services check (CLAUDE.md)
Scouring, under the recommended **no-LLM** design (§1 call 2), calls no model — so three of the four
are N/A, named explicitly:
- **Decision log** — **YES, build it.** Auditability of "Scouring suggestion and outcome" is a stated
  product requirement (PRD §6/§7). One metadata row per *sent* suggestion (gap window, option count,
  engine `scouring`), mirroring `record_briefing_audit`; the chosen outcome lives on the resolved
  message. `conversation_id` present (today's conversation) — no nullable seam.
- **PHI/PII access audit** — **YES, one row per scan that reads** tasks + calendar
  (`source_type="scouring_inputs"`), mirroring briefing. Own-data read, but the briefing already logs
  the equivalent, so parity.
- **Redaction audit** — **N/A.** No de-identification: no LLM, no outside text; the message is MyPA's
  own fixed copy, the answer is the user's own tap.
- **LLM budget** — **N/A** under no-LLM. (If §1 call 2 flips to an LLM-phrased ambient suggestion,
  that one call meters through 1.14's `record_usage`, `call_type="scouring"`, and budget-exhaustion
  falls back to the static pool.)

## Laziness ledger
- **Reused:** briefing cron/job/save/deliver spine, `calendar_list_events` + connection/refresh
  pattern, `resolve_message`, the Telegram callback-prefix table + `build_inline_keyboard`,
  `tag_block`/`untag_block` (built for this, no caller till now), `get_or_create_todays_conversation`
  + `on_conversation_selected`, `record_briefing_audit`'s shape, `effort_level`/`scheduled_event_id`
  (already on `Task`), the `scouring_suggestion` message type (already on main).
- **New and no more:** `free_time_gaps`, `bucket_candidates` + ambient pool, `calendar_create_event`,
  `ScouringPayload`, two `User` columns, the `scr:` handler, `apply_scouring_choice`.
- **NOT built:** a per-gap dedupe table (query existing messages instead), a Rest-on-expiry sweep
  (silence = unresolved), a task-duration/estimate field, an LLM selection or phrasing step, the
  in-app component (F-track unless §1 call 6 pulls it in), a decision-pattern learner (Phase 3).

## Risk
- **Calendar event creation is the one real side effect** — the button tap is the "explicit user
  confirmation" the PRD requires for a calendar write (§6.3). `apply_scouring_choice` must be
  idempotent (guard on `scheduled_event_id`) so a job retry can't create a duplicate event.
- **Gap dedupe by message query** is slightly looser than a keyed table — a gap whose start shifts
  slightly between scans (an event moved) could re-suggest. Acceptable at Phase-1 size; a
  `shortcut:` comment, upgrade to a keyed `scouring_gap` row if it bites.
- **No duration on tasks** → a deep-focus task can be offered into a 30-min gap. Known (§1 call 4).
- **Live smokes owed:** a real Google-Calendar create on accept (needs OAuth creds), same class as
  the rest of the live-smoke debt. All logic is unit-testable without it.

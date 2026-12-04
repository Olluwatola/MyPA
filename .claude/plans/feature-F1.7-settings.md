# Feature F1.7 — Settings (`/settings`)

**Scope (Tola, 2026-12-02):** build the three sections backed by **endpoints that already exist** —
Integrations, Notification preferences, Briefing schedule — plus the existing Log out. **Defer**
Account (email/password change, delete account) and Privacy (view/delete memory) to a tracked
follow-up (they need new backend endpoints: user update, cascade account-delete, memory list/delete).
PRD §5.5 + design-system §7.6/§7.4.

**Branch:** `feature/phase1-frontend`. Frontend only — **every backend endpoint this needs already
exists**; runs in parallel with the backend chat API (disjoint files). Touches only
`web/src/app/(app)/settings/`, `web/src/components/settings/`, `web/src/lib/settings/`.

**Current state:** `src/app/(app)/settings/page.tsx` is a placeholder (heading + `LogoutButton`).

---

## Backend endpoints to consume (all already shipped — verify in `schema.d.ts`)
- **Integrations:** `GET /api/v1/integrations/status` (`IntegrationStatusRead` — per-provider connected
  state + health), `GET /api/v1/integrations/google/connect` + `/notion/connect` (`{authorize_url}`),
  `DELETE /api/v1/integrations/google/{integration_type}`, `DELETE /api/v1/integrations/notion`.
- **Telegram:** `GET /api/v1/telegram/link` (`{url}` deep-link for QR), `DELETE /api/v1/telegram/link` (unlink).
- **Notifications:** `GET`/`PATCH /api/v1/notifications/settings` (`NotificationSettingsRead` /
  `…Update` — the per-type Telegram toggles + `telegram_linked` + `telegram_health` from Feature 1.13).
- **Briefing schedule:** `GET`/`PATCH /api/v1/briefing/settings` (`BriefingSettingsRead` /
  `…Update` — `briefing_enabled`, `briefing_time`, `timezone`, `briefing_telegram_enabled`, `next_briefing_at`).
- **Account (defer):** logout exists (`LogoutButton`). Email/password change + delete account = follow-up.

Reuse the onboarding integration hooks where they fit — `src/lib/onboarding/queries.ts` already calls
the connect/status/telegram endpoints (the F1.4 wizard does the same OAuth dance). **Factor the shared
connect/disconnect/telegram-link logic** so Settings and onboarding don't duplicate it; if that's too
invasive, mirror the pattern (note it as a `shortcut:`).

---

## §1 — Calls to confirm before building
1. **Defer Account + Privacy** (decided). The page shows the three live sections + Log out; a quiet note
   or nothing for account/privacy (no dead controls). Confirm no placeholder stubs for the deferred bits.
2. **Notion "shared pages" display** (PRD §5.5: "shows currently-shared pages… a reminder that
   sharing/unsharing happens in Notion itself"). `integrations/status` carries the connected state; if it
   also carries a page count, show "MyPA can read N pages" (as onboarding does) + the reminder; if not,
   show connected/disconnected + the reminder only. Confirm the lighter version if the count isn't in the
   status payload.
3. **Reconnect badge** (F1.8 overlap): the integration-failure "Reconnect required" badge
   (design-system §7.6) renders here, driven by whatever health/`revoked`/failure signal
   `integrations/status` + `notifications/settings.telegram_health` expose. Build it in this plan
   (it's a Settings-row affordance). Confirm.

---

## Sections (each a titled block; mobile single column, desktop max-w-2xl)

### 1. Integrations
Rows for **Email, Calendar (Google), Telegram, Notion**, each: provider icon + name, status
(`--success` dot "Connected" / `--ink-3` "Not connected" / `--warning` dot + "Reconnect" when the
health signal says the token is dead, design-system §7.6), and the action:
- Google (email+calendar): Connect → `GET .../google/connect` → redirect to `authorize_url`; Disconnect →
  `DELETE` with a `ConfirmDialog`. Mirror the onboarding callback handling (`?connected=`/`?integration_error=`).
- Telegram: if unlinked, Connect → `GET /telegram/link` → show the deep-link **QR** (reuse the F1.4
  `telegram-qr` + `uqr` component) with the 3-s link-detection poll; if linked, show "Connected" + Unlink
  (`DELETE /telegram/link`, confirm).
- Notion: Connect → `/notion/connect`; if connected, the shared-pages line + the "manage in Notion" reminder
  + Disconnect (confirm).

### 2. Notification preferences
Per-type Telegram toggles from `NotificationSettingsRead` (the live set is **briefing + scouring** per
Feature 1.13; interrupts/task-confirmations are conversational, not independently toggleable — render only
the real toggles, with a one-line note that in-app is always on). shadcn switch/`toggle`; each flip =
optimistic `PATCH /notifications/settings` (inline-error meta so a failure toasts + rolls back). If
Telegram is unlinked, the toggles are disabled with "Connect Telegram to enable" pointing at section 1.
Surface `telegram_health` as the channel-health warning (design-system §7.6).

### 3. Briefing schedule
`briefing_enabled` switch; a **time** input (native `<input type="time">`, 16px) + a **timezone** select
(browser-zone default, Tesler); show `next_briefing_at` as "Next briefing: Tomorrow 7:00". `briefing_telegram_enabled`
lives under Notifications (it's a per-type toggle) — don't duplicate it here. Optimistic `PATCH /briefing/settings`,
rebuild response from user+changes (the D-06 lesson the existing `patch_briefing_settings` already follows).

### 4. Account
Keep the existing Log out. (Email/password change + delete account deferred — do not stub.)

---

## F1.8 states owned here (per design-system §7.6)
- **Loading:** a settings skeleton (section headers + row placeholders), not a spinner.
- **Mutation errors:** the global `MutationCache` toast already fires; use `meta: { inlineError: true }`
  only where an inline message beats a toast (none expected — toasts are fine for toggles).
- **Integration-failure badge:** the "Reconnect required" `--warning` affordance on the affected row.
- **Empty/edge:** Telegram-unlinked disables the toggles with guidance (above). No empty-state illustration.

## Conventions to match (from the web/ map)
- Feature hooks in `src/lib/settings/queries.ts` wrapping `api.GET/PATCH(...)` in `unwrap`, typed off
  `components["schemas"][...]`; optimistic mutations with snapshot/rollback (copy the tasks/goals pattern).
- Page layout: `mx-auto flex w-full max-w-2xl flex-col gap-4 px-4 py-4 md:py-8`, heading `hidden md:block`.
- shadcn primitives already present (switch may need adding via shadcn — it's radix-backed, matches
  the system). `cn` from `src/lib/utils.ts`. Tokens only — any raw hex / arbitrary Tailwind value is a bug.
- Colocated `*.test.tsx` with **MSW** stubbing each endpoint, asserting the PATCH bodies + the reconnect
  badge + the disabled-toggle-when-unlinked path. `renderWithProviders` from `src/test/render.tsx`.
- **Next 16 caveat:** read `node_modules/next/dist/docs/` before using any Next API (`web/AGENTS.md`).
- Run `pnpm lint && pnpm typecheck && pnpm test` green before handing back. Do **not** commit.

## Risk
- Settings re-does the onboarding integration flows — the real risk is duplicating that logic. Prefer
  extracting the shared hook; if the extraction ripples into F1.4's tests, mirror instead and leave a
  `shortcut:` note rather than destabilising onboarding.

# Feature F1.4 — Onboarding wizard: implementation plan

Status: **PROPOSED 2026-10-04** — every question in §1 was answered by Tola in two question rounds
(all as recommended). The smaller calls in §1.8 are mine and easy to flip. Waiting for "go"
(open item B-09).
Written: 2026-10-04.
Branch: `feature/F1.4-onboarding-wizard` (already created) from `feature/F1.5-tasks-view@77cd214`.
Source of truth: `dumpbox/PRD-personal-assistant-frontend-mvp.md` §5.2, §6, §7; backend PRD §5.1,
§5.5, §5.6; Features 1.4 (Google integrations), 1.5 (onboarding ingestion), 1.6 (Telegram), 1.7
(Notion), 1.9 (onboarding goal dedup).
Visual rules: `project-manager/design-system.md` §6.2 (motion — the onboarding finish is the one
"delight" moment), §7.4 (forms), §7.5 (onboarding), §7.6 (states).

---

## 0. What I checked before writing this

**Git.** F1.5 committed as `77cd214` and pushed; working tree clean. `feature/F1.4-onboarding-wizard`
created from it.

**Onboarding backend (`api/v1/onboarding.py`, `core/integrations/onboarding.py`,
`core/integrations/jobs.py`).**
- `onboarding_status`: `not_started` → `pending` (ingestion queued) → `ready` (suggestions saved in
  `onboarding_suggested_goals`) → `completed`. A failed run resets it to `not_started`.
- `POST /onboarding/run` (202) and the Google callback both call `trigger_onboarding_run`, which
  **unconditionally** sets `pending` and enqueues `run_onboarding_ingestion`.
- `GET /onboarding/status` → `{onboarding_status, onboarding_suggested_goals, onboarding_completed_at}`.
- `POST /onboarding/goals` `{checked_suggestions: SuggestedGoal[], additional_goals: SuggestedGoal[]}`
  → 400 unless status is `ready`; creates goals (checked → `source: conversation`, deduped against
  existing goals; typed → `manual`), sets `completed`, returns only newly created goals.
- **Real problems found:**
  1. `run_onboarding_ingestion` writes `ready` (line ~381) and `not_started` (lines ~304, ~394)
     **unconditionally**. A run that finishes after the user already finished onboarding would
     flip them back, and the route guard would push them into the wizard again.
  2. The Google callback calls `trigger_onboarding_run` on **every** connect, so reconnecting
     Google later from Settings (F1.7) would also pull a finished user back into onboarding.
  3. Goal submission marks `completed` — fine only if goals are the **last** step (§1.1).

**Integrations backend.**
- `GET /integrations/google/connect` and `GET /integrations/notion/connect` need a Bearer token but
  answer with a **302** → unusable from the SPA (N-33).
- Both callbacks always redirect to a fixed `FRONTEND_INTEGRATIONS_CALLBACK_URL` /
  `FRONTEND_NOTION_INTEGRATIONS_CALLBACK_URL` = `http://localhost:3000/settings/integrations` — a
  page that doesn't exist; onboarding needs to come back to `/onboarding`.
- Both callbacks declare `code` and `state` as required query params. When the user presses
  "Cancel"/"Deny" on the consent screen, Google/Notion send `?error=access_denied&state=…` with no
  `code` → FastAPI answers **422 JSON on the backend URL** — the user is stranded on a raw error.
- Callbacks recover the user from the `refresh_token` cookie (no Bearer on a redirect). Works in dev
  because cookies ignore ports (decision 2026-09-25).
- The Notion callback already syncs the shared-page list (`notion_shared_page`) from Notion search,
  which returns picked pages **and** their sub-pages — so "N pages" is known right after connect.
  It doesn't start any ingestion itself.
- **No status route exists** for any integration: nothing tells the app whether Google is connected,
  whether Telegram has been linked, or how many Notion pages are shared (`IntegrationConnectionRead`
  says "no GET/list route is wired"). N-34 lists this for F1.7 too.

**Telegram (`api/v1/telegram_link.py`).** `GET /telegram/link` mints a one-time deep link
(`t.me/<bot>?start=<token>`, Redis, 900 s TTL). Linking completes in the webhook when the user
presses Start. No "is it linked?" route.

**Frontend from F1.1/F1.5.** `/onboarding` is a placeholder; the guard (`lib/auth/redirects.ts`)
sends `completed` users from `/onboarding` to `/chat` and everyone else from the app to
`/onboarding`; `AuthProvider` exposes `setOnboardingStatus()` for exactly this feature.
`refreshAccessToken()` turns **any** failure — including a network error — into "no token", so
(a) opening the app offline shows the login page (N-45) and (b) **a network blip during a
mid-session refresh makes `authFetch` call `expireSession()` and sign the user out**. Fixing both
(§1.6).

**Tooling.** Playwright isn't installed yet (decided to start here, 2026-09-25).

---

## 1. Answers to the open questions

### 1.1 Step order → **Google → Telegram → Notion → goals** (Tola, 2026-10-04)
A change to PRD §5.2's order (logged). Reasons: the inbox read takes minutes, and the optional
steps fill that time; and since submitting goals marks onboarding `completed`, putting goals last
means a refresh can never skip Telegram/Notion. Step indicator "Step N of 4".

### 1.2 Slow or failed inbox read → **waiting screen + always-available Skip**
- Steps 2–4 show a small status line at the top while `pending`: "Reading your last 14 days of email
  and calendar…" (polls `/onboarding/status` every 5 s).
- Goals step: `pending` → a waiting card with the same text plus "This can take a few minutes. You
  can leave this page — we'll keep going."; `ready` → the checklist; **failed** (`not_started`
  while Google is connected) → "Something went wrong reading your inbox." + "Try again"
  (`POST /onboarding/run`).
- "Skip for now — I'll add goals later" is always there. Backend changes in §3.3.

### 1.3 Telegram → **button on phones, QR code + button on computers, auto-detect the link**
After "Connect Telegram" (or showing the QR), the step polls the new status route every 3 s and
switches to "Telegram connected ✓" when the webhook links the chat. The code expires after 15
minutes → "This code expired. Get a new one." The QR is generated in the browser (lazy-loaded, desktop
only). Telegram isn't configured locally (N-22), so the live check covers the UI only.

### 1.4 Testing without Google credentials → **fakes + hand-set status**
Unit tests and Playwright mock the API. The live walkthrough sets `onboarding_status` (and a fake
connection row) in psql to click every screen. The real Google round trip stays open (N-14).

### 1.5 Suggested goals → **tick as-is; edit later on the Goals screen**
Checklist (nothing pre-ticked, PRD) + typed goals with "+ Add another".

### 1.6 Offline at start-up / during refresh → **fix in F1.4 (N-45) + hand-check N-44**
- `refreshAccessToken()` returns `{ token } | { signedOut } | { offline }` instead of `string |
  null`. Only a real 401 from `/refresh` counts as signed out.
- Boot: `offline` → a new session state `{ status: "offline" }` that the guard treats like
  `loading` (skeleton + the existing offline banner); when `onlineManager` reports online, boot
  runs again.
- `authFetch`: if the refresh fails because of the network, **don't** `expireSession()`; throw the
  network error, so TanStack Query treats it as offline (paused/retried) instead of a sign-out.
- N-44: in the walkthrough, sign in in normal Chrome, leave the tab idle 5+ minutes, reload, and
  note the result in `open-items.md`.

### 1.7 N-30 (goals already created from email) → **show the note**
On the goals step: "We already added N goals from your email. You'll find them on the Goals page."
(`GET /goals?source=email&items_per_page=1` → `total_count`; hidden when 0).

### 1.8 Smaller calls I made (easy to flip)
- **Step in the URL** (`/onboarding?step=google|telegram|notion|goals`), as PRD §5.2 suggests ("query
  param"). With no `step`, the wizard opens at the first step that isn't done: Google not connected
  → `google`; else Telegram not linked → `telegram`; else Notion not connected → `notion`; else
  `goals`. (A user who skipped Telegram and comes back days later sees it once more — one tap.)
- **Back / Next**: Back on steps 2–4; step 1 has no Back. Optional steps have "Skip for now" and,
  once connected, "Continue". No step can be jumped ahead of step 1 (Google is required, PRD).
- **One status route for everything**, `GET /integrations/status` (§3.2), reused by F1.7.
- **Return path through a cookie**: `?return_to=onboarding|settings` on the connect call is stored in
  a short-lived HttpOnly cookie next to the OAuth state; the callback maps it to a fixed path (a
  whitelist — no open redirect).
- **Finish**: after submit, the "You're set." check-mark moment (≈1.2 s, design-system §6.2) runs
  *before* `setOnboardingStatus("completed")`, so the guard doesn't cut it short; then `/chat`.
  With reduced motion: a plain "You're set." for the same time, no draw.
- **"Log out"** stays as a quiet link at the top right of every step.
- **Playwright runs against a mocked API** (`page.route`) so it needs no backend; the live
  walkthrough covers the real backend.

---

## 2. Build order

1. Backend (§3): connect routes → JSON + `return_to`; callbacks handle errors and redirect by
   `return_to`; `GET /integrations/status`; onboarding guards (§3.3); config; tests.
2. `pnpm gen:api` → commit `openapi.json` / `schema.d.ts`.
3. Auth fix (§5): `refreshAccessToken` result type, offline session state, `authFetch`.
4. Onboarding data layer (§6).
5. Wizard UI (§7): shell + step indicator, four steps, finish.
6. Playwright setup + e2e specs (§8), unit tests.
7. Checks, live walkthrough (§9), office updates (§10).

---

## 3. Backend changes

### 3.1 Connect routes return JSON (N-33) + return path
- `GET /integrations/google/connect?return_to=onboarding|settings` and the Notion twin:
  `response_model=AuthorizeUrlRead` (`{authorize_url: str}`), `status_code=200`. Still set the
  state cookie, plus `integrations_return_to` (HttpOnly, Secure, Lax, 600 s). `return_to` is a
  `Literal["onboarding", "settings"]`, default `settings`.
- New schema `schemas/integration_connection.py::AuthorizeUrlRead`.
- Config: replace `FRONTEND_INTEGRATIONS_CALLBACK_URL` and `FRONTEND_NOTION_INTEGRATIONS_CALLBACK_URL`
  with one `FRONTEND_URL` (default `http://localhost:3000`) in the existing frontend settings mixin;
  paths: `onboarding` → `/onboarding?step=<next>`, `settings` → `/settings`. Update
  `backend/src/.env` (and `.env.example`) — set `FRONTEND_URL=http://localhost:3001` locally while
  port 3000 is taken (N-40). `FRONTEND_OAUTH_CALLBACK_URL` (login) is left alone.
- Frontend connect buttons: `GET …/connect?return_to=onboarding` with the token → `window.location.assign(authorize_url)`.

### 3.2 Callbacks: handle denial and errors; redirect by return path
- `code` and `state` become optional; add `error: str | None = None`.
- Every outcome redirects to the frontend (never a JSON error page):
  - success → `<path>` with `connected=google|notion` (Google onboarding path: `?step=telegram`;
    Notion: `?step=goals`);
  - `error` present (denied) → `<path>&integration_error=denied&provider=google|notion`;
  - state mismatch / missing → `integration_error=state`;
  - no/invalid refresh cookie → `FRONTEND_URL/login`;
  - token exchange or provider HTTP error → `integration_error=failed` (logged with
    `logger.exception`).
- Google callback: call `trigger_onboarding_run` **only if** the user's `onboarding_status` isn't
  `completed` (fixes problem 2 in §0).
- Clear both the state and return-to cookies on every outcome.

### 3.3 Onboarding guards (for Skip, and against late runs)
- `POST /onboarding/goals`: allowed when status is `ready`, `pending` or `not_started`; **400 if
  `checked_suggestions` is non-empty and status isn't `ready`** (no suggestions to check), and 400
  if already `completed`. Still clears `onboarding_suggested_goals` and marks `completed`.
- `run_onboarding_ingestion`: its `ready` and `not_started` writes become **conditional on the
  status still being `pending`** (plain SQLAlchemy `update(User).where(User.id == …,
  User.onboarding_status == "pending")`, same style as 1.9's conditional writes — FastCRUD's
  update raises on 0 rows). A user who skipped meanwhile stays `completed`.
- `POST /onboarding/run`: 400 if `completed` ("Onboarding is already finished.").

### 3.4 `GET /integrations/status` (new, `api/v1/integrations_status.py`)
```json
{
  "email":    {"connected": true,  "account": "ada@gmail.com", "connected_at": "…"},
  "calendar": {"connected": true,  "account": "ada@gmail.com", "connected_at": "…"},
  "telegram": {"connected": false, "linked_at": null},
  "notion":   {"connected": true,  "workspace_name": "Ada's", "shared_page_count": 7, "connected_at": "…"}
}
```
`connected` = a row exists with `revoked_at IS NULL`. `shared_page_count` = non-revoked
`notion_shared_page` rows. Schemas in `schemas/integration_status.py`, `response_model` + 200,
tag `integrations`. Health ("reconnect required") is left for F1.7.

### 3.5 Tests
`tests/test_integrations_google.py` / `_notion.py`: connect returns JSON + sets both cookies;
callback success/denied/state/no-cookie/provider-failure redirects; no onboarding re-trigger when
completed. `tests/test_integrations_status.py`. `tests/test_onboarding.py`: Skip while pending
(typed only), 400 for checked suggestions while pending, 400 when completed, `/run` 400 when
completed. `tests/test_integration_jobs.py`: a late run doesn't overwrite `completed`.

---

## 4. New frontend dependencies

- `@playwright/test` (dev) + `pnpm exec playwright install chromium`.
- A small QR code library that renders SVG in the browser (check current options at build time —
  e.g. `qrcode` or `uqr`; MIT, no network calls). Loaded with `next/dynamic` on desktop only.

---

## 5. Auth fix (N-45) — `lib/auth/`

- `refresh.ts`: `type RefreshResult = { kind: "token"; token: string } | { kind: "signedOut" } |
  { kind: "offline" }`. `fetch` rejects → `offline` (token left as-is); non-OK → `signedOut`
  (token cleared). Still single-flight.
- `auth-provider.tsx`: new session state `{ status: "offline" }`; boot maps `offline` to it;
  subscribes to `onlineManager` and re-runs boot once online.
- `redirects.ts`: `offline` behaves like `loading` (no redirect).
- `client.ts` (`authFetch`): on `offline` from the refresh, throw a `TypeError` (what `fetch`
  throws offline), so `errorMessage()`/TanStack treat it as a network error; only `signedOut`
  calls `expireSession()`.
- Tests: boot offline → `offline`, then online → authenticated; mid-session refresh network
  error → no sign-out, request fails as offline; a real 401 still signs out (existing tests).

---

## 6. Onboarding data layer — `src/lib/onboarding/`

- `steps.ts`: `STEPS = ["google", "telegram", "notion", "goals"]`, labels, `firstOpenStep(status,
  integrations)`, `parseStep()`.
- `queries.ts`:
  - `useIntegrationStatus({ pollMs })` — `GET /integrations/status`, `staleTime:
    STALE_TIME.integrations`; Telegram step passes `pollMs: 3000` while waiting.
  - `useOnboardingStatus()` — `queryKeys.onboardingStatus` (already seeded at boot); `refetchInterval`
    5 s while `pending`.
  - `useConnect(provider)` — fetches the authorize URL with `return_to=onboarding`, then
    `window.location.assign`. A plain async call (like login), not a mutation — it can't be
    "held" offline; offline shows the inline offline message.
  - `useTelegramLink()` — `GET /telegram/link`; remembers when it was minted for the 15-minute
    expiry.
  - `useDisconnectNotion()` — for "Disconnect" on the Notion step.
  - `useRetryOnboarding()` — `POST /onboarding/run`.
  - `useSubmitOnboardingGoals()` — `POST /onboarding/goals`; on success invalidates
    `queryKeys.goals.all`. Not paused offline (it's the finishing action; shows an inline offline
    error instead).
  - `useEmailGoalCount()` — `GET /goals?source=email&items_per_page=1` → `total_count`.
- `form-schema.ts`: goals step — `checked: string[]` (indexes of suggestions) + `extra: {title}[]`
  (trimmed, 1–255, blanks dropped).

---

## 7. Wizard UI — `src/components/onboarding/` + `app/onboarding/page.tsx`

**`page.tsx`** keeps the guard and renders `<OnboardingWizard />` full screen (no tab bar).

**`onboarding-wizard.tsx`** — reads `step` from the URL (§1.8), reads `connected` /
`integration_error` once on arrival (shows an inline message, then cleans the URL with
`replace`). Layout: 32rem column, serif wordmark top-left + "Log out" top-right, `StepIndicator`,
the background-read status line (§1.2), the current step, footer with Back / primary action / Skip.

**`step-indicator.tsx`** — "Step 2 of 4" + four segments (done = `--accent`, current = `--accent`
outline, upcoming = `--border`); `aria-label="Step 2 of 4: Connect Telegram"`.

**Step 1 — `google-step.tsx`** "Connect your email and calendar." One sentence on what MyPA reads
(last 14 days + starred, nothing is sent or changed without asking). Button "Connect Google"
(Google mark + text). After return: "Connected as ada@gmail.com ✓" + "Continue". Denied: "Google
wasn't connected. MyPA needs your email and calendar to get started." + the button again.

**Step 2 — `telegram-step.tsx`** "Chat with MyPA on Telegram (optional)." Phone: "Connect Telegram"
(opens the deep link in a new tab). Desktop: QR code + "Or open Telegram on this computer". Then
"Waiting for you to press Start in Telegram…" (spinner) → "Telegram connected ✓". Expiry → "Get a
new code". "Skip for now" always.

**Step 3 — `notion-step.tsx`** "Bring in your Notion pages (optional)." Explains the page picker
and that sub-pages come along (PRD cascade rule). Button "Connect Notion". After return: "MyPA can
now read 7 pages — the ones you picked and the pages inside them. To change this, share or unshare
pages in Notion." + "Looks right" (Continue) + quiet "Disconnect". Denied/failed: message + button.

**Step 4 — `goals-step.tsx`** "What are you working toward?"
- `pending` → waiting card (§1.2); `failed` → Try again; `ready` → checklist of suggestions (title
  + description, horizon as text; checkbox rows, 44px targets) + N-30 note + "Your own goals" with
  one empty field and "+ Add another".
- Primary "Finish" (submits checked + typed; works with zero of each); "Skip for now — I'll add
  goals later" (submits empty typed lists; allowed while pending, §3.3).
- Server errors inline above the footer; the form keeps its state.

**`finish-moment.tsx`** — §1.8 finish: SVG check stroke draw (`stroke-dashoffset`, 600 ms
`--ease-out`) + serif "You're set." fade-in, then `setOnboardingStatus("completed")` and
`router.replace("/chat")`.

**Accessibility:** each step has an `<h1>` (serif) that gets focus on step change; status changes
("Telegram connected", "Suggestions ready") are announced through an `aria-live="polite"` region;
Skip and Back are real buttons; everything works by keyboard.

---

## 8. Tests

**Unit/integration (Vitest + MSW)** — `components/onboarding/*.test.tsx`, `lib/onboarding/*.test.ts`:
- `firstOpenStep` for every combination; unknown `step` → first open step; `step=goals` without
  Google → `google`.
- Google step: connect calls `…/connect?return_to=onboarding` and assigns the URL; `connected=google`
  shows the account and moves on; `integration_error=denied` shows the message.
- Telegram: link fetched, QR on desktop / button on mobile (`useMediaQuery`), polling stops once
  connected, expiry shows "Get a new code".
- Notion: page count text, Disconnect calls the route.
- Goals: pending → waiting card and 5 s polling; ready → checklist; failed → Try again calls
  `/onboarding/run`; Finish sends only checked suggestions + non-blank typed goals; Skip sends empty
  lists; N-30 note shown only when count > 0; finish moment then `/chat`, and status set after the
  animation.
- Auth (§5) tests.

**E2E (Playwright, mocked API, Chromium + a 360px mobile project)** — `web/e2e/onboarding.spec.ts`:
1. New user → `/onboarding` step 1; connect redirects to the (mocked) authorize URL.
2. Returning with `?connected=google` → step 2; skip Telegram and Notion → goals waiting card →
   (mock flips to `ready`) → tick one + type one → Finish → "You're set." → `/chat`.
3. Skip goals while pending → `/chat`.
4. Refresh mid-wizard keeps the step.
`pnpm e2e` script; `playwright.config.ts` starts `pnpm dev` on a free port.

**Backend (pytest):** §3.5.

**Checks:** `pnpm lint`, `typecheck`, `test`, `e2e`, `build`; backend `uv run pytest`, `ruff check`,
`mypy src` (no new errors over the D-07 baseline of 13).

---

## 9. Live verification

Backend `:8000` + ARQ worker, web `:3001`, `FRONTEND_URL=http://localhost:3001` (N-40).

1. `pnpm gen:api` picks up the new routes/schemas; typecheck passes.
2. Sign up → `/onboarding?step=google`. "Connect Google" → the request returns JSON and the browser
   goes to `accounts.google.com` (with placeholder credentials Google shows an error page — expected,
   N-14). Visit the callback by hand with `?error=access_denied&state=x` → lands on
   `/onboarding?…integration_error=denied` with the message (no JSON page).
3. Insert fake `integration_connection` rows (email + calendar) and set `onboarding_status=pending`
   in psql → reload → step 2 with the "Reading…" line; status route shows Google connected.
4. Telegram step: QR on desktop, button at 360px; insert a `telegram_link` row → "Telegram connected
   ✓" within ~3 s.
5. Notion step: insert a `notion_connection` + 3 `notion_shared_page` rows → "MyPA can now read 3
   pages"; Disconnect → `revoked_at` set.
6. Goals step while `pending` → waiting card; set `ready` with 3 sample suggestions → the checklist
   appears within ~5 s; insert one `source=email` goal → the N-30 note says 1.
7. Tick one, type one, Finish → "You're set." → `/chat`; DB: 2 new goals (`conversation`, `manual`),
   status `completed`. Re-run the ingestion job by hand → status stays `completed`.
8. Second user: Skip while `pending` → `/chat`, status `completed`; let the job finish → still
   `completed`.
9. Refresh on each step keeps it; Back works; keyboard-only run-through; 360px layout.
10. **N-45:** DevTools Offline → reload → skeleton + offline banner (not the login page) → back
    online → app loads. **N-44:** sign in, idle 5+ min, reload — record the result.
11. Skipped and reported: the real Google consent + ingestion (N-14, N-12), a real Telegram bot
    (N-22), a real Notion page picker (N-24).

---

## 10. Office updates when built

- `phase-tracker.md`: F1.4 status + verification.
- `decisions-log.md`: sign-off, the §1 answers (logged at plan time), build deviations.
- `open-items.md`: close B-09, N-33, N-45 (and N-44 if settled); update N-34 (status route done);
  keep N-14/N-22/N-24 open.
- `design-system.md` §7.5: the new step order.
- `session-notes.md`.

---

## 11. Not in F1.4

- Settings' integrations section (F1.7) — it gets the status route and `return_to=settings` for
  free.
- Integration health / "reconnect required" badges (F1.7/F1.8).
- Editing suggestions before accepting them.
- Re-running onboarding from Settings.
- A dev-only fake-connect route.
- Telegram re-link edge cases (N-23 — Settings).

# Feature F1.8 — Error, loading & empty states

**Nature:** F1.8 is **cross-cutting, not a screen.** Most of its machinery already exists from F1.1/F1.4/
F1.5/F1.6; the remaining pieces are **built inside the F1.2/F1.3 (chat) and F1.7 (settings) agents**, each
owning the states for its own surfaces (design-system §7.6). This file is the **coverage checklist +
consistency contract** the orchestrator verifies in the final pass — not a separate build agent (a third
agent editing chat/settings files would race the feature agents).

**Branch:** `feature/phase1-frontend`.

## Already built (reuse — do NOT rebuild)
- **Skeletons:** `src/components/ui/skeleton.tsx` + `shell-skeleton`, `OnboardingSkeleton`, `AuthSkeleton`,
  `CalendarSkeleton` (pulse via `--animate-pulse`). Pattern: shape like the real content.
- **Mutation-error toasts:** global `MutationCache.onError` in `src/lib/api/query-config.ts` auto-toasts
  every mutation failure unless `meta: { inlineError: true }`. Sonner `<Toaster/>` mounted in `providers.tsx`.
- **Empty states:** `src/components/empty-state.tsx` (`<EmptyState icon title>sentence</EmptyState>`) — used
  by tasks/goals; chat & settings reuse it.
- **Offline / waiting-to-send:** `src/components/offline-banner.tsx` + the tasks/goals "Waiting to send"
  pending-label pattern (`src/components/pending-label.tsx`, `usePendingTasks`).
- **Errors:** `src/lib/api/errors.ts` (`errorMessage`, `isNetworkError`); form-root inline errors.

## Coverage checklist (per design-system §7.6 + PRD §7) — where each lands
| Item | Owner | Status to verify |
|---|---|---|
| Chat history loading skeleton (3 alternating message shapes) | F1.2 slice 6 | shaped, not a spinner |
| Chat empty state ("Nothing yet." — serif + one sentence) | F1.2 slice 6 | via `EmptyState` |
| Tasks / Goals empty states | done (F1.5/F1.6) | present |
| Settings loading skeleton | F1.7 | section/row placeholders |
| **SSE "Reconnecting…" banner** (after 3 s drop, slides down, clears silently) | F1.3 slice 5 | **new** — same slot/timing as offline banner |
| Mutation-failure toasts (task/goal/integration/toggle edits) | global, done | fires everywhere; verify settings toggles use it |
| Offline banner + waiting-to-send (3 s, `--warning-soft`, optimistic at 70% opacity) | done + F1.2 (chat bubble) | chat bubble waiting-to-send at 70% opacity is **new** |
| **Integration "Reconnect required" badge** (`--warning` dot + Reconnect on the Settings row) | F1.7 | **new** |
| **Integration-disconnected system message** in the chat feed (one-time, centered, Settings link) | F1.2 slice 6 | **new** — PRD §7 ("not silently invisible") |
| Full-page error only when a whole route can't load | reuse pattern | no new work |

## The orchestrator's final consistency pass (after F1.2/F1.3 + F1.7 land)
1. Every new surface has a loading skeleton (no bare spinner for primary content) and a distinct empty state.
2. The "Reconnecting…" banner and the offline banner share one slot/timing and never both show noisily.
3. All mutation failures toast (or inline where chosen) — no silent failures; drafts/forms survive errors.
4. Tokens only (no raw hex / arbitrary Tailwind values); `cn` from `src/lib/utils.ts`; serif only where
   the design system allows (empty-state headline, briefing/onboarding).
5. a11y: `role="log"`/`aria-live` on the feed, accessible names on messages + pills, visible focus rings,
   44px touch targets, `prefers-reduced-motion` respected.
6. The integration-failure badge (Settings) and the one-time chat system message both fire off the same
   health signal and agree.

## Risk
- F1.8's only standalone-new pieces are the **SSE reconnect banner**, the **chat waiting-to-send bubble**,
  the **reconnect badge**, and the **chat integration-disconnected system message** — all owned by the F1.2/
  F1.3 and F1.7 agents, so there is no separate F1.8 build. The risk is a *gap* (a surface missing its
  state), which the final checklist pass catches.

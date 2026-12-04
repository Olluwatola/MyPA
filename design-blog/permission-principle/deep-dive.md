# The permission principle, in full

*Technical deep-dive · MyPA design blog*

Companion to the [narrative](narrative.md). How "an agent acts only with the acting user's
permissions, over their own data" is actually enforced — and why it's a structural property, not a
prompt instruction.

## The principle, verbatim

From engine #1's review, recorded as a rule for *all* engines (primitive #8, "Permissions"):

> Every agent action runs with **only the permissions of the user it acts on behalf of, and only
> over that user's own data.**

The review then checked each of the ten engines against it. Every one passed "fine as-is" on
primitive #8 — not because we hardened them, but because the property was already structural. That's
the tell that you've put a boundary in the right place: new components get it for free.

## Where the user identity is fixed

The load-bearing claim is: **the model never chooses the user.** Concretely, the `user_id` is bound
by the harness *before* the model runs, at the job boundary.

A chat reply is an ARQ job: `run_chat_reply(ctx, user_id, conversation_id)`. The `user_id` comes from
the authenticated request that enqueued it, not from anything the model emits. By the time the agent
loop starts, the user is already decided and immutable for the life of that run. The model's entire
influence is over *what reply to generate* and *which tools to call* — never *for whom*.

The same is true of every other engine:

- **Extraction** runs over a specific conversation/email/calendar record that the ingestion pipeline
  already tied to a user.
- **Notion classification** runs with the `user_id` of the webhook's tenant.
- **Briefing / field-guess** engines are enqueued per-user by scheduled jobs.

In no engine does a model output name, choose, or alter the user. The identity is an *input* to the
run, fixed upstream.

## Tools are scoped closures, not open queries

The second half is that every tool the agent can call is already bound to that fixed `user_id`. The
model is handed a toolset that can only ever touch one user's data, because the `user_id` is closed
over when the tools are constructed — it isn't a parameter the model fills in.

So the tool the model sees as "search tasks" is, underneath, `search_tasks(query)` → a CRUD call that
*always* carries `user_id=<the fixed id>`. There is no argument the model can supply to search a
different user, because the user isn't in the tool's surface at all. The model's JSON tool-call can
be anything; the set of users it can reach is exactly one.

This is why primitive #8 is "fine as-is" everywhere: the capability to cross tenants was never
granted, so there's nothing to revoke or guard.

## The foundation underneath: tenancy by construction

The agent-level guarantee rests on a product-level one that predates the AI work. Every table with
user data carries a `user_id`, and the data-access layer (FastCRUD instances, one per model) is
scoped by `user_id` **by default** — tenant isolation is enforced at the CRUD layer, not left to each
handler to remember. There is **no cross-tenant addressability** anywhere, stated as a hard
non-functional requirement, not a target:

- every user-data table indexed + tenant-scoped by construction;
- no LLM prompt ever mixes context across tenants;
- one shared Telegram bot serves all users, but per-user identity is resolved by a chat-id link, so a
  message is always attributed to exactly one user before any engine sees it.

The permission principle is the statement that *the AI layer is not an exception to this.* An agent
is just another caller of the same scoped CRUD layer. It gets precisely the data access a
logged-in user gets — no privileged wide read because it's "the assistant."

## What the principle forecloses

Because scope is fixed upstream and tools are pre-scoped, several whole categories of risk never
arise:

| Risk | Why it can't happen |
|---|---|
| Cross-tenant read/write | No tool accepts a user id; CRUD is scoped by default |
| Privilege escalation | No admin/all-users tool is in the agent's toolset |
| Prompt-injection widening scope | Scope is set outside the conversation; no in-conversation text can change *whose* data or *what class* of action |
| Model "deciding" to act on another user | The user is an immutable input to the run, not a model output |

Note the sharp line this draws for an assistant that ingests untrusted content (emails, Notion, chat
from other channels): that content can influence **what the agent says and suggests** — that's the
product working — but it can never influence **whose data the agent touches or what authority it
has**, because those aren't decided in the conversation at all. Influence over content; zero
influence over authority.

## Verification's role (the complementary control)

Permissions bound *what can be reached*; they don't by themselves stop the agent from doing a wrong
(but in-scope) write. That's a separate control: write tools go through a user-confirm/preview
guardrail, and the agent verifies a tool action actually succeeded before the reply claims it did.
Those live in the verification and UI primitives, not this one. The permission principle's job is
narrower and absolute: whatever the agent does, it does as *this* user, over *this* user's data,
full stop.

## The through-line

The engineering lesson is anticlimactic on purpose: an AI agent doesn't need a new security model. It
needs the oldest one — least privilege — applied by making identity and scope **properties of the
harness**, set before the model runs and unreachable from inside the conversation. Do that, and the
model's intelligence, confusion, and susceptibility to a crafted prompt all become irrelevant to the
question of *what it's allowed to touch.* The answer was decided before it said a word.

---

*Sources: `dumpbox/engine-review-fixes/engine-1-extraction.md` (primitive #8 principle),
`project-manager/project-context.md` §5/§8 (tenancy by construction), `core/chat/jobs.py`
(`run_chat_reply` user binding).*

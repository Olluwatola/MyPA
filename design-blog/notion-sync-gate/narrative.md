# How we read a Notion page without burning money on it

*Portfolio narrative · MyPA design blog*

## The problem nobody warns you about

MyPA is a personal assistant that watches the places you already keep your commitments —
your email, your calendar, and your Notion — and quietly turns them into tasks and goals. Notion
was the one that scared us.

Email and calendar are tidy. An email arrives, you process it once, you're done. A calendar event
has a start and an end. Notion is different: it's a living document. Someone opens a page, fixes a
typo in a heading, adds a sentence to a paragraph, checks a box, reorders a list, and closes the
tab. Every one of those is an "edit." And the obvious way to keep up — *re-read the page and ask the
model what changed* — is a trap. A model call is slow and it costs money. If we ran one on every
keystroke's worth of change, a single afternoon of someone tidying their notes would cost more in
LLM calls than the feature is worth, and it would be slower than useless.

So the real question was never "how do we classify a Notion block into a task?" The model is good at
that. The real question was: **how do we avoid asking the model at all, almost every time?**

## The insight: most edits aren't worth a thought

We started by being honest about what actually happens to a Notion page. The overwhelming majority
of edit events are noise, from our point of view:

- **Nothing we track changed.** Notion tells us a page was "updated," but the block we care about
  wasn't touched — someone edited a different paragraph.
- **A trivial change.** A typo fix, a capitalization, a comma. The text is *technically* different
  but means exactly the same thing. "Call the dentist" and "Call the dentist." are the same task.

Only a tiny fraction of edits are a *meaningful* change — new text that might be a new commitment, or
a real rewrite of something we're already tracking. That's the only case worth a model call.

Once you see it that way, the design writes itself. Don't build one smart step. Build a **gate** with
cheap checks in front and the expensive check at the very back, and make almost everything die before
it reaches the back.

## The three-stage gate

Every changed block runs a gauntlet. Each stage is cheaper than the one after it, and each one's job
is to throw the block away so the next stage never runs.

**Stage 1 — the timestamp check (free).** Notion stamps every block with its own
`last_edited_time`. We remember the last one we saw. If it hasn't moved, the block didn't change —
stop immediately. No fetch, no comparison, nothing. This alone kills the "someone edited a different
paragraph" case, which is most of them.

**Stage 2 — the fingerprint check (cheap, no model).** For blocks that *did* change, we compare the
new text against a stored **SimHash** fingerprint of the old text. SimHash isn't a normal hash. A
normal hash (like MD5) changes completely if you change a single character — it can only tell you
"identical or not," which is useless here, because every real edit is "not identical." SimHash gives
you a *distance*: a typo scores as "basically the same," a rewritten sentence scores as "far." If the
distance says the edit was trivial, we update our fingerprint and stop — **still no model call.**

**Stage 3 — classification (the expensive one, now rare).** Only a block that changed *and* changed
meaningfully reaches the model. And because the first two stages have done their job, by the time we
pay for a model call, we're almost always paying for something that genuinely deserves one.

The shape of the whole thing is the point: **free check, cheap check, expensive check — and the
expensive one barely ever runs.**

## Stop polling. Wait to be told.

There's a second decision hiding underneath the gate. We never scan Notion on a timer. Polling
everyone's pages "just in case" is exactly the kind of blind, constant work we were trying to avoid.
Instead the read path is **event-driven**: Notion sends us a webhook when a page changes, and that's
the only thing that wakes the gate up.

But webhooks aren't guaranteed — one can get lost. So we have a safety net, and even the safety net
refuses to be a blind sweep. We only reconcile a page **just in time** — right before we're about to
do something for that user anyway, like generate their morning briefing — and only for users who've
actually been active in the last 30 days. A dormant account costs us nothing until the day its owner
comes back, and then we reconcile once, on demand.

## Paying for context once, not once per block

When a block *does* reach the model, it needs the surrounding page as context to classify well. The
naive version re-sends the whole page to the model for every single block — so a page with ten
changed blocks pays for its own context ten times. In a later rebuild we moved that work to the
*event* boundary: we summarize an oversized page **once** when the edit event arrives, and hand that
same ready-made context to every block underneath it. Context is a fixed cost per event, not a tax
per block.

## Writing back without an infinite loop

Notion sync goes both ways — we can tag a block or tick its checkbox — and two-way sync has a classic
failure mode: our write looks like a user edit, which fires a webhook, which triggers our gate, which
triggers another write, forever. We avoid it the boring, reliable way: **check before you write.** We
never write blindly; we look at the current state first and only act if the thing actually needs
changing. The loop never starts.

## What we chose *not* to solve

The honest part of any design is the corners you cut on purpose:

- **Completion is block-level.** A Notion checkbox lives on the block, so if one block maps to three
  tasks, the box only ticks when *all three* are done, and ticking it in Notion completes all three.
  There's no way to show "two of three done" with one checkbox, so we didn't pretend there was.
- **A task written as a heading gets skipped** on a fresh page, because our cheap pre-filter drops
  headings before the model sees them. We decided a missed heading-task was rarer than the cost of
  classifying every heading, and left a note to revisit if real users prove us wrong.
- **We never store your raw Notion text.** Only a distilled summary, an embedding, and a tiny
  watermark (the timestamp and the fingerprint). The fingerprint is enough to detect the next change
  without us keeping a copy of your notes.

## The lesson

The interesting engineering in an AI feature usually isn't the AI. It's everything you build *around*
the model to keep from calling it. A free check, then a cheap check, then the expensive one — and a
read path that waits to be told instead of asking constantly — turned a feature that could have
quietly bankrupted us into one that mostly costs nothing at all.

---

*Next: the [technical deep-dive](deep-dive.md) — the actual stages, the watermark schema, the
batched classification call, and the 1.10.10 rebuild that folded the new-page path into the same
classifier.*

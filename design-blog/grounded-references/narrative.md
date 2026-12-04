# Make the assistant show its work, or it doesn't get to make the claim

*Portfolio narrative · MyPA design blog*

## The failure that erodes trust fastest

Every morning MyPA writes you a briefing: here's what changed, here's where I'd spend your day. It's
one of the assistant's most visible moments, and it's exactly the kind of moment where a language
model can quietly lie. Not maliciously — a model will cheerfully tell you "your Q3 planning doc got a
new comment" when nothing of the sort happened, because the sentence is plausible and plausibility is
what models optimize for. It *sounds* like a true thing about your day.

One hallucinated briefing bullet does more damage to trust than ten helpful ones build. The instant
you catch the assistant confidently referring to a meeting that isn't on your calendar, you stop
believing all of it — and you're right to. So the briefing had a problem we had to solve head-on:
**how do you stop an assistant from making a claim it can't back up?**

## The usual answer, and why it's not enough

The obvious move is to tell the model not to lie. "Only mention real items. Never invent a task.
Ground every statement in the user's actual data." We do that — the prompt says it plainly. But a
prompt instruction is a *request*, and the whole problem is that the model sometimes ignores requests
without knowing it's doing so. A rule the model is asked to follow is only as reliable as the model,
and "as reliable as the model" is precisely the bar we were trying to clear.

We needed something that didn't depend on the model's cooperation.

## The rule: every claim carries a receipt, and we check the receipt

So we changed what the model is required to *produce*. It's not enough for the briefing to say "start
with the client invoice." Every direction it suggests, and every "what changed" bullet, has to come
attached to a **reference** — a pointer to the specific real task, goal, or meeting the claim is
about. A statement without a reference isn't allowed to stand.

That alone would just move the lie: a model that invents a meeting can invent a reference to go with
it. So the second half is the part that actually works: **the code checks every reference the model
hands back against the real items that were fed into the call, and silently drops any the model made
up.** The briefing engine knows exactly which tasks, goals, and events it put in front of the model.
If the model points at one of those — fine, it's real, it stays. If the model points at an id that
wasn't in the input, that reference is discarded. The model cannot reference an item the user doesn't
have, because we don't take its word for what the user has — we already know.

The effect is that the model's imagination is boxed in by the facts we gave it. It can choose *which*
of your real items to highlight and *how* to describe them, but it cannot conjure a new one into
existence and dress it up with a citation, because the citation gets validated against reality and
thrown out if it fails.

## The bonus: the receipt is also a link

Here's the nice part. Once every claim is tied to a real item the user owns, that tie is useful to
the user, not just to us. In the app, each reference renders as a **clickable deep link**. The
briefing says "you've got a clear stretch before your 11:00 standup" and the words *11:00 standup*
are a link straight to that calendar event. "Pick up the client invoice" links to the actual task.

So the anti-hallucination mechanism and the best feature of the briefing turn out to be the same
thing. The constraint that keeps the model honest — *every claim must name a real item* — is exactly
the data you need to let the user click from a suggestion to the thing it's about. We got
trustworthiness and a better interface out of one decision.

## The same idea, everywhere a model asserts something

Once we had the pattern, it spread to every engine that makes a judgment the user has to trust:

- When the assistant **prioritizes a task** — marks it urgent — it has to attach a short grounded
  reason: "high — competes with the invoice due the same day." The reason isn't decoration; it's the
  model being forced to point at *why*, which both makes it checkable and lets you correct it when
  it's wrong.
- When it **guesses a goal's horizon** — short-term vs long-term — same thing: "long-term — no date
  set and an ongoing aim."

In each case the move is identical: the model doesn't just get to output a verdict, it has to output
a verdict *plus its basis*, and the basis is tied to real data or shown to the user so they can judge
it. An assistant that has to show its work is an assistant that can be caught — and one that can be
caught is one you can actually trust.

## The lesson

You can't make a language model stop hallucinating by asking it nicely. What you *can* do is change
the shape of what it's allowed to return, so that an unsupported claim is structurally invalid rather
than merely discouraged. Require a citation for every assertion, then validate the citation against
the facts you already hold and drop the ones that don't check out. The model's fluency stops being a
liability, because fluency can no longer invent a source — it can only describe the sources that are
really there.

And the same constraint that keeps it honest hands the user a click-through to the truth. Grounding
isn't a tax on the feature. It *is* the feature.

---

*Next: the [technical deep-dive](deep-dive.md) — the `SourceRef` schema, the validate-and-drop step,
and how the briefing, prioritization, and horizon engines all share the same grounding contract.*

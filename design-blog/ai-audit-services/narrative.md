# "Why did you do that?" — making an AI assistant answer for itself

*Portfolio narrative · MyPA design blog*

## The question you have to be able to answer

MyPA does things on your behalf. It reads your email and creates a task. It looks at your calendar
and suggests how to spend a free hour. It reclassifies a Notion block and quietly files it under a
goal. Most of the time it's right, and you never think about it.

But the day it's *wrong* — it created a task you never asked for, or it read something it shouldn't
have — the only question that matters is **"why did you do that?"** And an assistant that can't
answer it is not trustworthy, no matter how good its suggestions are. We decided early that
auditability wasn't a nice-to-have bolted on at the end; it was a product requirement, stated
alongside the features themselves.

The hard part isn't deciding to log. It's deciding *what* to log — because the naive answer, "log
everything," is exactly the wrong one for an assistant that handles someone's private life.

## Four questions, four logs

When we reviewed every AI engine in the system, we kept asking the same four questions about each
one, and they turned out to be four *different* logs with four *different* rules. This is now a
standing checklist: whenever we plan anything that calls a model, we go through all four and say,
for each, either how it applies or why it doesn't.

**1. What did the AI decide and do?** Every time an engine runs, we record what it concluded and
which actions it took — which tools it called, whether each succeeded, how many steps it took,
whether its answer went through a verification pass, and which version of the prompt produced it.
This is the trace you walk when a task appears out of nowhere: *the chat agent, on this turn, called
`create_task` and it succeeded, running prompt version v3.* 

**2. When did the AI read your personal records?** Separately, every time an engine *reads* your
data to work on it — your conversation, an email, a calendar, a Notion page — we record that it
happened: which engine, which user, what kind of source, and why. This is the access trail. It
answers "what did it look at," which is a different question from "what did it do."

**3. Did it redact anything?** Some AI systems strip out personal details before sending text to a
model, then put them back afterward. If you do that, you have to audit it — a de-identification step
that silently fails is a privacy leak. *MyPA doesn't have that step* — it's a single-user assistant
working over that one user's own data, so there's nothing to de-identify. But we don't skip the
question silently. We write it down: **not applicable, and here's why.** Naming the thing you're not
building is part of the discipline; a gap you never mentioned looks identical to a gap you forgot.

**4. How much did it cost?** Every model call spends money, and we meter it: tokens and cost per
call, per user, per day. Not just for a bill — for a *limit*. There's a daily cap, and when you hit
it the assistant refuses new work with a clear error rather than quietly running up a tab.

## The rule that makes the logs safe: metadata, never content

Here's the decision that matters most. Every one of these logs stores **what happened, never what
was in it.** The decision log knows the agent called `create_task` — it does *not* store the task's
text or the message that prompted it. The access log knows the extraction engine read conversation
`abc-123` — it does *not* store a word of that conversation.

That sounds like a limitation. It's the opposite. A log that copies your private content *is itself*
a second copy of your private data to secure, leak, and eventually delete. By storing only the
shape of what happened — ids, outcomes, counts, timestamps — the audit trail can be permanent and
append-only without ever becoming a privacy liability. You get a complete, tamper-resistant record
of the assistant's behaviour *and* none of your actual words live in it.

So the logs are structured exactly like receipts, not transcripts. A receipt proves a transaction
happened, who was party to it, and when — without reproducing the conversation that led to it.

## The cost cap as a safety feature, not an accounting feature

The budget log deserves a second look, because we almost built it as pure bookkeeping and then
realized it was really a safety mechanism. An AI assistant with tools can, in a bad loop, call
itself into a very large bill very fast. A hard daily cap turns "unbounded worst case" into
"bounded, known worst case." When the cap is hit, work already in flight finishes — we don't rip a
reply in half — but *new* calls are refused with an honest error the user can see. It's the
difference between a system that can surprise you with a number and one that can't.

## What this buys us

- When a task, suggestion, or classification is questioned, there's a real trace to walk — tools,
  outcomes, prompt version — not a shrug.
- The access trail and the decision trail are *separate*, because "what it read" and "what it did"
  are separate questions and you often need one without the other.
- Every trace is permanent and append-only, and *safe* to keep that way, because none of it contains
  your content.
- The assistant's spending is bounded by design, and the cap fails loud.
- And the one log we don't build — redaction — is written down as deliberately absent, so nobody
  later mistakes a decision for an oversight.

The lesson we keep relearning: trustworthy AI isn't only about the model being right. It's about the
system being *accountable* when the model is wrong — and doing that without turning the audit trail
into one more pile of your private data someone has to guard.

---

*Next: the [technical deep-dive](deep-dive.md) — the three tables, the metadata-only schemas, the
cap gate that runs before the provider call, and why the budget ledger writes outside your
transaction.*

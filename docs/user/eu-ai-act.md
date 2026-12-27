---
title: "EU AI Act"
summary: What the AI Act asks of someone running an agent, and what MATE does and does not do about it.
audience: user
order: 170
covers:
  - shared/utils/ai_disclosure.py
  - shared/utils/content_marking.py
  - shared/utils/audit_service.py
  - server/widget_routes.py::_agent_disclosure
  - shared/utils/tools/image_tools.py
  - shared/utils/memory_extraction.py
  - shared/utils/handoff.py
---

# EU AI Act support in MATE

**MATE cannot make you compliant, and this document does not claim it can.**
Obligations under the AI Act attach to the *provider* and the *deployer* of an AI
system. MATE is a tool you use to build and run one. What it does is make the
defaults point the right way and produce evidence you can hand to someone who
asks for it.

Nothing here is legal advice. Have the wording reviewed before you rely on it.

## What applies, and when

| Obligation | Article | Applies from |
|---|---|---|
| Prohibited practices | Art. 5 | 2 February 2025 |
| AI literacy | Art. 4 | 2 February 2025 |
| General-purpose AI models | Art. 51–55 | 2 August 2025 |
| Transparency, deployer-facing | Art. 50 | **2 August 2026** |
| Marking of synthetic content | Art. 50(2) | **2 December 2026** |
| High-risk, standalone (Annex III) | Art. 8–15, 72–73 | 2 December 2027 |
| High-risk, embedded (Annex I) | Art. 8–15 | 2 August 2028 |

The high-risk dates were moved by the Digital Omnibus, in force 27 July 2026,
from August 2026 to December 2027. The Art. 50 dates were **not** changed. These
have moved once and can move again — check before relying on them.

## Art. 50: telling people they are talking to an AI

A person interacting with an AI system must be informed of that, unless it is
already obvious to a reasonably well-informed person.

MATE shows a disclosure on every public chat surface — the embeddable widget and
a standalone build — because those are the cases where it is *least* obvious: the
widget is embedded in someone else's site and styled to match it.

### Configuring it

Two fields on each agent, in the agent form:

| Field | Effect |
|---|---|
| **AI Disclosure** | The wording shown. Leave empty for the default, or write your own to translate it |
| **Reason for not disclosing** | Filling this in **hides** the notice and records why |

There is deliberately no on/off switch. Disclosure is on unless the waiver field
holds a reason, so the decision to switch it off and the record of why it was
switched off are the same field and cannot come apart. A reason shorter than ten
characters is refused — "n/a" is not a justification anyone could review later.

Setting or clearing a waiver writes its own `audit_logs` entry
(`agent.disclosure_waived` / `agent.disclosure_restored`), separate from the
generic `agent.update`, so the decision is findable.

### Where it appears

- **Widget** — a persistent line above the input, not part of the greeting, so it
  stays visible once the conversation starts.
- **Standalone builds** — always shown. There is no dashboard behind a standalone
  export, so `MATE_AI_DISCLOSURE` can translate the wording but cannot remove it.
- **Work Room** — not shown. It sits behind a dashboard login, where the person
  chatting knows what MATE is; this is the "already obvious" case in Art. 50(1).
  If you disagree with that reading for your deployment, raise it — it is a
  judgement call, not a technical limit.

### Deliberate failure behaviour

If the agent row cannot be read when a widget renders, MATE shows the **default
disclosure** rather than nothing. A widget that quietly stops disclosing because
a query failed is precisely the outcome the Article is written against.

The disclosure is read from the agent on every render and is never stored in
`widget_config`. That blob is editable through the widget admin API by whoever
embeds the widget, and the notice is not theirs to remove.

## Art. 50(2): marking generated content

From 2 December 2026, synthetic image, audio, video and text must be marked in a
machine-readable form so it can be detected as artificially generated.

Images generated or edited through MATE's image tools carry an XMP packet declaring the
IPTC digital source type
`http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia` — the
same marker the major image generators write, so anything that already reads
provenance metadata will read MATE's. The description field reads "AI-generated image for prompt: …",
cut to 300 characters and XML-escaped.

The marker is written **before the artifact is saved**, so every stored copy and
every URL served from it carries the same bytes. Every image model goes through
the same generation path, so every generated PNG is marked.

### What this is and is not

It is a **marker, not a signature**. It states provenance to anything that reads
the file; it does not prove it, and re-encoding the image strips it. C2PA adds
cryptographic signing on top and is the natural next step, but it needs a signing
identity that MATE has no way to provision on your behalf.

Marking is written directly into the PNG rather than through an imaging library,
because a PNG text chunk is less code than the dependency would be. If anything goes wrong, the original image is returned unchanged and
the failure is logged: an unmarked image is a compliance gap, but a corrupted one
is a broken product, and the gap is the recoverable failure.

Formats other than PNG are passed through unmarked, with a warning. Most image
models return PNG, but some return JPEG or WebP; if marking matters for you, pick a
model that returns PNG, or ask for it where the provider takes the parameter
(`"output_format": "png"` for OpenAI's GPT Image models). If MATE grows
audio or video generation, they need their own marking — this covers what it
generates today.

## Conversations sent to a judge

With [online evals](evals.md#score-real-conversations) turned on for an agent, a share
of its finished conversations is sent to a judge model to be scored. That includes what
widget visitors wrote. The judge runs on the agent's workspace key, and for an agent
whose model group keeps calls on your own servers, a judge outside them is not called.
If your users are told who processes their conversations, name the judge's provider
too. Online evals are off unless you turn them on for an agent.

## How long conversations are kept

Conversations are personal data as soon as people write about themselves, and MATE keeps
them until someone deletes them, unless you set a time. If you tell people "we keep your
messages for 30 days", set it: per agent, or for the whole workspace
([How long conversations are kept](conversation-retention.md)). Three things to know
before you promise a time:

- It counts from the last message, so an ongoing Telegram or WhatsApp chat is kept whole
  for as long as the person keeps writing.
- Usage and cost records stay, with the user's id and without the text, and so do audit
  entries. Usage can have [a time of its own](usage-and-audit.md#how-long-usage-is-kept). Facts of long-term memory have a time of their own.
- Copies at the model's provider, in Slack, Telegram or WhatsApp, in LangSmith and in your
  backups are not touched.

Each automatic deletion is written to the audit log as `conversations.expire`, with the
agent and the number of conversations. Deleting older conversations by hand, on
**Session Tracking**, is written as `conversations.delete`, with who did it.

An app that uses the OpenAI-compatible API can ask that a conversation isn't kept at all,
with `"store": false`: MATE deletes it once it is answered. The same usage records stay and
the same copies elsewhere aren't touched, and the audit log has no entry for it. See
[Conversations that are not kept](../dev/openai-compatibility.md#conversations-that-are-not-kept-store-false).

## Long-term memory of people

An agent with [long-term memory](long-term-memory.md) on keeps short facts about the
people it talks to, such as "Is vegetarian.", and gives them to its model in later
conversations. This is personal data, and the people it is about may ask what is kept.
What MATE does:

- **What is stored:** facts the person said about themselves, one short sentence each,
  at most 100 per person and agent. Not the conversation, not what a tool or a page
  said, nothing that looks like a password, key or card number, and nothing the agent's
  output guardrails block. The person is kept as a code made from who they are, never by
  name or id.
- **Who is remembered:** signed-in users, the users an app names, widget visitors by
  the id their browser keeps, and people on Slack, Telegram and WhatsApp by their id
  there. Anonymous visitors, triggers and A2A calls never.
- **For how long:** 180 days after a fact was last said or confirmed, unless the agent's
  settings say otherwise. Then it is deleted.
- **Who reads the conversation:** after a conversation ends, a model reads it to pick
  the facts. It is the memory settings' model, else the agent's own, on the workspace's
  key. Its provider gets the conversation's text, as the agent's own provider does.
  With `KNOWLEDGE_EMBEDDING_MODEL` set, the facts go to that model's provider too. See
  [What leaves your server](what-leaves-your-server.md).
- **Seeing and deleting:** the workspace's admins see and delete them on the agent
  page's **Memory** tab. The person sees and deletes what the agent they talk to keeps
  of them with `/memories` and `/forget`, in the widget, Slack (once the two commands
  are [set up](slack.md#what-the-agent-keeps-about-you)), Telegram and WhatsApp. For an
  app signed in as them, or the app that names them, the server has routes
  ([A client's contract](../dev/client-contract.md#memories)). Deleting a
  user, a widget key or the agent deletes theirs. Every deletion is written to the
  audit log as `person_memory.delete`, without the facts.

What MATE doesn't do: it doesn't tell people that the agent remembers them, nor that
`/memories` and `/forget` exist. If you turn memory on, say both where you tell people
they are talking to an AI, and name the provider of the model that reads the
conversations. Memory is off unless you turn it on for an agent.

## When a person answers instead of the agent

An agent with [hand-over](handoff.md) on can pass a conversation to a person of your
team. The person chatting then talks to a human for a while, and Art. 50 is about
knowing whether it is an AI that answers. What MATE does:

- **The person is told.** When the conversation is passed on, they get a notice
  naming the team ("Your message was passed on to Support team. A person will answer
  here."), and another when the agent answers again or no one came.
- **A person's answer is marked as a person's.** In the widget it carries the team's
  name (or the operator's) and "a person from the team", in its own colour; in Slack,
  Telegram and WhatsApp, "(a person from the team)". The AI disclosure above the
  widget's input stays, since the agent answers again later.
- **The same guardrails.** An operator's answer passes the agent's output guardrails,
  as the agent's own do, so a rule that keeps personal data out of answers holds for
  the team too.
- **A record.** The audit log has each hand-over, who took it, each answer (without its
  text) and who handed it back, under the operator's name.
- **Not remembered as the person's.** Long-term memory and the user profile leave out
  what the operator wrote.
- **A summary for the team.** Unless the agent's settings turn it off, a model
  summarizes the conversation for the inbox, on the workspace's key; its provider gets
  the conversation's text. See [What leaves your server](what-leaves-your-server.md).

A hand-over is not, by itself, the human oversight Art. 14 asks of high-risk systems:
the person answering doesn't see or stop what the agent does in other conversations.

## What MATE does not do

- It does not perform a conformity assessment or produce a declaration of conformity.
- It does not decide whether your system is high-risk.
- The audit log is *evidence toward* Art. 12 record-keeping, not compliance. Its
  entries are never edited; they are deleted only by the retention period
  (`AUDIT_RETENTION_DAYS`, off by default), as
  [Usage and audit](usage-and-audit.md) describes.

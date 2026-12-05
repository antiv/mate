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

Images generated through MATE's image tools carry an XMP packet declaring the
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

## What MATE does not do

- It does not perform a conformity assessment or produce a declaration of conformity.
- It does not decide whether your system is high-risk.
- The audit log is *evidence toward* Art. 12 record-keeping, not compliance. Its
  entries are never edited; they are deleted only by the retention period
  (`AUDIT_RETENTION_DAYS`, off by default), as
  [Usage and audit](usage-and-audit.md) describes.

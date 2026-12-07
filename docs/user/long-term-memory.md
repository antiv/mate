---
title: Long-term memory
summary: Let an agent remember short facts about each person it talks to, across conversations, and for how long.
audience: user
order: 41
covers:
  - shared/utils/person_memory.py
  - shared/utils/memory_extraction.py
  - shared/callbacks/memory_recall_callback.py
---

# Long-term memory

An agent with long-term memory remembers short facts about each person it talks to,
such as "Prefers answers in Serbian." or "Is vegetarian.", and is given them in that
person's later conversations. Each person's facts are their own: the agent is never
given one person's facts in a conversation with another.

It is off for every agent until you turn it on.

## Turn it on

1. Open the agent's page from **Studio → Agents**.
2. Open the **Long-term memory** section and tick **Remember the people this agent
   talks to**.
3. **Save** the agent.

The settings are part of the agent: they get a version like any other change, and go
with its copies, exports and templates.

| Field | What it does |
|---|---|
| **What to remember** | Optional. Tells the model that picks the facts what matters to this agent, such as "Dietary preferences and the city they live in." At most 1,000 characters. |
| **Keep for (days)** | How long a fact is kept after it was last said or confirmed: 1 to 3,650 days, 180 when empty. |
| **Model** | The model that reads the conversations. Empty: the agent's own model. An agent with its own **Model endpoint** needs one here, or nothing is remembered. |

Set it on the root agent, the one people talk to. Its sub-agents are given the root
agent's memories, and their own section only says so.

## What happens

- **After a conversation.** Once a conversation has been quiet for 30 minutes, a model
  reads it and keeps, changes or removes the person's facts. A conversation the person
  comes back to is read again, from where it was left. The model's tokens are counted
  under the agent in **Usage**, and toward its budgets.
- **What is kept.** Only short facts the person said about themselves. Never a
  password, a card number, a key or anything that looks like a secret, whatever **What
  to remember** says. The agent's output guardrails check each fact too. A person has
  at most 100 facts per agent; past that, the oldest go.
- **In a later conversation.** Before the agent answers, up to 10 of the person's facts
  are added to its instructions: those closest to what the person just wrote first.
  They are marked as facts the person gave, not as instructions.

## Who is remembered

Only people the agent knows by an id:

- users who sign in to MATE, in the Work Room or MATE Workroom;
- the users an app names when it calls the agent with a token (see
  [Personal access tokens](personal-access-tokens.md)). An app's token that names
  nobody is its owner, so an app that serves many people must name each one, or they
  are one person to the agent;
- [widget](widget.md) visitors, by the id their browser keeps. In another browser, or
  after clearing it, they are a new person.

Nobody else is remembered: widget visitors without an id, triggers, Slack, A2A calls and
evals.

## Change or turn it off

- **A new number of days** applies to the facts already kept: when you save, each one
  expires that many days after it was last said or confirmed. With a shorter time, the
  facts past it are no longer given to the agent, and are deleted within minutes.
- **Turning it off** stops both: nothing new is kept and the agent is given nothing.
  The facts already kept stay until they expire, and come back if you turn it on again
  before then.

There is no page yet that lists the facts an agent keeps, or deletes them before they
expire.

## Where the conversation goes

The model that picks the facts reads the conversation, so it goes to that model's
provider, as it does for the agent's own replies. When the agent's model is in a
[model group](model-groups.md#own-servers-only) with **Own servers only**, a **Model**
outside the installation's own servers is refused and nothing is remembered. See also
[What leaves your server](what-leaves-your-server.md).

---
title: How long conversations are kept
summary: Have an agent's conversations deleted a number of days after their last message, or set one time for the whole workspace.
audience: user
order: 151
covers:
  - shared/utils/conversation_retention.py
  - shared/utils/dashboard/dashboard_server.py::*retention*
---

# How long conversations are kept

MATE keeps conversations until someone deletes them. You can have it delete them by
itself, a number of days after their last message: for one agent, or for every agent of
the workspace.

## Set the time

**For one agent:** open the agent's page from **Studio → Agents** and its section
**Conversations**. **Keep conversations** has three choices:

- **The workspace's default**, which the choice names;
- **For a number of days**, from 1 to 3650;
- **Until someone deletes them**, whatever the workspace's default is.

Then **Save** the agent. Set it on the root agent: a sub-agent has no conversations of
its own.

**For the workspace:** an owner or admin sets **Delete conversations after (days)** on
**Control Room → Session Tracking**. It counts for every agent without a choice of its
own. Empty, conversations are kept.

**For one request of an app:** an app that calls the agent through the
OpenAI-compatible API can send `"store": false`. That conversation is deleted once it is
answered, whatever the time set here. See
[Conversations that are not kept](../dev/openai-compatibility.md#conversations-that-are-not-kept-store-false).

**Once, by hand:** **Delete Older…** on the same page deletes what is older than a number
of days now, and sets no time. See
[Sessions and traces](sessions-and-traces.md#session-tracking).

## Before anything is deleted

When a new time is shorter and some conversations are already older than it, MATE says how
many and asks. **Save and delete** starts the deleting; it can't be undone. **Cancel**
saves nothing.

A time that comes with an import, a template, a restored version or an agent that edits
other agents can't ask. Until someone confirms it, the longer of it and the time before it counts. The
agent's **Conversations** section says so and has the button **Save and start it**.

## What happens then

Every hour MATE deletes the conversations whose time is up, the oldest first and at most
500 at a time, so a large number takes several hours. Each is deleted whole: its messages,
files and traces go, and usage and cost stay, as when
[you delete one yourself](sessions-and-traces.md#session-tracking). The audit log gets a
`conversations.expire` entry with the agent and how many, never whose.

- **The days count from the last message.** Someone who keeps writing keeps the whole
  conversation, its first messages too. A chat on **Telegram** or **WhatsApp**, and a
  Telegram group, is one conversation that never ends, so while people write in it nothing
  of it is deleted.
- **A conversation that waits for something stays** until that ends: a request in the
  [approvals](approvals.md) inbox, or a [hand-over](handoff.md) that waits for an operator
  or is with one. A request that only the person in the chat can answer doesn't hold it:
  it is cancelled.
- **[Long-term memory](long-term-memory.md) and online evals** read a conversation within a
  day after it ends, before the shortest time is up. The facts an agent remembers have a
  time of their own.
- **When the agent server isn't running,** nothing is deleted, and the next hour tries again.
- **An agent moved to another workspace** leaves its conversations behind, under its name
  followed by `~` and a number. They follow the default of the workspace they are in, also
  when the agent itself was set to keep them.
- **An agent that exists only in code,** without an entry on the Agents page, has no time,
  and its conversations are kept.

Copies outside MATE are not touched: in Slack, Telegram or WhatsApp, at the model's
provider, in LangSmith or in a backup.

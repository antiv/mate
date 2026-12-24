---
title: Sessions and traces
summary: Look inside a conversation to see what an agent was asked, which tools it called and what the model returned.
audience: user
order: 150
covers:
  - templates/dashboard/sessions.html
  - static/js/sessions.js
  - templates/dashboard/traces.html
  - static/js/traces.js
  - shared/utils/tracing/**
  - shared/utils/conversation_delete.py
  - shared/utils/dashboard/dashboard_server.py::*session*
  - shared/utils/dashboard/dashboard_server.py::*trace*
---

# Sessions and traces

When an agent gives a strange answer, these two pages show why. **Session Tracking**
shows the conversation as the agent experienced it. **Traces** shows the timing of
every step.

## Session Tracking

**Control Room → Session Tracking** lists conversations from every source: the Work
Room, widgets, Slack, the API and triggers. It shows the conversations with the agents
of the workspace you are working in; another workspace's session is not found, and
cannot be deleted from here.

**All workspaces.** A platform administrator sees an **All workspaces** box under the
page title. Ticking it shows every workspace's entries, each named with its workspace;
the choice stays in the page's address, so a reload or a shared link keeps it. Owners
and admins of a workspace don't have the box, and the API refuses them the view (403).
In that view a session of any workspace opens, and can be deleted. **Traces** has the
same box.

An agent's own conversations are also on its page, in the **Sessions** tab
([Agents](agents.md#the-agents-page)).

The newest sessions come first, 50 to a page. The search box finds sessions whose id,
agent or user holds what you type; the runtime menu keeps ADK's or LangGraph's, and the
agent menu one agent's.
**Inspect** opens the **Session Inspector**: each turn in order, with the prompt the
model received, its reasoning where the model exposes it, the tools it called with
their arguments and results, and the final answer. Its **Session State** and **Raw
JSON** tabs show the rest. **Take over** stops the agent and lets you answer the person
yourself ([Handing a conversation to a person](handoff.md#take-over-a-conversation-yourself)).

**Deleting a conversation** removes it whole, and can't be undone: its messages and tool
calls, the files kept under it and its traces. What refers to it stays, without its
text: a hand-over without the note and summary, an approval without the arguments and
notes, a guardrail entry without what it matched, a rating without its comment. Usage
and cost don't change. A waiting approval is cancelled, and an open hand-over ends. The
person's own files, what an agent
[remembers](long-term-memory.md) about them and test cases made from the conversation
are not part of it. If the agent server isn't running, nothing is deleted and the page
says so. Copies outside MATE, such as in Slack, at the model's provider, in LangSmith or in
a backup, are not touched.

**Deleting several at once.** Both ways ask first, and say how many:

- **The ones you choose:** tick them, or tick the box in the table's header for the whole
  page, and click **Delete selected**. Each is deleted as above, one that waits for an
  approval or an operator too.
- **The ones older than a number of days:** **Delete Older…** asks for the days since the
  last message, and for one agent or all of them. The agents are those of the workspace,
  or of every workspace in the **All workspaces** view. It goes by these two alone, not by
  the search or the runtime menu, and takes an agent set to keep its conversations too. A
  conversation that waits for an approval in the inbox or for an operator stays. The audit
  log gets `conversations.delete` entries with the agent and how many, never whose.

The deleting goes on while the page is open, and the page shows how far it is. If you
leave, what is deleted stays deleted and the rest stays.

**Delete conversations after (days)** does this by itself for the whole workspace, that
many days after a conversation's last message; empty, conversations are kept. An agent can
have a time of its own ([How long conversations are kept](conversation-retention.md)).

What to look for:

- **The wrong sub-agent answered.** The inspector shows which agent took each turn.
  Routing follows descriptions, so sharpen the description of the agent that should
  have been chosen.
- **A tool returned an error or nothing.** The agent usually carries on and makes the
  best of it. The tool result in the inspector shows what it actually got back.
- **The agent ignored an instruction.** Check the prompt it received: if the
  instruction is loaded from a memory block, see whether the block was read at all.

This page shows what people wrote to your agents. It is for administrators only,
and what you read there deserves the same care as any other customer data.

A link to `/dashboard/sessions?session_id=…&app_name=…&user_id=…` opens that
session in the inspector straight away. The [Approvals](approvals.md) page links to a
request's session this way.

## Traces

A trace is the timeline of one request: every model call, tool call and hand-off
between agents, with how long each took. Use it when the question is "why was this
slow" rather than "why was this wrong".

The **Traces** tab of an agent's page lists the traces that ran that agent; **Open**
shows one here (`/dashboard/traces?trace_id=<id>&hours=<n>`).

**Studio → Traces** lists the latest 50 traces of the period you choose, with their
total duration and number of steps, those of the workspace only. Search them by trace
id or root step, or sort them by a click on a column's header. A trace records the workspace of the agent whose
model calls it holds, and is shown in that workspace. A trace that records none, as
one from before 2.0, of a hardcoded agent, or of a request that never reached a model,
is shown in the Default workspace, unless it names an agent of another workspace.
One that names a hardcoded agent is shown to platform administrators only, as are that
agent's sessions.
Open one to see the steps nested inside each other; the long bar is your
answer. A model call's step also names the version of the agent's configuration that
answered (`mate.agent.config_version`). A trace recorded for a chat session also has
**Replay on canvas**, which plays it back on the agent graph: see
[Trace Replay](trace-replay.md).

> Traces are recorded only when your administrator has set
> `OTEL_TRACING_ENABLED=true` on the server. Without it the page stays empty.

Traces use OpenTelemetry, so the same data can also be sent to an external tool your
organisation already uses for monitoring. They are recorded on the ADK runtime; an
installation running the LangGraph runtime traces to LangSmith instead.

## Which page for which question

| Question | Page |
|---|---|
| What did the agent see and do in this conversation? | Session Tracking |
| Why did this request take so long? | Traces |
| Which agent ran when, and did a fallback model answer? | [Trace Replay](trace-replay.md) |
| How many requests and tokens, and how satisfied are people? | [Usage Analytics](usage-and-audit.md) |
| Was a message blocked or altered? | [Guardrail Logs](guardrails.md#see-what-fired) |
| Who changed this agent? | [Audit Logs](usage-and-audit.md#audit-logs) |

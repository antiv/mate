# Design: handing a conversation to a person

Status: step 1.0 of the 2.5.0 plan (#587), before code. The four questions at the end
were settled by the maintainer on 2026-12-20, each as proposed.

## Problem

An agent answers every message of a conversation. When it can't help, or the person
asks for a human, the conversation ends there: MATE has no way to let a person of the
deployer's team take it over and give it back. Botpress and Voiceflow have this, and
Voiceflow hands over to help desks (Zendesk, Genesys). It is also what EU AI Act Art.
14 (human oversight) asks of many deployments.

## What exists

- **The approvals inbox** (`documents/design/approvals-inbox.md`, 2.1): a table of
  requests (`approval_requests`), a dashboard queue, notifications to email, Slack,
  Discord, Teams or a webhook (`notify.deliver`), deciding by an agent role ("members
  who decide"), audit entries, and an expiry pass.
- **A chat that shows the inbox's decision live** (`approval_chat.py`): the widget
  and the Work Room poll `GET /widget/api/approvals` and
  `GET /dashboard/api/approvals/chat` while a card waits, and draw the events after
  the decision as a streamed reply.
- **Entry points of a conversation with a person:** the widget's `/widget/api/chat`,
  Slack's `_dispatch`, the Work Room and MATE Workroom through `/run_sse` on the auth
  server, and the OpenAI-compatible API. Triggers, A2A and evals have no person and
  are out of scope.
- **Sessions:** ADK's session store (`--session-db-url`) and the LangGraph runtime's
  `lg_sessions` (`session_store.py`). Only the agent server writes the ADK store.

## Proposal

### 1. The state "with an operator"

A new table, `handoffs`, one row per hand-over of a conversation:

| Column | |
|---|---|
| `id` | |
| `workspace_id`, `project_id`, `agent_name` | the root agent of the conversation |
| `app_name`, `user_id`, `session_id` | where the conversation lives, as `approval_requests` has it |
| `channel`, `channel_ref` | `widget` (the key's id), `slack` (integration id, channel and thread), `client` (Work Room, MATE Workroom, API) |
| `person` | the end-user tag, when the run had one |
| `status` | `waiting`, `taken`, `closed`, `expired`, `cancelled` |
| `reason`, `started_by` | `tool` (the agent called it), `rule`, `operator` (taken by hand from Session Tracking); the rule or the operator |
| `summary` | made by a model when it starts (§4) |
| `operator`, `taken_at`, `closed_at`, `expires_at` | |

A conversation has at most one row that is `waiting` or `taken` (a unique index on
`session_id` among open rows, done as a check in the claiming update, since not every
database has partial indexes).

**The agent doesn't answer while it lasts.** One check, `handoff.open_for(session_id)`,
is made where a run starts, on both runtimes, so every entry point is covered:

- **ADK:** a `before_run_callback` of the MATE plugin. It returns a `Content` that ends
  the run before any model call; the person's message is already in the session, so
  the operator sees it. The early exit's event is marked (`customMetadata.mate_handoff`)
  so the channels draw it as "an operator will answer" (or nothing), not as the agent.
- **LangGraph:** the same check in `execute_run`, before the graph runs, after the
  user's event is stored.

A message that comes while the row is `waiting` or `taken` is also put on the row's
"new messages" count, so the inbox shows it without reading the session.

### 2. Starting a hand-over

- **The tool** `handoff_to_human(reason)`, off by default per agent
  (`tool_config.handoff`), as the profile tools are since #599. Built (1.1) without
  `actions.escalate`: the call doesn't end the turn, the tool's answer tells the model
  to say in one sentence that someone from the team will answer, and the gate holds
  the conversation from the next message on.
- **A rule** on the agent: words in the person's message (`tool_config.handoff.words`,
  "human", "operator", in the languages the deployer lists). Checked by the same gate,
  before the model; a match starts the hand-over instead of answering. So does an
  input guardrail's block, for the types `tool_config.handoff.guardrails` names.
- **An operator** (an owner or admin of the workspace) takes a conversation from the
  Session Tracking page by hand: a row with `reason` `operator`, `status` `taken` at
  once.

A run without a person (no `id:` tag) can't be handed over: the tool answers that no
one would see the operator's reply.

### 3. Who is an operator

Owners and admins of the workspace always. Members through an agent role, as approvals
do: `tool_config.handoff.operators: ["support"]` names the roles whose members may take
this agent's conversations (question 1).

### 4. The operator inbox

A dashboard page, **Conversations → Handed over**, built on the approvals inbox's
layout:

- The waiting and taken conversations of the workspace, oldest waiting first, with the
  channel, the reason, how long it waits and who took it.
- **Take** claims a waiting one (one conditional update, as `claim_decision`: the
  first operator wins).
- The history (the session's events, as Session Tracking reads them), a box for the
  operator's answer, and **Hand back to the agent**.
- A summary of the conversation, made once when it is handed over, by the agent's
  workspace's model and keys, refused for an own-servers-only group as other side
  calls are (`aside_refusal`), with usage recorded under the workspace.
- A notification when one starts waiting, to the destinations the agent's approvals
  use (`notify.deliver`), with a link to the conversation.

### 5. What the person sees

- **Handed over:** the agent's last text, then a notice from MATE: "A person from the
  team will answer here." in the widget's language strings.
- **The operator's answers:** written to the session as events with `author`
  `operator` and `customMetadata.mate_operator` (the operator's display name, or the
  workspace's team name: question 3). The widget draws them in its own bubble style
  and label, so the person can tell a human answer from the agent's (AI Act Art. 50).
  - **ADK:** the auth server can't write the ADK store, so a new internal agent-server
    route `POST /api/sessions/{app}/{user}/{session}/operator-event` appends the event
    (agent server only, behind the same internal network as `/run_sse`).
  - **LangGraph:** `session_store.append_event`.
- **Delivery:** Slack posts the answer to the thread with the bot token, at once. The
  widget polls `GET /widget/api/handoff?session_id=` every few seconds while a
  hand-over is open, as it polls approvals; MATE Workroom gets it through the client
  contract (§7).
- **Handed back:** a notice "The assistant is back." The agent sees the operator's
  answers as `Operator:` turns in its history on the next run.

### 6. Waiting and no one comes

`expires_at` is set when the row starts waiting: `tool_config.handoff.wait_minutes`,
default 15. The expiry pass the approvals use closes it as `expired`, tells the person
"No one from the team is available now; the assistant will go on helping you." and
gives the conversation back to the agent (question 4). A taken conversation doesn't
expire; it is closed by the operator, or after a day without an operator message.

### 7. MATE Workroom as the operator's client

Client contract routes beside the inbox's: list (`GET /api/client/handoffs`), take,
answer and hand back, with an `operator_inbox` feature in `GET /api/client/info`.
Notifications go into the existing `GET /api/client/notifications`; a stream beside it
is step 1.4's.

### 8. What operators write is not about the person

Long-term memory's extraction and the profile tools take only the person's own
messages: `memory_extraction.turns_of` leaves out `author == "operator"` events, and
the agent's instruction while it reads its history says operator turns are not the
person's words (#587, 1.3).

### 9. Audit and security

- Audit entries: a hand-over started (by whom or what), taken, each operator answer
  (without its text), handed back, expired.
- Every inbox and client route filters by the caller's workspace and answers 404 for
  another's row; `test_cross_workspace.py` covers them (step 1.5's review adds an
  operator reaching another workspace).
- A widget visitor or a Slack user reaches only their own conversation: the widget's
  poll checks the session's `user_id` is `widget_<key>_<visitor>`, as approvals do.
- An operator's answer passes the agent's output guardrails before it is sent, like
  the agent's own (question 2 of the plan's step 1.5).

## Not in the first version

- Help desks (Zendesk, Genesys, Freshdesk).
- Routing to a named operator or by skill; queues per project.
- The operator's typing indicator and read receipts.
- Voice.

## Decisions (settled 2026-12-20)

1. **Who is an operator:** owners and admins of the workspace, and members with an
   agent role the agent names (`tool_config.handoff.operators`). No new workspace role.
2. **What an operator sees:** every handed-over conversation of the workspace they may
   take, with a project filter on the page. A member sees those of the agents whose
   operator role they have.
3. **The name on an operator's answer:** one name for the team, set on the agent
   (`tool_config.handoff.team_name`, default "Support team"); the operator's own
   display name is an option (`show_operator_name`).
4. **When no one comes:** after `wait_minutes` the conversation goes back to the agent,
   and the person is told so.

---
title: Operator handoff
summary: The handoffs table, the check where a run starts on both runtimes, how the tool and the words start a hand-over, and how a waiting one expires.
audience: dev
order: 70
covers:
  - shared/utils/handoff.py
  - shared/callbacks/handoff_plugin.py
  - shared/callbacks/guardrail_callback.py::_handoff_on_block
  - shared/utils/langgraph/executor.py::_handoff_on_block
  - shared/utils/tools/handoff_tools.py
  - shared/utils/langgraph/executor.py::_handoff_notice
  - shared/sql/migrations/*/V074__handoffs.sql
  - shared/sql/migrations/*/V075__lg_event_metadata.sql
  - server/handoff_routes.py
  - shared/utils/handoff_prepare.py
  - shared/utils/handoff_slack.py
  - shared/utils/langgraph/executor.py::_while_with_the_team
  - shared/sql/migrations/*/V076__handoff_prepared.sql
  - adk_main.py::operator_event
  - shared/utils/langgraph/api.py::operator_event
---

# Operator handoff

The design is `documents/design/operator-handoff.md` (#587, part 1). This guide covers
what is built: starting a hand-over and taking a conversation over by hand (step
1.1), the operator inbox with its summary and notification (step 2), the agent's
history after it, the widget and the chat platforms (step 3).

## The table

`handoffs` (V074, model `Handoff`) has a row per hand-over. `status` is `waiting`,
`taken`, `closed`, `expired` or `cancelled`. A conversation has at most one open row
(`waiting` or `taken`): `open_session` holds `open_key` of the conversation while the
row is open and is set to NULL when it ends. The key is a SHA-256 of the agent, the user
and the session id, not the session id alone: a Slack channel's thread is one session id
for every person in it, and a client may name its sessions. A unique constraint on it
stands in for a partial index, which not every database has. `start()` reads the open row first and, when two
runs insert at once, catches the `IntegrityError` and returns the row that won.

`workspace_id` and `project_id` are the root agent's (`log_projects.scope_of_agent`).
`new_messages` counts the person's messages while the row is open.

## Settings

`handoff.parse_settings(tool_config)` reads `tool_config.handoff`: `true` for the
defaults, an object for `wait_minutes`, `team_name`, `operators`, `words` and
`show_operator_name` (the last two kept for the inbox), `guardrails` (`true` is `["*"]`), `{"enabled": false}` or
nothing for off. A value of the wrong kind takes its default. `settings_of_agent()`
reads them from the agent's row; an agent only in code has none.

## Where a run starts

`handoff.gate()` is called once per run, before any model call, with the person's
message:

1. An open row for the conversation (`open_for(app, user, session)`): the message is
   counted and the notice returned.
2. Otherwise, when the root agent has the tool, the run has a person and the message
   has one of the settings' `words` (`asks_for_a_person`): a row with reason `rule`
   and `started_by` `words`, and the notice.
3. Otherwise None, and the agent answers. A failure also returns None: a broken
   database must not silence every agent.

On **ADK**, `HandoffPlugin.before_run_callback` calls it. The plugin is registered in
`create_app_with_context_caching` whatever `MATE_PLUGINS_ENABLED` says, as the metrics
and approval plugins are. The Runner has already appended the person's message to the
session; a returned `Content` ends the run with an event whose author is the agent.
`on_event_callback` marks that event `custom_metadata.mate_handoff = true`, so a
channel can tell the notice from an answer. "Has the tool" is whether the root agent's
tools include `handoff_to_human`.

On **LangGraph**, `executor._handoff_notice` calls it in `execute_run` right after the
user's event is stored and before the input guardrails' result is acted on, so the
order matches ADK, where guardrails run before the model. The notice event carries
`customMetadata.mate_handoff`. It passes `has_tool=True`: `gate` reads the root
agent's settings, which say whether the tool is on.

The person is `person_memory.person_of_run` of the run's end-user tag, as long-term
memory uses it: a widget visitor only by their visitor id.

## A guardrail's block

`handoff.on_input_blocked` runs where an input guardrail blocks the person's message:
`guardrail_before_model_callback` on ADK (`_handoff_on_block`, any agent of the tree,
the row the root agent's) and `execute_run` on LangGraph (`executor._handoff_on_block`,
the root agent's guardrails, with `meta["blocked_by"]` that `check_input_guardrails`
sets). When the root agent's settings name one of the blocking types in `guardrails`
(`"*"` for `true`) and the run has a person, it starts a row with reason `rule` and
`started_by` `guardrail:<type>`, and the notice replaces the block's message, marked
`mate_handoff` (ADK: the `LlmResponse`'s `custom_metadata`). Otherwise, or on a
failure, the block's message stands. The guardrail log has the block either way.

## The tool

`handoff_to_human(reason)` (`tool_config.handoff`, through `ToolFactory`) starts a row
with reason `tool`, `started_by` the agent that called it (a sub-agent can) and the
reason as `note` (500 characters). The row is the root agent's. It doesn't end the
turn: the model's next text is the person's last answer from the agent, and from the
next message on the gate holds the conversation.

## Expiry

`TriggerRunner` runs `handoff.expire_due` every 60 seconds (`handoff_expiry`). It
sets each `waiting` row past `expires_at` to `expired`, with a conditional update so a
row an operator took meanwhile stays taken, and frees `open_session`.

## Audit of a start

`handoff.start` and `handoff.expire` entries, actor `system`, resource the root agent,
with the row id in `details`.

## The inbox

`server/handoff_routes.py`, under `/dashboard/api/handoffs`: the list (`open=true`
for waiting and taken, oldest first), one hand-over with its session's events (read
from the agent server, `GET /apps/{app}/users/{user}/sessions/{session}`), `take`,
`answer` and `hand-back`. `DashboardAuthzMiddleware` lets members through; every
route keeps to `handoff.operator_filters`:

- an admin of the workspace (`ctx.is_admin`): `rows_of(Handoff, workspace)`;
- a member: the rows of the workspace's agents whose `tool_config.handoff.operators`
  name one of their agent roles (`workspaces.agent_roles_in`), and not of their own
  conversations (`user_id`);
- anyone else: none, and every row is a 404.

`take` is one conditional update from `waiting` to `taken` (the first operator wins;
the same operator again is a 200, another a 409). It clears `expires_at`, so a taken
row never expires. `answer` needs the row taken by the caller, checked before the
body is read, so another workspace's id is a 404 whatever the body. `hand-back`
closes an open row (a member only one waiting or one they took) and frees
`open_session`, so the gate lets the agent answer again.

## Taking a conversation over by hand

`POST /dashboard/api/handoffs/take-over` with `{"app_name", "user_id", "session_id"}`
is the **Take over** button of Session Tracking. It is admin-only: it is on none of
`DashboardAuthzMiddleware`'s member lists, as the page isn't. The route checks, in
order, that the agent is the workspace's (`handoff.agent_in_workspace`; an agent only
in code counts as the default workspace's), that the agent server holds the session
(else 404, 502 when it can't be read), then `handoff.take_over`:

- no open row: a new one with reason `operator`, `started_by` and `operator` the
  caller, status `taken` at once, no `expires_at`, and `prepared_at` set so the
  preparing pass neither tells the team nor writes a summary; audited as
  `handoff.start` and `handoff.take`, actor the caller;
- an open row (handed over by the agent or the words, or taken meanwhile): `take` on
  it, so a waiting one is taken and one another operator holds is a 409;
- the caller's own conversation: 400.

The gate holds the conversation from the next message, as for any open row, whatever
the agent's settings: an agent without hand-over settings gets the default notice.

## An operator's answer in the session

The auth server can't write either runtime's session store, so `answer` posts to the
agent server, `POST /api/operator-event/{app}/{user}/{session}` with `{"event": ...}`
(`adk_main.py` and `langgraph/api.py`). The proxy answers 404 to it for everyone,
admins too (`proxy_routes._is_internal`, which reads the path as the agent server will:
decoded, dot segments resolved, slashes collapsed), so an answer can't skip the take,
the guardrails and the audit. The
event is `handoff.operator_event`: author `operator`, content role `model`,
`customMetadata.mate_operator` the label (`label_of`: the agent's `team_name`, or the
operator's `display_name` with `show_operator_name`). ADK validates it into an
`Event` and appends it, and on the next run gives it to the model as another
author's turn ("For context: [operator] said"). The LangGraph runtime stores it with
its `customMetadata` (`lg_events.custom_metadata`, V075, which also keeps the gate's
`mate_handoff` mark).

## Back with the agent

Hand back and expiry write a notice into the session the same way
(`handoff.write_event`, `notice_event`): author the agent, `customMetadata.mate_handoff`
`back` or `expired` (the gate's own notice is `true`), with `NOTICE_BACK` or
`NOTICE_EXPIRED`. A failure to write it is logged; the row has changed already.

ADK's history has every event, so the agent sees the person's messages and the
operator's answers of the hand-over on its next run. The LangGraph graph's state
(the checkpointer) has none of them: the gate ended those runs before the graph. So
`executor._while_with_the_team` walks the stored events back from the new message to
the agent's last answer; when they hold an operator's answer or a hand-over notice, the
person's messages are given to the graph again, and each operator answer as
"For context: [operator] said: ...", before the new message. Each of the person's
passes the root agent's input guardrails first (`_as_the_guardrails_let`): the gate
ended its run before their result was acted on, so one they block is left out and one
they redact is given redacted. Without a hand-over in
between nothing is added, so a run that failed is not given twice.

Long-term memory (`memory_extraction.turns_of`) leaves out operator events and marked
notices, and `remember_about_user` tells the model an operator's words are not the
person's.

## The guardrails on an answer

Before it is written, `handoff.check_answer` runs the agent's output guardrails
(`guardrail_config` of the hand-over's agent) on the answer, as `guardrail_callback`
does on the agent's own: a `block` keeps it from the person (the route answers 422 with
the reasons and audits `handoff.answer_blocked`), a `redact` sends the redacted text (the
answer's `event` holds it), and each guardrail that caught something is on the
guardrail log, phase `output`, with the person's user id and session. A
`hallucination_check` is not run (`CHECKS_OF_A_MODEL`): it judges a model's answer, and
would send a person's words to a judge model.

## Audit

`handoff.take`, `handoff.answer` (without the text, with `guardrails` it triggered),
`handoff.answer_blocked` and `handoff.close` have the operator as actor and in
`details`. `handoff.start` and `handoff.expire` are by `system`, and so is a
`handoff.close` with `reason` "conversation deleted": deleting a conversation cancels its
open hand-over and clears `note` and `summary` (`shared/utils/conversation_delete.py`).

## Telling the team, and the summary

`handoff_prepare.run_pass` runs on the auth server's scheduler every 20 seconds
(`handoff_preparation`, registered with the dashboard's `_get_user_session_events`,
which reads either runtime). It reads the hand-over's own session, by its agent, user
and id: in a Slack thread or a Telegram group each person has a session of the same
id, and on ADK a client may name a session's id, so the agent and id alone could find
someone else's. Not in the run that hands over: the person gets the notice
without waiting for a model. It takes at most 10 open rows with `prepared_at` NULL
(V076) and claims each with a conditional update, so two processes never tell the team
twice. A row closed or expired before the pass is never prepared.

For each it first notifies: `tool_config.handoff.notify`, else the agent's
`require_confirmation.notify`, else `approval_notify.default_destination` (the default
workspace's `APPROVALS_NOTIFY_*`), through `notify.deliver`, or the workspace's Slack app
for a Slack channel without a URL. The payload (`event: handoff.started`) names the
agent, the team, the reason and the link, never the note, the summary or the
conversation.

Then, unless `summary` is false or the conversation is one with `store: false`, the summary: `transcript_of` turns the session's
visible text into `Person:`, `Agent:`, `Operator:` and `Notice:` turns (no partial events,
no thoughts, the last 12,000 characters) inside `<conversation>` markers a turn can't
close. `model_of` takes `summary_model`, else the agent's model (a group's answering
model; none for an agent with its own endpoint or key). `aside_refusal` keeps a
conversation of an own-servers-only group from another model. The call goes through
`provider_keys.completion` on the workspace's key; the usage is logged under the agent
as user `handoff`. The summary, at most 1,500 characters, goes into `handoffs.summary`.
A failure leaves it NULL and is logged; the notification has gone already.

## The widget

`GET /widget/api/handoff?user_id=&session_id=&since=` (`server/widget_routes.py`), scoped
as `/widget/api/chat` is: the key's agent and `widget_<key>_<visitor>`. `open` is
`handoff.is_open` for that agent, user and session; `events` are
`handoff.for_the_person` of the session read from the agent server with the same user,
so another visitor's session is a 404 there and gives nothing: operator events and the
`back` and `expired` notices with a `timestamp` after `since`. The widget (`chat.js`)
starts asking when a streamed event carries `customMetadata.mate_handoff: true`, keeps
the timestamp of the last event drawn in `localStorage` (`<prefix>_handoff`) so a reload
goes on, and stops once `open` is false. An operator's answer is stored in the
history with author `operator:<label>`, which draws it as a person's answer.

## Slack

`handoff.start` records where the conversation is (`channel_of`): the platform of the
channel adapter whose users the run's user is (`channels.adapter_of_user`), `slack` for
a Slack user (`slack_...`), with the session id as `channel_ref`; `widget` with the
key's id; else `client`.

`handoff.tell(found, event)` writes an event into the conversation and, when it is on
a chat platform, posts it there (`channels.post_event`, which asks the adapter; for
Slack `handoff_slack.post_event`); hand back and expiry use it, and the answer route
posts after writing. When the platform refuses it (WhatsApp outside its 24-hour
window), the answer route still answers 200, with `not_delivered` and why. Both keep the
reason in `handoffs.undelivered` (V090), a JSON object from the event's id to why
(`note_undelivered`), as does WhatsApp's webhook for a message Meta refuses later. The
API gives it as `undelivered`, and the page shows it under the message. See
[Channel adapters](channel-adapters.md). A Slack session id names its place
(`slack_routes._conversation_ids`): `slack_<team>_<channel>` for a direct message,
`slack_<team>_<channel>_<thread ts>` for a channel's thread (`SESSION`). The token is
the workspace's integration's (`slack_approvals.integration_for`: the agent's, else
the oldest), and only when its `team_id` is the conversation's team. The text is
escaped for Slack: an operator's answer as `*<label>* (a person from the team): ...`,
a `back` or `expired` notice in italics. The passed-on notice is the run's own reply,
which the Slack dispatch posts as any reply.


---
title: Operator handoff
summary: The handoffs table, the check where a run starts on both runtimes, how the tool and the words start a hand-over, and how a waiting one expires.
audience: dev
order: 70
covers:
  - shared/utils/handoff.py
  - shared/callbacks/handoff_plugin.py
  - shared/utils/tools/handoff_tools.py
  - shared/utils/langgraph/executor.py::_handoff_notice
  - shared/sql/migrations/*/V074__handoffs.sql
---

# Operator handoff

The design is `documents/design/operator-handoff.md` (#587, part 1). This guide covers
what is built: starting a hand-over (step 1.1). The inbox, the channels and taking a
conversation by hand come later.

## The table

`handoffs` (V074, model `Handoff`) has a row per hand-over. `status` is `waiting`,
`taken`, `closed`, `expired` or `cancelled`. A conversation has at most one open row
(`waiting` or `taken`): `open_session` holds the session id while the row is open and
is set to NULL when it ends, and a unique constraint on it stands in for a partial
index, which not every database has. `start()` reads the open row first and, when two
runs insert at once, catches the `IntegrityError` and returns the row that won.

`workspace_id` and `project_id` are the root agent's (`log_projects.scope_of_agent`).
`new_messages` counts the person's messages while the row is open.

## Settings

`handoff.parse_settings(tool_config)` reads `tool_config.handoff`: `true` for the
defaults, an object for `wait_minutes`, `team_name`, `operators`, `words` and
`show_operator_name` (the last two kept for the inbox), `{"enabled": false}` or
nothing for off. A value of the wrong kind takes its default. `settings_of_agent()`
reads them from the agent's row; an agent only in code has none.

## Where a run starts

`handoff.gate()` is called once per run, before any model call, with the person's
message:

1. An open row for the session: the message is counted and the notice returned.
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

## Audit

`handoff.start` and `handoff.expire` entries, actor `system`, resource the root agent,
with the row id in `details`.

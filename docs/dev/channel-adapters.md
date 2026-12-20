---
title: Channel adapters
summary: The interface a chat platform implements (verify, user ids, sending with cards, approvals, the operator's answers), the dispatch every channel shares, and Slack as the first adapter.
audience: dev
order: 66
covers:
  - shared/utils/channels/__init__.py
  - shared/utils/channels/slack.py
  - server/slack_routes.py::_dispatch
---

# Channel adapters

A chat platform reaches an agent through a channel integration (a row of
`channel_integrations`, its `platform` column naming the platform). What MATE does with a
person's message is the same on every platform; what differs is behind one interface,
`ChannelAdapter` in `shared/utils/channels/__init__.py`. Slack is the first adapter.

## The interface

| Method | What it does |
|---|---|
| `verify(integration, headers, raw_body)` | Whether the request was signed by the platform for this integration. The routes answer 401 otherwise. |
| `user_id(integration, platform_user)` | The MATE user id of the platform's user. Every id an adapter makes starts with its `user_prefix`. |
| `send(integration, place, text, cards=True)` | Posts the answer to the place. With `cards`, the agent's cards become the platform's own buttons and fields; a command's answer is sent without. |
| `before_run(integration, user_id, platform_user)` | Runs before the agent. Slack carries an old id's roles over here. Does nothing by default. |
| `person_of(user_id)` | The end-user tag of the user's runs (`person_memory.person_of_user`), so memory and profile are the person's. |
| `run(integration, user_id, session_id, text)` | Runs the integration's agent (`agent_invoke.run_agent_message`) and returns its answer. |
| `command_reply(integration, user_id, command)` | The answer to `/memories` or `/forget` (`server/channel_commands.py`). |
| `in_a_group` | What a `/memories` typed in a group gets instead of the list. |
| `decide(integration, payload)` | A click on Approve or Reject of a request in the approvals inbox. |
| `post_event(found, event)` | Posts an operator's answer, or a notice that the assistant is back, to a handed-over conversation of the platform. `(False, None)` when there is nothing to post there. |

`integration` is a dict snapshot of the row (agent name, secrets, platform ids), except
in `verify`, which gets the row itself. `Place` is where a message came from: the
platform's `chat`, the MATE `session_id`, the `thread` to answer in, and whether it is
`private` (a direct message to the bot).

## Dispatch

`channels.dispatch(adapter, integration, place, platform_user, text)` answers a message:

1. Nothing without a chat or text.
2. A `/memories` or `/forget` is answered without the agent: with the list in a private
   chat, with `in_a_group` elsewhere.
3. Otherwise `before_run`, then `run`. An error is answered with
   "Sorry — I hit an error while processing that."
4. A non-empty answer is sent with cards.

## Finding an adapter

`KNOWN` maps a platform to its adapter class, imported on first use.
`adapter_for(platform)` finds it by the integration's platform, `adapter_of_user(user_id)`
by a conversation's user id. The operator handoff uses the second: `handoff.channel_of`
records the platform of a hand-over, and `channels.post_event` posts an operator's
answer, from `handoff.tell` and the answer route.

## Slack

`SlackAdapter` (`shared/utils/channels/slack.py`) names the Slack code where it already
was: `server/slack_routes.py` (signature, user ids, Block Kit cards, posting),
`shared/utils/slack_approvals.py` (approval buttons) and
`shared/utils/handoff_slack.py` (the operator's answers). It looks each function up on
its module when called, so a test that patches `slack_routes.run_agent_message` or
`handoff_slack.post_event` patches the adapter as well. `slack_routes._dispatch` builds
the `Place` from a Slack event or button and calls `channels.dispatch`; the three routes
verify through the adapter.

## Adding a platform

Subclass `ChannelAdapter` in `shared/utils/channels/<platform>.py`, pick a
`user_prefix` no other adapter uses, add it to `KNOWN`, and give it routes that verify,
build a `Place` and call `channels.dispatch`.

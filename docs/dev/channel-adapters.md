---
title: Channel adapters
summary: The interface a chat platform implements (verify, user ids, sending with cards, approvals, the operator's answers), the dispatch every channel shares, and the Slack, Telegram and WhatsApp adapters.
audience: dev
order: 66
covers:
  - shared/utils/channels/__init__.py
  - shared/utils/channels/slack.py
  - shared/utils/channels/telegram.py
  - server/telegram_routes.py
  - shared/utils/channels/whatsapp.py
  - server/whatsapp_routes.py
  - server/slack_routes.py::_dispatch
---

# Channel adapters

A chat platform reaches an agent through a channel integration (a row of
`channel_integrations`, its `platform` column naming the platform). What MATE does with a
person's message is the same on every platform; what differs is behind one interface,
`ChannelAdapter` in `shared/utils/channels/__init__.py`. Slack, Telegram and WhatsApp
are its adapters.

## The interface

| Method | What it does |
|---|---|
| `verify(integration, headers, raw_body)` | Whether the request was signed by the platform for this integration. The routes answer 401 otherwise. |
| `user_id(integration, platform_user)` | The MATE user id of the platform's user. Every id an adapter makes starts with its `user_prefix`. |
| `send(integration, place, text, cards=True)` | Posts the answer to the place. With `cards`, the agent's cards become the platform's own buttons and fields; a command's answer is sent without. Returns `None` once sent, else why the platform refused it. |
| `place_of(found)` | The team id and the `Place` of a conversation, read from its `user_id` and `session_id`; `None` when it isn't the platform's. |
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
3. With `RATE_LIMIT_ENABLED`, `over_limit` checks the limits
   (`rate_limit_service.check_request_limit` with the integration's id and
   `adapter.user_id(integration, "")` as the prefix of its people's user ids): the
   integration's own (scope `integration`), then the person's, the agent's, its
   project's and its workspace's. An allowed message is counted at once, under the
   person and under `integration:<id>`, so a burst can't pass before the first run
   ends. A stopped one gets `LIMIT_REPLY`, without cards, at most once a minute per
   person and integration (`_limit_noticed`, in memory), and the agent doesn't run. A
   check that raises lets the message through.
4. Otherwise `before_run`, then `run`. An error is answered with
   "Sorry — I hit an error while processing that."
5. A non-empty answer is sent with cards.

The integration's snapshot carries its `id` (the webhooks' `_snapshot`, Slack's
`integration_dict`) for that check. Its token budget counts `token_usage_logs` of the
integration's workspace whose `user_id` starts with that prefix
(`token_usage_service.get_user_prefix_tokens_windows`, with `_` and `%` escaped), so
sub-agents' calls count and another bot's people don't. A changed bot or team id
starts a new count. Deleting the integration, its agent or its project deletes its
`rate_limit_config` row, as SQLite can give a later integration the same id.

## Finding an adapter

`KNOWN` maps a platform to its adapter class, imported on first use.
`adapter_for(platform)` finds it by the integration's platform, `adapter_of_user(user_id)`
by a conversation's user id. The operator handoff uses the second: `handoff.channel_of`
records the platform of a hand-over, and `channels.post_event` posts an operator's
answer, from `handoff.tell` and the answer route.

## The answer after an approval

`channels.post_answer(request, text)` posts the agent's answer after an approval request
was decided or expired (`approval_resume.resume`), with `send`, so its cards work as in
any answer:

- The adapter is the one of the request's `source`, and `place_of` gives the
  conversation. It needs both a user id with the platform's prefix and a session id of its
  form: a caller of the API chooses their session id, so that alone names no chat.
- The integration is the active one of that team (`active_integration`), of the request's
  workspace. With none, the answer isn't posted and the request says so.
- `Place.ref` names the request (`approval_ref`), for a platform that takes a message and
  refuses it later: see [WhatsApp](#whatsapp).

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
build a `Place` and call `channels.dispatch`. Start its session ids with the same prefix
and add it to `response_metrics` (`ORIGINS`, `_SESSION_PREFIX_ORIGINS`), to
`approval_service` (`SOURCES`, `CHANNEL_RUN_PREFIXES`) and to the Usage page's origins:
else its runs count as the dashboard's chat, and its approval requests wait for a card
nobody sees. `test_response_metrics` checks it for every platform in `KNOWN`.

## Telegram

`TelegramAdapter` (`shared/utils/channels/telegram.py`) and its webhook,
`POST /integrations/telegram/{bot id}` (`server/telegram_routes.py`).

- **Integration:** `team_id` is the bot's id and `team_name` its username, both from
  `getMe` (`identify`). `signing_secret` is the secret token given to `setWebhook`
  (`connect`), made with `new_secret` when none is given. The dashboard's create and
  update routes (`server/slack_routes.py`) set the webhook under `MATE_PUBLIC_URL` and
  answer `webhook`: `set`, or why not. Delete calls `deleteWebhook`.
- **Verify:** the `X-Telegram-Bot-Api-Secret-Token` header equals the secret
  (`hmac.compare_digest`). The integration is found with `channels.active_integration`,
  which skips one of a closed workspace or a moved agent. An `update_id` is handled once
  per bot (an in-memory set of 2,000).
- **Users and sessions:** `telegram_<bot>_<user>`, or `telegram_w<workspace>_<bot>_<user>`
  outside the default workspace. Sessions are `telegram_<bot>_<chat>`, with `_<topic>`
  for a forum topic (`SESSION`, `session_of`). A group message counts only when it names
  `@username` (removed from the text) or replies to the bot (`_addressed`).
- **Cards:** `build_reply` puts each card's text under the answer and its buttons in an
  `inline_keyboard`. A message button's `callback_data` is `m:<text>` when it fits in
  64 bytes, else `k:<key>` with the text in an in-memory map (`callback_data`,
  `value_of`). A click is answered with `answerCallbackQuery` and dispatched as the
  person's message. Text goes without `parse_mode` and is split at 4,096 characters
  (`chunks`).
- **Operator:** `post_event` posts to the chat (and topic) in the session id, with the
  token of the workspace's active integration of that bot (`_token_for`).
- **Token in logs:** the token is in every Bot API address, so the module puts a filter
  on the `httpx` logger that writes `/bot<token>` instead.
- **Approvals:** `decide` is `telegram_approvals.decide`, for a click whose callback
  data starts with `a:`. `/link` and `/unlink` link a Telegram account to a MATE user.
  See [Approvals](approvals.md#approve-and-reject-in-telegram).

## WhatsApp

`WhatsAppAdapter` (`shared/utils/channels/whatsapp.py`) and its webhook,
`/integrations/whatsapp` (`server/whatsapp_routes.py`), on the Graph API `v26.0`.

- **Integration:** `bot_token` is the customer's access token, `signing_secret` their
  Meta app's secret, `team_id` the phone number id and `team_name` its verified name
  and number (`identify`, a GET of the number with the token). `config` keeps
  `phone_number_id` and `verify_token`, which MATE makes and keeps on every edit
  (`_whatsapp_config` in `server/slack_routes.py`). Create and update answer `webhook`:
  the callback URL under `MATE_PUBLIC_URL` and the verify token, for the Meta app.
- **Handshake:** `GET /integrations/whatsapp` answers `hub.challenge` when `hub.mode` is
  `subscribe` and `hub.verify_token` is an active integration's, else 403.
- **Verify:** one Meta app posts all its numbers' changes to one address. A change is
  handled when the integration of its `metadata.phone_number_id` verifies
  `X-Hub-Signature-256` (sha256 HMAC of the raw body with the app secret,
  `signature_ok`); a request none of whose changes verifies is 401. A message id is
  handled once per number (in memory, 5,000). The secret is the app's, not the
  number's: numbers of one Meta app connected in two workspaces trust each other's
  admins, which the user guide warns of.
- **Users and sessions:** `whatsapp_<number id>_<wa id>`, or
  `whatsapp_w<workspace>_<number id>_<wa id>` outside the default workspace; the session
  is `whatsapp_<number id>_<wa id>`, always private.
- **Messages in:** text, a `button_reply` or `list_reply` (its id is `m:<text>`, or
  `k:<key>` for one longer than 256 characters, as in Telegram), or a template's quick
  reply. Anything else gets `TEXT_ONLY`.
- **Messages out:** `build_messages` sends the text (split at 4,096) and each card as
  its own message: `button` with up to 3 reply buttons (titles cut to 20 and made
  unique), `list` with up to 10 rows (24), link actions as lines of the body (1,024).
- **24-hour window:** Meta answers error `131047` outside it; `_error_of` reports it as
  `OUTSIDE_WINDOW`. `post_event` returns it, and the handoff answer route returns it as
  `not_delivered`, which the Handed over page shows the operator.
  Meta may also take the message and report the error only in a `failed` status on the
  webhook. An answer after an approval is sent with `Place.ref` as its
  `biz_opaque_callback_data`, and an operator's answer or a notice with `handoff_ref`
  (the hand-over and the event). Meta gives it back in the status, and
  `whatsapp_routes._not_delivered` stores the reason on the request or the hand-over
  (`handoff.note_undelivered`), only for a session of the number that signed the update.
  Other failed statuses are ignored.
- **Not here:** approval buttons, which would mostly fall outside the window.

## What a webhook trusts

The security review of #587 (step 2.5) checked the three webhooks for a forged request,
a replayed one, and a token reaching another workspace.

- **Forged:** each request is checked with the secret of the integration it names:
  Slack's `X-Slack-Signature` with the signing secret, Telegram's secret token header
  with `signing_secret` (`hmac.compare_digest`, none refuses), WhatsApp's
  `X-Hub-Signature-256` with the app secret of the change's own number. The integration
  is found by the team, bot or number the request names, and one of them belongs to one
  integration (`UNIQUE (team_id)`), so another workspace's secret verifies nothing of
  it. An inactive integration, or one of a closed workspace, answers as none.
- **Replayed:** Slack refuses a timestamp older than 5 minutes and handles an event id
  once; Telegram an `update_id`, WhatsApp a message id, once per process (in memory).
  Telegram's secret token and WhatsApp's signature carry no time, so a captured request
  could be sent again after the memory forgets it. Only TLS keeps it from being
  captured; it would be answered as a new message of the same person.
- **Another workspace:** tokens and secrets never leave the dashboard's routes
  (`to_dict` without `include_secrets`; a carried integration has none,
  `integration_carry`). A person's user id holds the bot or team and, outside the
  default workspace, the workspace, so memory, profile and roles stay per workspace.
- **Who sent an update** is only as true as the integration's secret, which the
  workspace's admins hold: they can send their own bot an update in anyone's name.
  That reaches only their own workspace. Slack's approvals and Telegram's take only a
  request of the integration's workspace, which its admins may decide anyway; what
  such an update could fake is the name in the audit log. A Telegram link
  (`channel_links`) holds in the workspace whose bot got the `/link` (V078): `user_of`,
  `redeem` and `unlink` take that workspace, so a `/link` or `/unlink` sent through
  another workspace's bot changes nothing here.

---
title: A client's contract
summary: The routes a client such as MATE Workroom, the desktop app, uses, what they answer, and how a client tells which server it talks to.
audience: dev
order: 43
covers:
  - server/client_routes.py
  - server/client_knowledge_routes.py
  - server/client_tools.py
  - server/client_notifications.py
  - server/client_context.py
  - server/handoff_routes.py
  - shared/utils/agent_setup.py
  - shared/utils/langgraph/api.py
  - shared/version.py
  - shared/test/test_client_contract.py
---

# A client's contract

A client such as [MATE Workroom](https://github.com/antiv/mate_workroom), the desktop
app, talks to a MATE server through the routes on this page. They are a contract:
`shared/test/test_client_contract.py` (`TestClientInfo`, `TestDesktopClient`,
`TestDesktopClientSettings`, `TestOperatorClient`, `TestAdminClient`) calls each of them on the real auth
server, so a release can't change one unnoticed. Nothing here is specific to one app.

Every other route, the rest of `/dashboard/api/` included, belongs to the dashboard and
may change in any release.

## Which server

```
GET /api/client/info
```

needs no sign-in, and answers:

```json
{"server": "mate", "version": "2.2.2", "contract": 1,
 "features": ["app_sign_in", "client_tool_rules", "client_tools", "connections",
              "local_knowledge", "memories", "notifications", "operator_inbox",
              "session_context", "skills"]}
```

- `version` is the newest release in `CHANGELOG.md` (`shared/version.py`). A server built
  from `main` between releases gives the last release.
- `contract` goes up when a route on this page changes in a way a client of the
  previous contract would break on. A new route or a new field doesn't raise it.
- `features` lists what a client can't assume of every server of this contract. A
  server older than a feature doesn't list it, so check the list, not the version.
  `app_sign_in` is [signing in from an app](app-sign-in.md), `client_tools` is
  [client tools](#client-tools) on `/run_sse`, `client_tool_rules` that the agent's
  approval rules apply to them and that a card says what made it ask
  ([Approvals](#approvals)), `connections` is
  [the accounts the person connected](#connected-accounts) and `unattended` on `/run_sse`,
  `memories` is
  [what the agents remember about the person](#memories), `notifications` is
  [what the app polls for](#notifications), `operator_inbox` is
  [the conversations handed over to the team](#handed-over-conversations), the
  `handoffs` of the notifications and their stream, `session_context` is
  [what an agent's model calls hold](#an-agents-context), `local_knowledge` is
  [a person's own folder](#a-persons-own-folder) as a knowledge source, and `skills` is
  [an agent's skills](#an-agents-skills).

A server that answers 404 here predates the contract (2.2 and older).

To test a client against a real server, with no model key, see
[Testing a client against a real server](contract-test-image.md).

## Signing in, and who you are

The app signs in as in [Signing in from an app](app-sign-in.md), and sends every request
with:

```
Authorization: Bearer mate_at_...
X-MATE-Workspace: <workspace id>
```

On a 401, refresh the tokens (`POST /auth/app/token`, `grant_type=refresh_token`) and try
once more. A 401 or `invalid_grant` after that means the person signs in again.

```
GET /api/client/me
```

gives the person and the workspace the request works in:

```json
{"user_id": "ana@corp.com", "workspace_id": 1, "workspace_role": "member",
 "is_admin": false, "is_platform_admin": false}
```

`user_id` is the one their sessions are under. `is_admin` is an owner or admin of the
workspace, or a platform administrator. Without `X-MATE-Workspace` the request works in
the person's default workspace. A workspace that isn't theirs answers 404.

## Workspaces

```
GET /dashboard/api/workspaces
```

lists the workspaces the person may open, lowest id first, with their role in each:

```json
{"current": 1, "workspaces": [{"id": 1, "name": "Default", "role": "member"}]}
```

`current` is the workspace the request worked in. The app switches by sending another
id in `X-MATE-Workspace`. `PUT /dashboard/api/workspaces/current` keeps the choice in a
dashboard session, which an app with tokens doesn't have.

## Agents

```
GET /dashboard/api/palette
```

lists the agents of the workspace the person may chat with, and their 20 most recent
sessions with them, newest first:

```json
{"agents": [{"name": "bot", "description": "Answers questions", "project": "Default", "url": "..."}],
 "sessions": [{"agent": "bot", "title": "Today", "updated_at": "2026-12-05T10:00:00", "url": "..."}]}
```

The agents are the root agents whose roles allow the person. `url` is the dashboard's
page for each, and `title` is `""` for a session without one. `GET /list-apps` gives only
names: those of the workspace's agents.

## Sessions and history

The agent server's own routes, through the auth server. The `user_id` in the path is
always the person's own; another one answers 403.

| Route | Answer |
|---|---|
| `POST /apps/{agent}/users/{user_id}/sessions` | a new session: `id`, `state`, `events: []` |
| `GET /apps/{agent}/users/{user_id}/sessions` | the sessions, without their events |
| `GET /apps/{agent}/users/{user_id}/sessions/{session_id}` | one session with its events: the history |
| `DELETE /apps/{agent}/users/{user_id}/sessions/{session_id}` | 204 |

A session's title is `state._title`. After the agent's first answer,

```
POST /dashboard/api/workroom/title
{"agent": "bot", "user_id": "ana@corp.com", "session_id": "..."}
```

names the session, keeps the name in `state._title` and answers `{"title": "..."}`. A
session that already has a title keeps it. The name is the first words of the first
message, or a model's, when the server sets `TITLE_GEN_MODEL`.

**The list, a page at a time** (2.6):

```
GET /dashboard/api/workroom/sessions?agent=bot&q=&offset=0&limit=20
```

answers the person's own sessions with the agent, newest first, by title and without
their state, which the agent server's list sends whole:

```json
{"sessions": [{"id": "...", "title": "Today", "updated_at": "2026-12-05T10:00:00+00:00"}], "total": 41}
```

`q` keeps the titles that hold every word of it, and `limit` is at most 200.

**One conversation, a part at a time** (2.7):

```
GET /dashboard/api/workroom/sessions/events?agent=bot&session=...&before=&limit=50
```

answers `{"events": [...], "before": "..."}`: the latest events, oldest first, in the shape
of the history. A part starts with a whole turn, so it may hold more than `limit` (at most
200). `before`, sent back, gives the part before it, and is null at the start of the
conversation. Another person's session is a 404.

Both answer 404 for an agent of another workspace, or one the person may not chat with. A
server that is older than one of them answers 403 to a member and 404 to an admin: use the
agent server's routes then.

## A message

```
POST /run_sse
{"app_name": "bot", "user_id": "ana@corp.com", "session_id": "...",
 "new_message": {"role": "user", "parts": [{"text": "..."}]}, "streaming": true}
```

answers with the agent server's events as server-sent events (`data: {...}`), as in
the Work Room. `user_id` is the person's own; another one answers 403. A 404 means the
session is gone: create one and send again.

**`unattended`** beside `new_message` says whether the person is there: `false` for a message
they sent, `true` for a run the app started by itself, such as on a schedule. Send it with
every request of the run, a client tool's result and the answer to an approval included. The agent uses the person's
[connected accounts](../user/connected-accounts.md) only with `false`; without the field it
doesn't. Anything but `true` or `false` answers 400. When an account has to be connected, a
tool answers with [what to draw a card from](#connected-accounts).

**Attachments** are parts of the message, base64-encoded:

```json
{"inline_data": {"mime_type": "image/png", "data": "<base64>"}}
```

A part may have a `filename` beside `inline_data`. With one, an agent whose code runs in the
sandbox can open the file ([Code executor](code-executor.md)). Only such an agent takes an `.xlsx` file.

**Files the agent made** are named in an event's `actions.artifactDelta`, file name to
version. Each is at

```
GET /api/widget/artifacts/{agent}/{user_id}/{session_id}/{file name}/{version}
```

which answers the agent server's JSON: the file is in `inlineData` (`mimeType`, `data`
in base64).

## Client tools

A client can offer the agent tools it runs itself, on the person's computer: reading a
file they allowed, or a local MCP server. Each run request declares them:

```json
{"app_name": "desktop_assistant_root", "user_id": "...", "session_id": "...",
 "new_message": {"role": "user", "parts": [{"text": "Summarize notes.md"}]},
 "client_tools": [{"name": "read_file", "description": "Read a file the person allowed",
                   "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}]}
```

1. The agent's model is offered them beside the agent's own tools. Only the root agent
   gets them, and the agent's own tool wins a name clash, an MCP server's included: the
   client's tool of that name is left out.
2. A call to one pauses the run. The event has a `functionCall` with the call's `id`,
   `name` and `args`, and its `id` is in the event's `longRunningToolIds`. The server
   doesn't run it. Run only a call whose `id` is in its event's `longRunningToolIds`:
   on LangGraph the model's call comes first, unmarked, and the pause on it follows.
   The agent's `require_confirmation` applies to client tools by the declared name. A
   call that asks pauses on an [approval card](#approvals) instead, answered in the
   chat, and comes marked once approved; one a rule refuses never does, and the agent
   gets the rule's reason as the call's result.
3. The client runs the tool and sends the result on `/run_sse` as a `function_response`
   with the call's `id` and the tool's `name`, declaring its tools again:

   ```json
   {"new_message": {"role": "user", "parts": [{"function_response": {
       "id": "<the call's id>", "name": "read_file", "response": {"content": "..."}}}]},
    "client_tools": [...]}
   ```

   The run resumes. A tool that failed answers `{"error": "..."}`. Several calls in one
   turn are answered together, one part each. Only a call the client was handed, marked
   in `longRunningToolIds`, takes a result, and only one: a result for a call that asks,
   was refused or was answered already doesn't reach the agent. On ADK it is taken out
   of the message, and the agent is told a result wasn't passed on; on LangGraph the run
   answers that the conversation isn't waiting on a tool result.

**Which agents.** A root agent whose `tool_config` has `"client_tools": true`; the
Desktop Assistant template has it. A request with `client_tools` to any other agent
answers 403. The widget never passes client tools.

**Limits.** At most 64 tools, each at most 16 KB as JSON, named with 1 to 64 letters,
digits, `_`, `.` or `-` (starting with a letter or `_`), no name twice. A name that
starts with `adk_`, in any case, or is `transfer_to_agent` is the runtime's own and
answers 400 (`adk_request_confirmation` is the approval card). A result is at
most 256 KB, and names a tool the same request declares. Past a limit the request
answers 400, or 413 for a result.

**What the server does with a result.**

- It goes through the agent's input guardrails, as a message does. A guardrail that
  blocks it replaces the result with `{"error": "I cannot process this request.
  Guardrail triggered: ..."}`; one that redacts it gives the agent `{"result": "<the
  redacted text>"}`. The run goes on either way, and the guardrail log has the trigger.
- The audit log has `client_tool.result` on the agent, with the tool's name, the call's
  id, the session and the outcome (`returned`, `error`, `blocked` or `redacted`), never
  the arguments or the result.

**What a function response may hold.** Through the proxy, every `function_response`
part has only `id`, `name` and `response`, so nothing such as FunctionResponse's `parts`
reaches the model past the guardrails. An approval card's answer
(`adk_request_confirmation`) is exactly `{"confirmed": true}` or
`{"confirmed": false}`: the runtime resumes a paused call by its `id`, whatever the
name, so anything more could be a tool's result under that name. Past either rule the
request answers 400.

**How the server keeps them to that** (`server/client_tools.py`). Both runtimes take
client tools from `mate_client_tools` in the run request's `custom_metadata`, which the
OpenAI API sets itself. The proxy removes that key from every run request it forwards
(`/run` and `/run_sse`, either spelling of `custom_metadata`), and sets it only from
`client_tools`, after the checks above. It removes `mate_run_options` too, which only the
OpenAI API sets, and replaces `mate_person` ([Connected accounts](connected-accounts.md#who-the-person-is)). The other ways a function response could reach
a paused run are closed: an A2A message with a data part the runtime reads as a function
response answers 400, and a session can't be made with `events` by anyone but an
administrator (403). On LangGraph the builder also leaves out client tools for an agent
that takes none (`takes_client_tools`). A result's message is
forwarded under one spelling (`new_message`), so neither runtime reads an unguarded
copy, and a request whose two spellings differ answers 400. On ADK the agent has
`ClientToolset` (`shared/utils/tools/client_toolset.py`) when it is exposed as a model
or has the setting; LangGraph builds the tools a request declares
(`shared/utils/langgraph/client_tools.py`).

## Approvals

A tool call that needs a person's approval pauses the run with an event whose part is a
`functionCall` named `adk_request_confirmation`. Its `args.originalFunctionCall` names
the tool and its arguments.

`args.toolConfirmation.payload.mateAsk` says what made the call ask, on a server that
lists `client_tool_rules`:

- `{"by": "rule", "reason": "Code runs on your computer"}`: a rule on the call's
  arguments asked, for that reason.
- `{"by": "rule"}`: a rule asked, and gave no reason.
- `{"by": "rule", "undecided": true}`: an argument a rule needs is missing or of another
  type, so it asks to be safe.
- `{"by": "tool"}`: the agent asks for every call of this tool.

With any of them, `"account": {"host": "calendar.example.com", "server_id": "..."}` says that the
call runs in the account the person connected there. Show the whole of its arguments: the person
answers for what is sent.

It never holds the rule's condition, so a card doesn't show the person the threshold.
A card without `mateAsk` asks on every call of its tool, or comes from an older server.
`args.toolConfirmation.hint` has the same in words.

- **In the chat:** when the agent's settings let the chat answer, the app answers with
  the call's id on `/run_sse`:

  ```json
  {"role": "user", "parts": [{"function_response": {
      "id": "<the call's id>", "name": "adk_request_confirmation",
      "response": {"confirmed": true}}}]}
  ```

- **From the inbox:** `GET /dashboard/api/approvals/chat?app_name=...&session_id=...&calls=<ids>`
  gives what the inbox decided on those calls of the person's own session:
  `{"requests": [...], "events": null}`, with `events` the session's events after the
  answer once the run has resumed.

The requests waiting on the person, from runs other than theirs:

```
GET /dashboard/api/approvals?status=pending&inbox=true
POST /dashboard/api/approvals/{id}/decide   {"decision": "approve" | "reject", "note": "..."}
```

The list answers `{"requests": [...], "total": n, "can_decide": true}`. Each request has
`id`, `agent_name`, `tool_name`, `tool_args` and `status`. A member who is no admin sees
the requests their agent roles decide, without the run's session. The decision answers
`{"id": ..., "status": "approved", "resume_status": ...}`, and the run resumes on the
server. A request already decided answers 409.

## Notifications

An app in the background polls

```
GET /api/client/notifications?since=<the last answer's next_since>
```

for what to tell the person, in the request's workspace:

```json
{"next_since": "2026-12-05T10:14:55+00:00",
 "approvals": [{"id": 12, "agent_name": "bot", "tool_name": "send_invoice",
                "requested_at": "...", "expires_at": "..."}],
 "decisions": [{"id": 9, "agent_name": "bot", "tool_name": "refund", "session_id": "...",
                "status": "approved", "decided_by": "boss@corp.com", "decided_at": "...",
                "resume_status": "resumed"}],
 "sessions": [{"id": "...", "agent": "bot", "title": "Today", "updated_at": "..."}],
 "handoffs": [{"id": 4, "agent_name": "bot", "status": "waiting", "channel": "widget",
               "new_messages": 0, "started_at": "...", "expires_at": "...", "taken_at": null}]}
```

- `approvals` are the requests waiting now for the person to decide, as
  `/dashboard/api/approvals?status=pending&inbox=true` lists them: every waiting request
  of the workspace for an owner or admin, and for a member those their agent roles
  decide, not of their own run. They are listed on every call while they wait, without
  `since`.
- `decisions` are the requests of the person's own runs decided after `since`,
  however they were decided: in the chat, the inbox or Slack, or by expiring. `resume_status` tells whether the run has gone
  on.
- `sessions` are the person's sessions with the agents they may chat with that changed
  after `since`: a run that went on after a decision, or finished while the app wasn't
  reading it. Open the session for its events.
- `handoffs`, on a server that lists `operator_inbox`, are the conversations handed
  over to the team that the person operates: those that wait for an operator, and those
  the person took. Like `approvals`, they are listed on every call while they are so,
  without `since`. `new_messages` goes up when the person in the conversation writes
  again. An older server leaves the key out.

`since` is an ISO 8601 time; without a zone it is UTC. Without `since`, `decisions` and
`sessions` are empty, so the first call only gives `next_since`. Each list has at most
50 items, newest first. `next_since` is a few seconds before the answer, so an item can
come twice: key on its `id` (and a session on its `updated_at`).

The answer is read from the database each time, so it is the same whichever server
process answers. It is a few small queries; polling once every 30 to 60 seconds is
enough.

### Without waiting for the poll

On a server that lists `operator_inbox`, the app can keep

```
GET /api/client/notifications/stream?since=<the last next_since>
```

open instead. It answers server-sent events (`server/client_notifications.py`,
`stream`):

- `event: notifications` with the answer above, at once, and then each time something
  is new: a request or a hand-over that waits appeared or went, a hand-over was taken or
  got a message, or a decision or a changed session came. Each decision and each session
  change is sent once on a stream.
- a comment line (`: alive`) when nothing was sent for 15 seconds;
- `event: end` with `{"next_since": ...}` after 10 minutes, and the stream closes. The app
  opens it again with that `next_since`, so a signed-out token stops it within 10
  minutes.

The server reads the database every 3 seconds for each open stream, so it works with any
number of server processes. A person holds at most 3 streams open at a time in one
server process (`MAX_STREAMS`); one more answers 429 until one ends, and the app polls
meanwhile. `GET /api/client/notifications` stays as it is.

## Handed-over conversations

An agent can hand a conversation to a person of the team ([Handing a conversation to a
person](../user/handoff.md)). On a server that lists `operator_inbox`, the app can be
the operator's inbox, with the routes the dashboard's **Handed over** page uses:

```
GET  /dashboard/api/handoffs?open=true
GET  /dashboard/api/handoffs/{id}
POST /dashboard/api/handoffs/{id}/take
POST /dashboard/api/handoffs/{id}/answer      {"text": "..."}
POST /dashboard/api/handoffs/{id}/hand-back
```

- The list answers `{"handoffs": [...], "total": n, "can_operate": true}`: with
  `open=true`, the waiting and taken ones, oldest first; with `open=false`, all of them,
  newest first. `can_operate` is false, with an empty list, for a person who operates
  nothing. A hand-over has `id`, `status` (`waiting`, `taken`, `closed`, `expired`,
  `cancelled`), `agent_name`, `channel` (`widget`, `slack`, `client`), `reason`,
  `note`, `summary`, `operator`, `new_messages`, `started_at`, `expires_at` and
  `taken_at`.
- One hand-over answers `{"handoff": {...}, "events": [...]}`, with the conversation's
  events as the agent server keeps them, or `events` null when they can't be read. An
  operator's answer is an event with author `operator` and
  `customMetadata.mate_operator`, the name the person sees.
- Take answers `{"handoff": {...}}`, or 409 when another operator took it first or it
  ended. Answer needs the conversation taken by the person (409 otherwise), at most
  4,000 characters, and answers `{"handoff": {...}, "event": {...}}`, the event with the
  text as sent: the agent's output guardrails may have redacted it. One that blocks it
  answers 422, with why in `detail`, and nothing is sent. When the person's chat
  platform refused the answer, such as WhatsApp outside its 24-hour window, the answer
  has `not_delivered` with why: it is in the conversation, but the person didn't get it.
  The platform may also refuse it later. A hand-over's `undelivered` has every such
  event's id with why, `{}` without one, and is missing before 2.7.
  Hand back answers
  `{"handoff": {...}}` with `status` `closed`.

The person operates the hand-overs of their workspace when they are its owner or an
admin, and else those of the agents whose settings name one of their agent roles as
operators, not of their own conversations. Any other is a 404. The app hears of new ones
in the [notifications](#notifications).

## Memories

An agent with long-term memory keeps short facts about the people it talks to
([Long-term memory](../user/long-term-memory.md)). The person can see and delete them:

```
GET /api/client/memories[?agent=bot]
```

answers what the agents of the request's workspace remember about the person, the most
recently updated first:

```json
{"memories": [{"id": 7, "agent": "bot", "kind": "memory", "content": "Works from Belgrade.",
               "created_at": "...", "updated_at": "...", "expires_at": "2027-06-03T10:00:00+00:00"}]}
```

```
DELETE /api/client/memories[?agent=bot]     {"deleted": 2}
DELETE /api/client/memories/{id}            {"deleted": 1}
```

- **The person** is the one the request's runs are for: the person signed in, or, with
  `X-MATE-End-User`, the person an app's token names, as on `/run_sse`. Only their
  memories are listed or deleted; another person's `id` answers 404.
- With `agent`, that agent's only. An agent of another workspace answers 404.
- `kind` is `memory` for what long-term memory kept after a conversation, or `profile`
  for a fact an agent kept on purpose with the **User Profile** tool. Both are listed
  and deleted the same way.
- `expires_at` is when the fact is forgotten unless the person says it again. A fact
  past it may be listed until the server's nightly pass deletes it.
- Each deletion is in the audit log, without the facts.

A widget has the same under `/widget/api/memories`, with the widget's key and the
visitor's id as `user_id` (`?user_id=...` on each of the three), for the key's agent
only.

## Connected accounts

An agent may use the person's own account at another service, such as their calendar
([Connected accounts](../user/connected-accounts.md)). When it has to be connected first, a tool's
`functionResponse` has `mate_connect` in its `response`:

```json
{"message": "The person has to connect their calendar.example.com account: https://...",
 "mate_connect": {"server": "calendar", "server_id": "300de2307c352a81",
                  "host": "calendar.example.com", "reason": "not_connected", "scopes": [],
                  "url": "https://mate.example.com/auth/mcp/connect?agent=7&server=..."}}
```

- `reason` is `not_connected`, `expired` or `more_rights`, and `scopes` the rights the service
  asked for, when it named any.
- `url` is `null` when the server doesn't know its own address.
- The run ends as usual, and the tools come with the person's next message.

**The card** has a button that opens `url`:

- Draw it only when `url` is `/auth/mcp/connect` on the server the app is signed in to. Any tool
  can answer with a `mate_connect` of its own.
- Open `url` in the system's browser, not in a web view: the person may be signed in there
  already, and some services, Google among them, refuse a sign-in in a web view.
- While it is open, ask whether the account is connected:

```
GET /api/client/connections[?agent=bot]
```

```json
{"connections": [{"id": 3, "agent": "bot", "workspace": "Default", "server_id": "300de2307c352a81",
                  "host": "calendar.example.com", "url": "https://calendar.example.com/mcp",
                  "status": "connected", "scopes": ["calendar.read"],
                  "created_at": "2026-12-26T17:06:22", "last_used_at": null}]}
```

The card is done when one has the card's `server_id` and `status` `connected`, and, when the
card's `reason` isn't `not_connected`, a `created_at` later than the card's event: the
connection it replaces may still be listed. Draw a card in the history the same way.

- `status` is `connected` or `expired`. Times are UTC.
- With `agent`, the connections to that agent; one of another workspace answers 404. Without it,
  all of the person's, in every workspace. Nobody else's are listed, and no token.

```
DELETE /api/client/connections/{id}         {"success": true, "revoked": true}
```

disconnects one; `revoked` says whether the service confirmed it. Another person's `id` answers 404.

## An agent's context

```
GET /api/client/context?agent=bot
```

answers what one of the root agents the person may chat with holds in each of its model
calls before the conversation, and how the server keeps its context. An agent of another
workspace, a sub-agent, or one the person's roles don't allow, answers 404.

```json
{"agent": "bot", "model": "gemini/gemini-3.5-flash-lite", "context_window": 1048576,
 "compaction": {"enabled": true, "mode": "invocations", "interval": 3, "overlap_size": 1,
                "token_threshold": null, "summarizer_model": "gemini/gemini-3.5-flash-lite"},
 "cache": {"enabled": true, "min_tokens": 2048, "ttl_seconds": 600, "cache_intervals": 5},
 "setup_breakdown": {"system_prompt_tokens": 620, "server_tool_catalog_tokens": 5500,
                     "server_mcp_tokens": 1200, "skills_tokens": 2800, "memories_tokens": 450}}
```

- `model` is the model a call would go to now: for an agent on a
  [model group](../user/model-groups.md), the group's first usable one. `context_window`
  is its input window from LiteLLM's model list, null when the list doesn't know the
  model.
- `compaction` and `cache` are what the agent's App is given, from
  `CONTEXT_COMPACTION_*` and `CONTEXT_CACHE_*`. MATE sets only ADK's sliding window, so
  `mode` is `invocations` and `token_threshold` null: after `interval` new invocations
  ADK summarizes them, keeping `overlap_size` of the ones before.
  `summarizer_model` is `CONTEXT_COMPACTION_SUMMARIZER_MODEL`, or the root agent's
  model when that is unset or [may not be sent the conversation](../user/what-leaves-your-server.md). The LangGraph
  runtime does neither, and answers `enabled: false` for both.
- `setup_breakdown` is estimated, at four characters a token. The instruction is the
  agent's own, without what the runtime adds about its sub-agents. The tools are
  measured on the agent server, ADK or LangGraph, where the agent's tools are built:
  the declarations of its own tools, of its MCP servers' tools, and of its skills. On
  ADK the skills also count the guidance ADK's skill toolset adds to the system
  instruction; on LangGraph they are plain functions and add none. The agent server
  lists the toolsets or MCP servers at once, without a run's context; a kind is null
  when one of them fails or doesn't list its tools within 10 seconds, or when the agent
  server doesn't answer. A measure with nothing null is kept until the agent is
  reloaded, so the MCP servers aren't listed on each request
  (`shared/utils/agent_setup.py`, `AgentBuilder.setup_of` on LangGraph).
  `memories_tokens` is the block a call would get about the person (the same person as
  for [memories](#memories)): their most recently updated memories, as many as a call
  gets, and 0 when the agent has memory off.
- The conversation itself isn't here: a client counts it from the session's events,
  their `usageMetadata` and `actions.compaction`. That count tells it how many
  invocations remain before the next compaction.

## A person's own folder

An app can send a folder of the person's as a knowledge source that only their own
runs search ([Knowledge](../user/knowledge.md#a-persons-own-folder)). The app reads the
files and sends their text; the server never reads the person's disk.

```
GET    /api/client/knowledge/sources?agent=bot
POST   /api/client/knowledge/sources            {"agent": "bot", "name": "Notes"}
DELETE /api/client/knowledge/sources/{id}
POST   /api/client/knowledge/sources/{id}/manifest    {"documents": [{"path": "a.md", "hash": "<sha256>"}]}
PUT    /api/client/knowledge/sources/{id}/documents   {"documents": [{"path": "a.md", "title": "A", "text": "...", "hash": "<sha256>"}]}
PUT    /api/client/knowledge/sources/{id}/sharing     {"share": true}
```

- **A folder** is made in the project of `agent`, a root agent the person may chat
  with (404 otherwise). A source answers `{"id", "project_id", "name", "sharing",
  "documents", "created_at"}`. The list, of the workspace or of `agent`'s project,
  also gives `limits`.
- **A sync:**
  1. Send the manifest of the whole folder: each path, at most 1,000 characters, with
     the sha256 of its text in lowercase hex. The answer is `{"send": [paths], "deleted":
     n, "kept": n}`; the documents the folder no longer has are deleted.
  2. Send the texts of `send`, up to 20 a call: `{"written": n, "unchanged": n}`. A
     text that doesn't hash to its `hash` answers 400.
- **Who finds it.** Only the person's runs of the project's agents with the Knowledge
  tool search it. `share: true` asks an admin to share it with the project (`sharing`
  `requested`, then `yes` once allowed). `share: false` makes it theirs alone again.
- **Limits.** Past one, a call changes nothing and answers 413 (409 for the number of
  folders) with `{"detail", "limit", "limits"}`. `limit` is one of
  `sources_per_project` (5), `documents` (2,000), `document_chars` (1,000,000),
  `source_chars` (50,000,000) or `batch` (20).
- **The body.** Every request to the server is at most `MAX_REQUEST_BYTES` (64 MiB by
  default), whatever its route; a larger one answers 413 with only `{"detail"}`, no
  `limit`. Twenty texts of a million characters each can exceed it once escaped in
  JSON, so an app that sends large texts sends fewer of them in a call.
- Anyone else's folder, another workspace's, or a source of another kind is a 404.

## An agent's skills

```
GET /api/client/skills?agent=bot
```

answers the skills of one of the root agents the person may chat with, for a
composer's `/skill`:

```json
{"agent": "bot", "skills": [{"name": "pdf-tools", "description": "Reads PDFs."}]}
```

- They come in the order the agent's `tool_config.skills` names them
  ([Skills](../user/skills.md#give-an-agent-skills)).
- A name the workspace has no skill of is left out, as the agent's runs leave it out.
- An agent of another workspace, a sub-agent, or one the person's roles don't allow,
  answers 404, as [its context](#an-agents-context) does.
- The agent reads a skill itself, with `load_skill`. A client that writes `/skill
  pdf-tools` into the message only points the agent at it.

## Ratings, usage, connected apps and search

Dashboard routes a member may call, which the app uses beside the chat.

**Ratings.** A thumbs up or down on one of the agent's answers, in a session of the
person's own:

```
POST /dashboard/api/feedback
{"session_id": "...", "message_id": "<the answer's id>", "rating": "up" | "down",
 "agent_name": "bot", "user_id": "ana@corp.com"}
```

answers `{"feedback": {"message_id": "...", "rating": "up"}}`. A session that isn't the
person's, or an agent of another workspace, answers 404. A second rating of the same
answer replaces the first. `GET /dashboard/api/feedback?session_id=...` gives the ratings
already given in a session, `{"ratings": {"<message_id>": "up"}}`, so a reloaded chat
shows them; only those of the workspace's agents.

**The person's usage.**

```
GET /dashboard/api/usage/logs?hours=24&limit=200&page=1[&agent_name=bot]
```

answers the person's own model calls in the workspace, newest first (a workspace's
owner or admin gets everyone's):

```json
{"logs": [{"id": 1, "agent_name": "bot", "model_name": "gemini/gemini-3.5-flash-lite",
           "prompt_tokens": 120, "response_tokens": 30, "thoughts_tokens": 0,
           "cost_usd": 0.001, "status": "SUCCESS", "timestamp": "2026-12-05T10:00:00", ...}],
 "total_records": 1, "current_page": 1, "total_pages": 1, "page_size": 200}
```

`hours` is 1 to 8784, `limit` 1 to 1000. With `agent_name`, one agent's, which must be
of the workspace (404 otherwise). The totals of a period are the sum over every page:
`total_records` counts the calls, and `logs` holds one page of them.

**Connected apps.** `GET /dashboard/api/apps` lists the person's signed-in apps, in
every workspace, last used first: `{"apps": [{"id": 3, "client_id": "mate-desktop",
"device_name": "Ana's laptop", "created_at": "...", "last_used_at": "...", ...}]}`.
`DELETE /dashboard/api/apps/{id}` signs one out and answers `{"success": true}`; its
tokens stop working at once, the app's own included. An id that isn't the person's
answers 404. See [Connected apps](../user/connected-apps.md).

**Search.**

```
GET /dashboard/api/workroom/sessions/search?agent=bot&q=calendar
```

finds the person's own sessions with the agent whose messages hold every word of `q`
(1 to 200 characters), newest first: `{"sessions": [{"id": "...", "title": "...",
"snippet": "...", "updated_at": "..."}]}`. `snippet` is the matching message around the
first word. `title` is `""` for a session without one, and missing before 2.6. An agent of another
workspace, or one the person may not chat with, answers 404.

## For an admin of the workspace

These are for an owner or admin of the workspace (`is_admin` in `GET /api/client/me`).
Anyone else gets 403. A row of another workspace is a 404.

**Projects.** `GET /dashboard/api/projects` answers
`{"projects": [{"id": 1, "name": "Default", "description": "...", ...}]}`.

**Agents.**

| Route | Answer |
|---|---|
| `GET /dashboard/api/agents` | `{"configs": [{"id": 1, "name": "bot", ...}]}`, every agent, subagents and disabled ones too |
| `POST /dashboard/api/agents` | a form; `{"success": true, "message": "..."}` |
| `PUT /dashboard/api/agents/{id}` | a form; the same, and the agent server loads the agent again |
| `DELETE /dashboard/api/agents/{id}?delete_folder=true` | `{"success": true, ...}` |
| `POST /dashboard/api/agents/{name}/create-folder` | `{"success": true, "skipped": false, ...}`: what a new root agent needs to be loaded; `skipped` when it has one |
| `POST /dashboard/api/agents/{name}/reinitialize` | the agent server's `{"success": true, ...}` after loading it again |
| `POST /dashboard/api/agents/generate` | a draft, not saved, from `{"prompt": "...", "project_id": 1}`: `name`, `type`, `description`, `instruction`, `model_name`, `skills`, `tool_config`, `generator_model` and `notes` |

- The form's fields are those of a config: `name`, `type`, `project_id`, `model_name`,
  `model_base_url`, `model_api_key`, `fallback_model`, `ai_disclosure`,
  `ai_disclosure_waiver`, `description`, `instruction`, `parent_agents`,
  `allowed_for_roles`, `tool_config`, `mcp_servers_config`, `planner_config`,
  `generate_content_config`, `input_schema`, `output_schema`, `include_contents`,
  `guardrail_config`, `max_iterations`, `disabled`, `hardcoded`, `expose_as_model` and
  `debug_mode`. `name`, `type`, `project_id`, `description` and `instruction` are
  required.
- **A `PUT` replaces the whole config.** Send every field as it was read, a list or an
  object as JSON, with only what the person changed. A field left out is cleared.
  Secrets are read as placeholders, and one sent back keeps the stored value.
- `success` can be false in a 200: check it. A field the server refuses is a 400 with why in
  `detail`. A 409 with `conversations_to_delete` means a new `retention_days` would
  delete that many conversations: ask, then send again with `confirm_retention=true`.

**Memory blocks** of an agent's project, under
`/dashboard/api/agents/{name}/memory-blocks`:

| Route | Answer |
|---|---|
| `GET ...?label_search=&value_search=` | `{"success": true, "blocks": [...], "block_count": 2}`, each with `block_id`, `label`, `value`, `description`, `metadata`, `created_at` and `updated_at` |
| `POST ...` | a form: `label`, `value`, `description`, `character_limit`, `read_only`, `preserve_on_migration` |
| `PUT .../{block_id}` | the same form without `label`; `value` is required |
| `DELETE .../{block_id}` | `{"success": true, ...}` |

What goes wrong, such as an agent without memory blocks, is a 200 with `{"success": false,
"error": "..."}`. `metadata` holds `limit`, `read_only` and `preserve_on_migration`, those
that are set.

**Skills** of the workspace. To list those one agent has, a member too, use
[An agent's skills](#an-agents-skills).

| Route | Answer |
|---|---|
| `GET /dashboard/api/skills` | `{"skills": [...]}`, each with `id`, `name`, `description`, `version` and `updated_at` |
| `GET /dashboard/api/skills/{id}` | `{"skill": {...}}`, with `skill_md` and `files`, a path to its text |
| `GET /dashboard/api/skills/catalog` | `{"skills": [...]}`, those MATE ships, whole, with `in_workspace` |
| `POST /dashboard/api/skills` | `{"skill": {...}}`, from `{"skill_md": "...", "files": {}}` |
| `PUT /dashboard/api/skills/{id}` | `{"skill": {...}, "agents": ["bot"]}`, from the same body: a new version, and the agents that have it are loaded again |
| `DELETE /dashboard/api/skills/{id}` | `{"deleted": true}`; 409 while an agent has it |
| `POST /dashboard/api/skills/generate` | a draft, not saved, from `{"request": "..."}`: `{"check": {"skill_md", "files", "errors", "notes", ...}, "model": "..."}` |

A skill that isn't valid is a 400 with why in `detail`.

**Limits.** `GET /dashboard/api/rate-limits?scope=user` answers `{"configs": [...]}`, each
with `scope`, `scope_id` (the user id), `requests_per_minute`, `tokens_per_hour`,
`tokens_per_day`, `tokens_per_month`, `max_tokens_per_request`, `usd_per_day`,
`usd_per_month` and `action_on_limit`; a limit that isn't set is null.
`GET /dashboard/api/rate-limits/usage?user_id=...` answers what the user has spent:
`requests_last_min`, `tokens_last_hour`, `tokens_last_day`, `tokens_last_month`,
`usd_last_day` and `usd_last_month`.

## Changing the contract

A change that makes a test of `TestDesktopClient`, `TestDesktopClientSettings`,
`TestOperatorClient`, `TestAdminClient` or `TestClientInfo` change is a
breaking change for clients. It raises `CONTRACT` in `server/client_routes.py` and goes
in the release notes. A new feature a client can check for goes in `FEATURES`.

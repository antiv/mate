---
title: A client's contract
summary: The routes a client such as MATE Desktop uses, what they answer, and how a client tells which server it talks to.
audience: dev
order: 43
covers:
  - server/client_routes.py
  - shared/version.py
  - shared/test/test_client_contract.py
---

# A client's contract

A client such as MATE Desktop talks to a MATE server through the routes on this page.
They are a contract: `shared/test/test_client_contract.py` (`TestClientInfo`,
`TestDesktopClient`) calls each of them on the real auth server, so a release can't
change one unnoticed. Nothing here is specific to one app.

Every other route, the rest of `/dashboard/api/` included, belongs to the dashboard and
may change in any release.

## Which server

```
GET /api/client/info
```

needs no sign-in, and answers:

```json
{"server": "mate", "version": "2.2.2", "contract": 1, "features": ["app_sign_in"]}
```

- `version` is the newest release in `CHANGELOG.md` (`shared/version.py`). A server built
  from `main` between releases gives the last release.
- `contract` goes up when a route on this page changes in a way a client of the
  previous contract would break on. A new route or a new field doesn't raise it.
- `features` lists what a client can't assume of every server of this contract. A
  server older than a feature doesn't list it, so check the list, not the version.
  `app_sign_in` is [signing in from an app](app-sign-in.md).

A server that answers 404 here predates the contract (2.2 and older).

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

## A message

```
POST /run_sse
{"app_name": "bot", "user_id": "ana@corp.com", "session_id": "...",
 "new_message": {"role": "user", "parts": [{"text": "..."}]}, "streaming": true}
```

answers with the agent server's events as server-sent events (`data: {...}`), as in
the Work Room. `user_id` is the person's own; another one answers 403. A 404 means the
session is gone: create one and send again.

**Attachments** are parts of the message, base64-encoded:

```json
{"inline_data": {"mime_type": "image/png", "data": "<base64>"}}
```

**Files the agent made** are named in an event's `actions.artifactDelta`, file name to
version. Each is at

```
GET /api/widget/artifacts/{agent}/{user_id}/{session_id}/{file name}/{version}
```

which answers the agent server's JSON: the file is in `inlineData` (`mimeType`, `data`
in base64).

## Approvals

A tool call that needs a person's approval pauses the run with an event whose part is a
`functionCall` named `adk_request_confirmation`. Its `args.originalFunctionCall` names
the tool and its arguments.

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

## Changing the contract

A change that makes a test of `TestDesktopClient` or `TestClientInfo` change is a
breaking change for clients. It raises `CONTRACT` in `server/client_routes.py` and goes
in the release notes. A new feature a client can check for goes in `FEATURES`.

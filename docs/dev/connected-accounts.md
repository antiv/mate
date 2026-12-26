---
title: Connected accounts
summary: How a person's own account at an MCP server is connected and used by an agent, where its tokens are kept, and every way a connection ends.
audience: dev
order: 222
covers:
  - shared/utils/connected_accounts.py
  - shared/utils/account_connections.py
  - server/connection_routes.py
  - shared/utils/person_stamp.py
  - server/person_stamp.py
  - shared/callbacks/person_plugin.py
  - shared/utils/account_tools.py
  - shared/utils/tools/account_toolset.py
  - shared/utils/langgraph/account_tools.py
---

# Connected accounts

A server of `mcp_servers_config` with `auth` is one each person signs in to with their own
account. The design, and what comes next, is in
[tools as the user](https://github.com/antiv/mate/blob/main/documents/design/tools-as-the-user.md);
the user guide is [Connected accounts](../user/connected-accounts.md).

## The pieces

| | |
|---|---|
| `shared/utils/account_connections.py` | the MCP SDK's `OAuthStore` on the table `account_connections` |
| `shared/utils/connected_accounts.py` | the settings, who may use what, the SDK's `OAuthApp`, ending |
| `server/connection_routes.py` | the connect page, the callback, the list, Check |
| `shared/utils/person_stamp.py`, `server/person_stamp.py` | who a run may act as: the stamp, and which requests get one |
| `shared/utils/account_tools.py` | the servers' tools for a person, for both runtimes |

The SDK does OAuth itself: discovery, PKCE, registration, `iss`, refresh and revoking.

## Whose a connection is

A person, a root agent's row id, and the server's exact address. A server in a sub-agent's
settings belongs to the root of the tree too. The row id survives a rename, and a changed
address finds no connection.

`usable_server(user, agent, url)` says whether a connection may be used now: the server is
still in the agent's tree, the agent is enabled, the person may talk to it, and no agent of the
tree runs its code on the server (`runs_code`: `code_executor.run_in` is `server`). Code in
[the sandbox](sandbox.md) can't read the key. `connections_app()` asks it before every request the SDK makes, so
nothing depends on the clean-up below having run.

## Connecting

```
GET  /auth/mcp/connect?agent=<config id>&server=<Server.id>   MATE's page
POST /auth/mcp/connect                                        303 to the service
GET  /auth/mcp/{issuer}/callback                              tokens stored
```

- Only a dashboard session connects, never a token or Basic auth.
- The form carries a nonce from the session, so another site can't start a sign-in.
- The session also holds a random id of the browser. The SDK finishes a sign-in only for the
  same person and that id.
- An agent the person can't use gives the same page as one that doesn't exist.
- The callback's address is made from `MATE_PUBLIC_URL`. Without it the request's own address
  counts only when it is loopback: the `Host` header is the caller's word.
- `/auth/mcp/client.json` is MATE's Client ID Metadata Document, for services that read one.
- Discovery and token requests go through `outbound.pinned_async_client`, by the rules of the
  agent's workspace.

`POST /dashboard/api/connections/check` runs discovery only. It refuses a `${VAR}` from anyone but
a platform administrator, as saving one does: its value would go to an address of the caller's
choosing.

## Who the person is

A run's `user_id` isn't enough: an administrator may run an agent under any id, and an app names
its users as it likes. So the proxy puts a stamp on `/run` and `/run_sse`, as `mate_person` in
`custom_metadata`, in place of anything the caller sent there (`server/person_stamp.py`), when

- the request has a dashboard session or an app's token, and
- the run's `user_id` is that same person, and
- with an app's token, the request says `"unattended": false`
  ([Client contract](client-contract.md#a-message)). `true` with a session means no stamp either.

It holds the user, the agent, the conversation and MATE's own address, which the agent server
needs for the link to connect. It is signed with a key made from `MATE_SECRET_KEY`, since the
agent server's port has no sign-in, and is good for five minutes.

Both runtimes read it once, when the run starts: `PersonPlugin` on ADK, `execute_run` on
LangGraph. `person_stamp.current()` is then the person, for the whole run however long it takes, and
for its subtasks, which run in its context. Every other way to start a run (`/v1`, the widget,
channels, triggers, A2A, MCP, evaluations, `/run_live`) goes past the proxy's stamp and has nobody.
**A new way to start runs has nobody either,** unless it checks who is there and makes a stamp.

## The tools

`account_tools.find(person, server)` says what a run has of a server:

| | |
|---|---|
| connected | the server's tools marked `readOnlyHint`. The others wait for step 1.4 of [#672](https://github.com/antiv/mate/issues/672), when a change asks first |
| not connected, expired, or refused for too few rights | one tool, `connect_<server>`, whose answer has the link (`connect_answer`) |
| the server doesn't answer, or the person may not use it | none, and a line in the instruction |

Without a person nothing is asked of the server, and `note` gives the instruction a line that
the tools are only for a person signed in to MATE.

The list is kept for five minutes per person and connection, and a failed one for 30 seconds. A
call opens a session of its own with the person's token. The SDK renews the token when it can; when
the service refuses it, the call answers as `connect_<server>` does.

- **ADK:** `AccountToolset`, one per server, answers per run.
- **LangGraph:** tools are part of the compiled graph, so `AgentBuilder.get` builds one for the person
  and what they have (`account_tools.digest`), kept with the graphs made for a run's options. The
  answer of `connect_<server>` is the whole `functionResponse`, as on ADK (`event_translator`).

All of a server's addresses are reached through `outbound.pinned_async_client`, by the rules of the
agent's workspace.

## Ending

Ending has two steps, so that no transaction waits for another company's server and a restart
loses nothing:

1. `end()` turns the row into one of the kind `ended`, in the caller's transaction. Nothing finds
   it as a connection any more.
2. `revoke_ended()` revokes the tokens at the service, writes `account.disconnect` and deletes the
   row. It tries once.

A client registered by hand has a secret, which the settings may no longer hold by then. So it is
kept beside the connection, encrypted, in a row of the kind `client`.

| What happens | Where |
|---|---|
| the person disconnects | `disconnect` |
| the person connects again | `end_replaced`, before the browser goes to the service: revoking the old token afterwards would end the new connection too at services that revoke a whole grant, such as Google |
| an administrator disconnects everyone | `disconnect_all` |
| the agent is deleted | `end_of_agents`, from `agent_cleanup.delete_agent_rows` and the project's deletion |
| the server is removed, the agent moves, the person leaves | `after_change`, which compares every connection with what is there now |

`after_change()` is called after the commit wherever an agent, a member or a user changes. The
job `connected_accounts` does the same every hour, for whatever called nothing. **Code that deletes
agents must call `end_of_agents` first:** SQLite may give a new agent the id of a deleted one.

## Tests

`shared/test/test_connected_accounts.py` runs all of it on the real auth server, against an
authorization server of its own. `test_account_tools.py` adds an MCP server, the stamp and both
runtimes.

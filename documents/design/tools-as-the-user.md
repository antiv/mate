# Design: tools that act as the user

Status: step 5.1 of the 2.6 plan (#649), a design only. The code is planned for 2.7. The
three questions at the end were settled by the maintainer on 2026-12-24, each as proposed.
Added on 2026-12-25 for client apps (#672): runs nobody is at (§2) and what the connect card
holds (§3).

## Problem

Every tool of an agent works with one account: a service account, or a key in the MCP
server's `headers`. An agent that should read *my* calendar, or open an issue in *my* name,
needs an account per person. The usual answer is an integration per service. MCP already
has a standard one: a remote server says where to sign in, the person agrees there, and
the client gets a token of that person for that server only.

So MATE builds this once, for any remote MCP server that supports OAuth.

## What there is to build on (December 2026)

**The specification** ([2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)).
What it asks of a client such as MATE:

- find the authorization server through the MCP server's Protected Resource Metadata;
- use PKCE with S256, and refuse a server that doesn't announce it;
- send `resource` with every authorization and token request, so a token is for one server;
- compare `iss` in the answer with the issuer it started with (new in this version);
- keep client credentials per issuer, never use them with another;
- identify itself, in this order: a client registered by hand, a Client ID Metadata
  Document (the client id is an address where MATE describes itself), dynamic
  registration, which is now deprecated but still common.

**The MCP Python SDK** has all of it since 2.4.0 (2026-12-18), in `mcp.client.oauth`.
`OAuthApp` is made for an application with many users: it keeps tokens per user, server
and account in a store the application supplies, ties a sign-in to the user and the
browser session that started it, refreshes under a lock in the store, and revokes. MATE
is on 2.3.0, whose `OAuthClientProvider` serves one user and is deprecated in 2.4.

**ADK** (2.16.1 here, 2.17.1 newest) can ask for a sign-in (`adk_request_credential`) and
keep the result, but it isn't what we need:

- the service's answer, with its one-time code, comes back as a message of the conversation;
- the tokens are kept under the agent and the run's `user_id`, which isn't always the person
  (§2);
- it sends no `resource`, and finds the authorization server only from a configured issuer,
  not from the MCP server;
- `McpToolset(header_provider=...)` can send a token per person, and keeps the sessions of
  two people apart. But a 401 reaches the model only as "Server returned an error
  response", so MATE couldn't tell that the person has to sign in again.

**LangChain** has `langchain.mcp` (`langchain[mcp]>=1.4.0`, beta), whose OAuth keeps
tokens in memory unless given a store. MATE's LangGraph runtime talks to MCP servers
through the SDK itself (`shared/utils/langgraph/mcp_client.py`), so it needs neither.

**In MATE:** `DBCredentialService` and the `credentials` table are for ADK's flow. They
store tokens in the clear, and with the current ADK a saved OAuth credential can't be read
back. They are not used here.

**Tried, with a script outside the repository** (SDK 2.4.1, ADK 2.16.1 and 2.17.1, a local
server, two people): another user or another browser session can't finish a sign-in;
twenty calls of two people in parallel each used their own token; eight parallel calls
after an expired token made one refresh; a revoked sign-in gives
`AuthorizationRequiredError`. No real provider has been tried yet.

## Proposal

### 1. Settings

An entry of `mcp_servers_config` gets `auth` in place of a key in `headers`:

```json
{"mcpServers": {"calendar": {
    "url": "https://calendar.example.com/mcp",
    "auth": {"type": "oauth"}
}}}
```

| Field of `auth` | |
|---|---|
| `type` | `oauth` |
| `scopes` | a list, instead of what the server suggests |
| `issuer`, `client_id`, `client_secret` | a client registered by hand, for a service that takes nothing else (GitHub's server, for one) |

- Only with a `url`. Saving refuses `auth` beside an `Authorization` header or a `command`.
- `client_secret` is hidden and encrypted as the other secrets of the config are
  (`config_secrets.py`), and has to be entered again when the address changes.
- **Check** in the agent editor runs discovery and says which service people will sign in
  to, how MATE identifies itself there and, for a client registered by hand, the callback
  address to register.
- A server with a shared key keeps working as today. An agent may have both kinds.

MATE serves its Client ID Metadata Document at `/auth/mcp/client.json`. This and the
callback need `MATE_PUBLIC_URL` with https. An installation on `localhost` works with
dynamic registration, or a client registered by hand.

### 2. Who the person is

A token may be used only when MATE itself has checked who is asking. The run's `user_id`
isn't enough: an administrator may run an agent under any id, an app names its users as it
likes, and a widget's visitor picks their own.

So the auth server puts a **person stamp** on a run request, in place of anything the
caller sent, only when all of these hold:

- the request came with a dashboard session or a signed-in app's token (MATE Workroom);
- the run's `user_id` is that same person;
- when it came with an app's token, the request says `"unattended": false`.

The stamp names the person, the agent and the conversation, expires in five minutes and is
signed with a key derived from `MATE_SECRET_KEY`, because the agent server's own port has no
sign-in. Both runtimes check it once, when the run starts. It gives nothing to whoever
reads it later in the session's events: the auth server always replaces it.

**Runs nobody is at.** An app can start runs by itself: MATE Workroom's Automations send the
person's own `/run_sse` on a schedule, with the same token as the chat. For the server the two
look the same, so the app says which it is, in `unattended` beside `new_message`: `false` for
a message the person sent, `true` for a run the app started. The app repeats it on every
request of the run, a client tool's result included.

- `true` gives no stamp, and so does a request without the field. An app released before 2.7
  doesn't send it, and its scheduled runs shouldn't start using accounts because the server
  was upgraded.
- The auth server takes the field out before it forwards the request, and answers 400 when it
  isn't a boolean.
- It protects the person from an honest app's schedule, not from a dishonest app: one that
  holds the person's token can claim that they are there.

| Run | Acts as the person |
|---|---|
| Work Room, dashboard chat | yes |
| MATE Workroom, a message the person sent | yes, with `"unattended": false` |
| MATE Workroom's Automations | no: nobody is there |
| An administrator running as someone else | no |
| `/v1`, with a personal access token or an app key | no: one token often serves a whole app |
| Widget | no: the visitor isn't signed in |
| Slack, Telegram, WhatsApp | no, for now (question 3) |
| Triggers, A2A, MCP, evals | no: nobody is there |
| Voice (`/run_live`) | no, for now: it has no run request to stamp |
| Basic auth and the administrator's bearer token | no: scripts |

**Without a person** the server's tools are left out and nothing is sent to it. The agent's
instruction gets one line saying that these tools work only for a person signed in to
MATE, so that it says so instead of making an answer up. The editor says the same beside
the server, and the trigger's form warns when its agent has such a server.

### 3. Where the person agrees

Always in the browser, on MATE's own page first, whichever client the chat is in:

1. The agent has one tool per server that isn't connected, `connect_<server>`. When it needs
   the account, it calls the tool. The answer holds the link, so a client that knows nothing
   about this still shows it in the text. The Work Room and MATE Workroom draw a card
   with **Connect**. The run ends normally; nothing stays paused.
2. The link opens `/auth/mcp/connect` on MATE, which asks for the usual login if needed. The
   page names the agent, its workspace, the service, its host and the MATE account, and
   says what agreeing means: the agent acts in your account when you talk to it, and what
   it reads there becomes part of the conversation, which the workspace's administrators
   can open. **Continue** is a form with a nonce, never an automatic redirect.
3. The service's own sign-in and consent.
4. `/auth/mcp/{issuer}/callback` finishes only for the same MATE user in the same browser
   session. Otherwise someone could send a colleague a link and have the colleague's
   account connected to their own user.
5. The page says to go back to the chat. The card turns to **Connected**, and the next
   message has the server's tools.

The same card comes back when a sign-in has expired or a tool needs more rights
(`insufficient_scope`); then it says which.

**What the card is drawn from** is the tool's `functionResponse`, the same on both runtimes, and
part of the client contract:

```json
{"message": "The person has to connect their account: https://mate.example.com/auth/mcp/connect?...",
 "mate_connect": {"server": "calendar", "server_id": "300de2307c352a81",
                  "host": "calendar.example.com", "reason": "not_connected",
                  "scopes": ["calendar.read"],
                  "url": "https://mate.example.com/auth/mcp/connect?..."}}
```

- `reason` is `not_connected`, `expired` or `more_rights`. `scopes` are the rights asked for,
  empty when the server names none.
- A client draws the card only when `url` is `/auth/mcp/connect` on the MATE server it is signed
  in to. Any tool can answer with a `mate_connect` of its own.
- An app opens `url` in the system's browser, not in a web view of its own: the person may be
  signed in there already, and some services, Google among them, refuse a sign-in in a web view.
- While the card is open, an app asks `GET /api/client/connections?agent=` whether the account
  is connected. A card in the history is drawn from the same answer.

**Connected accounts**, a page in the account menu beside Connected apps, lists the person's
connections with agent, service, rights, when connected and when last used, and
**Disconnect**. An administrator sees in the agent editor how many people are connected and
can disconnect all, but not use or read any.

For clients: `GET /api/client/connections?agent=`, `DELETE /api/client/connections/{id}`,
and `connections` in the `features` of `/api/client/info`.

### 4. One connection per person and root agent

A connection belongs to a person, a workspace, a root agent and a server's exact address.
The agent's sub-agents use it when the server is in their settings. Another agent asks for
its own agreement, even for the same service: whoever agreed to a calendar assistant didn't
agree to an agent somebody makes next month.

The key uses the agent's row id, not its name, so a rename keeps connections and a new agent
under an old name gets none. A changed address finds no token, so an administrator can't
point an existing connection at a server of their own.

### 5. Storing, refreshing, revoking

**Storage:** one table, `account_connections`, behind the SDK's `OAuthStore`: the store's key
(unique), its kind (a connection, a sign-in in progress, a registration), the person, the
workspace, the agent, the server, the value, a revision, when it expires, when it was made
and last used.

- The value is encrypted (`EncryptedText`). **Without `MATE_SECRET_KEY` connecting is
  refused**, also in development: other secrets fall back to plain text, a person's
  account shouldn't.
- The SDK's compare-and-set is an update that names the revision it read, on all three
  databases. The value itself can't be compared: encrypting it twice gives two texts.
- Tokens never go into the session, its state, events, traces, logs, exports, versions,
  templates or the browser.

**Refreshing** is the SDK's: shortly before expiry, or once after a 401, under the lock in the
row. This matters: some services treat a second use of an old refresh token as theft and
end the sign-in. A refused refresh asks the person to connect again. An unreachable
service keeps the connection and fails the call.

**Ending a connection** deletes the row and revokes the token at the service when it offers
that; if it can't be revoked, the page says so. It happens when:

- the person disconnects, or an administrator disconnects all;
- the server is removed from the agent, or its address changes;
- the agent is deleted, or moved to another workspace;
- the person leaves the workspace, or their user is deleted.

A copied, exported or imported agent takes no connections along. Connecting, ending and an
expired sign-in are audit entries, without tokens.

### 6. The tools, on both runtimes

One module opens the server with the SDK's client and the person's `UserAuth`, and both
runtimes use it for servers with `auth`; other servers keep today's code.

- **ADK:** a toolset of our own beside `McpToolset`. ADK asks it for tools at each step, so
  it answers per person. Going around `McpToolset` is what makes the 401 readable.
- **LangGraph:** the tools are part of the compiled graph, which is cached per agent. For an
  agent with such a server the cache key gets the person and what they have connected, in
  the bounded cache that runs with options already use.
- **The list of tools** may differ per person, so it is cached per connection, for five
  minutes, and never shared.
- **Subtasks** (`subagent_delegation_tool`) get the parent run's person.
- **Outbound rules** hold for every address the server names, not only its own: discovery,
  registration and tokens go through a client that connects only to checked addresses, as
  a knowledge source's do (`outbound.pinned_http_client`, which needs an async twin).

### 7. Changes ask first

What an agent reads in a mailbox may tell it to send mail. So a tool of such a server asks
the person in the chat before it runs, unless the server marks it `readOnlyHint`. It uses
the existing approval card and rules. The administrator can turn this off for named tools
(`without_asking` in the server's `auth`).
The mark is only the server's word, but the administrator chose the server.

When the agent's approvals are decided in the inbox, an administrator decides, as today. The
request remembers that the paused run had a person, and only then is the resumed run
stamped for them.

## What is kept from whom

| Who tries | What stops them |
|---|---|
| Another member, with the same agent | the key holds the person; the stamp has to match |
| An administrator running as the person | no stamp |
| An administrator who changes the server's address | the key holds the address |
| Another agent, or another workspace | the key holds the agent and the workspace |
| Someone who sends a sign-in link | the callback needs the user and browser session that started it |
| A server that names internal addresses | the pinned client |
| A server that mixes up two services | `iss`, and a callback address per issuer |
| Someone with a copy of the database | encryption; the key isn't in it |

**What it doesn't stop,** and the guide has to say:

- An administrator decides what the agent is told and which other tools it has, so they
  can make it misuse an account while the person talks to it. Changes ask first, but
  reading doesn't.
- What the agent read stays in the conversation, for as long as conversations are kept,
  and goes to the agent's model.
- Code that runs on the server (`code_executor`, a stdio server) can read `MATE_SECRET_KEY`.
  An agent tree with `code_executor` therefore can't have a server with `auth`, but one
  elsewhere on the installation is still a risk until the sandbox.

## Not in the first version

- Working for a person who isn't there (triggers, an app's scheduled runs). It needs an
  agreement of its own, with an end date.
- Sign-in managed by a company for all its people (MCP's enterprise-managed authorization).
- A server that asks for another sign-in in the middle of a call (URL elicitation).
- Several accounts of one service for one agent. The SDK allows it.
- Standalone builds: they have no MATE sign-in, so such a server is left out, with a warning.

## Work for 2.7, one PR each

1. `mcp>=2.4.1`, the table on three databases, the store and the pinned client.
2. The settings and **Check**, the connect page and callback, Connected accounts, and every way
   a connection ends.
3. The person stamp with `unattended`, and the tools on both runtimes.
4. Asking before changes, the card in the Work Room, the client routes, and the card and
   `unattended` in `docs/dev/client-contract.md`.
5. A security review against the table above, user and dev guides, and a trial with three real
   services: one per way of identifying MATE.

Drawing the card and sending `unattended` in MATE Workroom is work in its own repository.

## Settled questions

Settled by the maintainer on 2026-12-24, each as proposed:

1. **One agreement per agent, or per workspace:** per root agent (§4). Per workspace would
   mean fewer sign-ins, but any new agent of the workspace could use an account its owner
   never agreed to give it.
2. **Changes ask first by default:** yes, and an administrator can turn it off per tool (§7).
3. **Slack, Telegram and WhatsApp:** not in the first version. A workspace's administrators
   hold the platform's secret, so they could send a message in anyone's name and have the
   agent open that person's account. In a group, everyone would read the answer.

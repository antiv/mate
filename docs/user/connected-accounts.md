---
title: Connected accounts
summary: Let an agent use your own account at another service, such as your calendar, see which agents can, and end it. How an administrator sets such a server up.
audience: user
order: 118
covers:
  - server/connection_routes.py
  - shared/utils/connected_accounts.py
  - shared/utils/account_tools.py
  - templates/connect_account.html
  - templates/base.html
---

# Connected accounts

An [MCP server](tools-and-mcp.md#connect-an-mcp-server) usually has one key, and every
conversation with the agent uses it. A server can instead ask each person to sign in, so
that the agent sees your calendar when you talk to it, and a colleague's when they do.

**Changes ask first.** What an agent reads in your mailbox may tell it to send mail. So before
each call that may change something, the chat shows a card with what the agent wants to do, and
nothing happens until you click **Approve**. See [Before the agent changes
something](#before-the-agent-changes-something).

## When an agent uses your account

Only when you talk to it yourself, signed in to MATE: in the Work Room, in the dashboard's
chat, or in an app you signed in to, for a message you sent.

Everywhere else the agent doesn't have the service's tools, and says so when they are
needed: in a widget, Slack, Telegram or WhatsApp, by voice, through the API (`/v1`, a personal access
token, Basic auth), in a [trigger](triggers.md), an app's scheduled run or an evaluation, and when an
administrator runs the agent as you.

A [subtask](subagent-delegation.md) that the agent starts while you talk to it can use your
account too, when it is given the agent's MCP servers.

## Connecting your account

When the agent needs an account you haven't connected, the Work Room shows a card with
**Connect**, and the agent's answer has the same link. The same happens when the sign-in has
expired, or the service wants more rights than you gave.

1. Click **Connect**, or open the link. It leads to MATE's **Connect your account?** page. If you are not signed
   in to MATE, the login page opens first.
2. The page names the agent, its workspace, the service and your MATE account. **Continue**
   takes you to the service.
3. Sign in there and allow access. The service shows what you are allowing.
4. MATE says **Connected**. Go back to the chat, where the card says so too, and ask again.

To connect again, for example with another account, open the link once more. **Continue** then ends
the connection you have, also at the service, before you sign in. If you stop there, you have none.

Finish in the browser where you started, signed in as the same person. Otherwise nothing is
connected: a link somebody sent you can't connect your account to theirs.

Each agent has its own connection, also for the same service. Only you can use yours. What
the agent reads in your account becomes part of the conversation, which the workspace's
administrators can open and the agent's model receives.

## Before the agent changes something

A tool runs without asking only when the service marks it as read-only, such as listing events.
For every other one the chat shows a card with the tool, the service and everything the agent
would send. Read it before you click **Approve**. After **Reject** nothing is done, and the agent is
told so. Each approval is for that one call.

- **An administrator decides instead of you** when the agent's [approvals](approvals.md) are
  set so. The card then says that it waits for them. Once they approve, the call runs in your
  account, and the reply comes to your conversation.
- **When you are no longer connected** by the time a call is approved, nothing is done, and the
  agent asks you to connect again.

## What an administrator can and can't do

Nobody else can act in your account: not another member with the same agent, and not an
administrator, also when they run the agent as you. But whoever sets up an agent decides what it
is told and which other tools it has, and reading doesn't ask first. So an agent can be made to
read something in your account while you talk to it, and to pass it on with another tool. Connect an
account only to an agent whose administrators you trust with it, and allow no more rights than it needs.

## Seeing and ending connections

Open the user menu (your initials, top right) and choose **Connected accounts**. The list
shows your connections in every workspace: the service, the agent, the rights you gave, when
you connected and when the agent last used it.

**Disconnect** deletes MATE's access and asks the service to end it too. When the service
doesn't confirm that, MATE says so: remove MATE in your account settings there.

Some services, Google among them, end everything you allowed MATE when one connection ends. If
another agent uses the same service, connect it again when it asks.

A connection also ends by itself when

- the server is removed from the agent, or its address changes,
- the agent is deleted or moved to another workspace,
- you leave the workspace, or your MATE user is deleted.

While the agent is disabled, or its roles don't let you use it, the connection is kept but
can't be used.

## Setting up such a server

For administrators. On the agent's page, under **MCP servers**, give the server `auth` in
place of an `Authorization` header:

```json
{
  "mcpServers": {
    "calendar": {
      "url": "https://calendar.example.com/mcp",
      "auth": { "type": "oauth" }
    }
  }
}
```

**Check** beside the server's name asks the service how people sign in there, without saving
anything. It answers with where that is, the rights MATE would ask for, and what is missing.

The server needs:

- **`MATE_SECRET_KEY`.** Without it no account can be connected, since accounts are only
  stored encrypted.
- **`MATE_PUBLIC_URL`,** MATE's `https` address: the service sends people back there. On your
  own computer, at `http://localhost`, it can stay empty.
- **An agent whose code doesn't run on the server,** its sub-agents and the nodes of its graphs
  too: that code could read the key. The code executor [in the sandbox](tools-and-mcp.md#where-an-agents-code-runs) is fine.

An agent elsewhere on the same MATE whose code runs on the server, or an MCP server that MATE starts
with a `command`, can still read the key, and with it everyone's accounts. Move such code to the
sandbox, and start only commands you trust.

| Field of `auth` | |
|---|---|
| `type` | `oauth` |
| `scopes` | a list of the rights to ask for. Without it, MATE asks for those the server suggests, which may be all it has |
| `without_asking` | a list of the server's tools that run without asking the person first, such as `["create_draft"]` |
| `issuer`, `client_id`, `client_secret` | for a service where MATE has to be registered by hand |

Beside each server is how many people have connected their account. You can't see who, or
use their accounts. **Disconnect everyone** ends them all. A sub-agent's server counts on the
page of its root agent.

### Which tools ask

Every tool that the service doesn't mark as read-only asks the person before each call. That the
mark is right is the service's word.

- To let a tool run without asking, name it in `without_asking`. An agent can't do this for
  another agent, or for itself.
- **Approvals** on the agent's page adds to it: [rules](approvals.md) can refuse a call by its
  arguments, and a tool named there asks even when it only reads. A rule can't let a tool through
  that asks by itself. For a tool that asks only sometimes, name it in `without_asking` and give it
  a rule that asks.
- **Who decides a request from a chat** in the same dialog counts for these tools too. The dialog
  wants at least one tool or rule: name one of the server's tools.

### Registering MATE by hand

Many services know MATE from its description, or let it register itself. Others, Google and
GitHub among them, want an app registered first. **Check** then shows the callback address.
At the service, create an OAuth app for the web with that address, and put what it gives you
in `auth`:

```json
{
  "url": "https://calendarmcp.googleapis.com/mcp/v1",
  "auth": {
    "type": "oauth",
    "issuer": "https://accounts.google.com",
    "client_id": "1234.apps.googleusercontent.com",
    "client_secret": "${GOOGLE_CALENDAR_CLIENT_SECRET}",
    "scopes": ["https://www.googleapis.com/auth/calendar.events.readonly"]
  }
}
```

A `${NAME}` is read from the server's environment; only a platform administrator can save
one. A secret typed in is hidden once saved, as [other keys](tools-and-mcp.md#keys-in-an-mcp-servers-settings) are.

- **Google:** follow [Google's guide](https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server)
  for a client of the type **Web application**. Google suggests every right the server has, so
  name the ones you need in `scopes`.
- **GitHub:** the `issuer` is `https://github.com/login/oauth`, and the server
  `https://api.githubcopilot.com/mcp/`. GitHub has no address where MATE could end its access, so
  after **Disconnect** each person also removes MATE under
  [Authorized OAuth Apps](https://github.com/settings/applications); until then the token MATE had
  stays valid at GitHub.

The agent gets the service's list of tools anew every five minutes. When the service wants
a right that isn't in `scopes`, connecting again wouldn't give it, so the agent answers with the
name of the right instead of a link. Add it to `scopes`.

A [standalone build](../dev/standalone-build.md) has no sign-in, so it has none of these tools.

## In the audit log

`account.connect` and `account.disconnect` say who, which agent and which service, and for the
second why, and whether the service confirmed it. See [Usage and audit](usage-and-audit.md).

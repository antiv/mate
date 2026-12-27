---
title: Tools and MCP servers
summary: Give an agent built-in tools, connect external MCP servers, and require approval before a tool runs.
audience: user
order: 30
covers:
  - templates/dashboard/modals/approval_settings_modal.html
  - static/js/approval-settings.js
  - templates/dashboard/modals/config_modals.html
  - static/js/agent-tools.js
  - server/client_tools.py
  - shared/utils/tools/tool_factory.py
  - shared/utils/tools/mcp_tools.py
  - shared/utils/config_secrets.py
  - shared/utils/langgraph/hitl.py
---

# Tools and MCP servers

A tool is something an agent can do besides writing text: search the web, read a
file, call another system. Tools are set per agent, in the **Tools** section of
the agent's page (**Studio → Agents**, then the agent).

There are two kinds. **Built-in tools** ship with MATE and are switched on in
**Tool Configuration**. **MCP servers** are external tool providers that you connect
in **MCP Servers Configuration**.

## Switch on built-in tools

Open the agent's page and its **Tools** section, tick what the agent needs and
**Save**. The same settings are shown as JSON below the checkboxes; some tools can
only be adjusted there. In the Visual Builder they are in a dialog.

| Tool | What the agent can do | Needs |
|---|---|---|
| Web search (`google_search`) | Search the web. | Nothing. With a Tavily key on the server, results come from Tavily; without one, from DuckDuckGo. |
| **Google Drive** | List and read files in a Drive folder. | A Google service account on the server. Set by a platform administrator, and only in a workspace allowed the server's credentials (Default always). |
| **Google Calendar** | Check availability, list and create events. | The same service account, and the calendar shared with its email address. Set the calendar, timezone, working hours and appointment length in the dialog. Set by a platform administrator, and only in a workspace allowed the server's credentials (Default always). |
| **Browser** | Open pages, click and type in a browser running on the server. Watch it in the Work Room's Browser panel. | Private and local addresses are blocked unless the administrator allows them. |
| **Image Tools** | Generate images. Type any LiteLLM image model in the dialog (suggestions list common ones), or leave it empty for the server's default, set under [Settings](settings.md). | An API key for the chosen model's provider. |
| **Image Editing** (`image_editing`) | Change an existing image as described ("make the background white") and save the result as a new one: the image the person attached last, one at a public web address, or one the agent made earlier in the conversation. | A model that can edit images, such as `gpt-image-1` or `gemini/gemini-3.1-flash-lite-image`, and its provider's API key. Empty is the same default model as for Image Tools; the built-in one, `dall-e-3`, can't edit. |
| **Image Data Extraction** | Read structured data out of an image. | A vision model, set in the dialog. |
| **Memory Blocks** | Read and update the project's shared notes. See [Memory blocks](memory-blocks.md). | Nothing. |
| **User Profile** (`user_profile`) | Keep, read and forget facts the person it is talking to said about themselves, such as their name or their preferences. The facts are the root agent's; the **Users** page lists them. | Nothing. Off for a new agent. Agents made before 2.5 had it without the option and keep it turned on, but for MATE Help. |
| **Hand over to a person** (`handoff`) | Pass the conversation to an operator of your team, and stop answering in it. Words the person writes can do the same. See [Handing a conversation to a person](handoff.md). | A person in the conversation (a widget visitor, a Slack user, a signed-in user). Off for a new agent. |
| **Knowledge** | Search the documents of the project's knowledge sources (uploads, sites, Google Drive, S3) and cite them: each result gives the source's name, the document's title, its link and the excerpt. Tick the sources it may search (none ticked: all of the project's) and set **Results per search** (5 by default, at most 20). | Sources in the agent's project, on the [Knowledge](knowledge.md) page. |
| **Create Agent** | Create, read, change and delete other agents, and list the [model groups](model-groups.md) they can be on. | Nothing. Give this only to agents you trust to redesign your setup. |
| **Code Executor** | Run Python and shell commands. | See [Where an agent's code runs](#where-an-agents-code-runs). |
| **Shop (E-commerce)** | Show a catalog, keep a cart, take orders. Edit the catalog, currency and shop name in the JSON. | `vendor_email` to email orders; `partner_key` to list them under **Shop Orders**. These two are set by a platform administrator, and work only in a workspace allowed the server's credentials (Default always); elsewhere the shop takes orders without them. |
| **Subagent Delegation** | Split a task and hand the parts to temporary helper agents that run in parallel. | Nothing. Limits and the helpers' model are set in the JSON. |
| **CV Tools** | Work with CVs stored in Google Drive. | The Google service account. Set by a platform administrator, and only in a workspace allowed the server's credentials (Default always). |
| **Skills** | Load the instructions of the workspace's [skills](skills.md) ticked here when a request fits one, and read their reference files. | Skills on the **Skills** page. |
| **Client Tools** | Use the tools an app such as MATE Workroom, the desktop app, runs on the person's own computer, such as reading a file they allowed. See [Tools an app runs on your computer](#tools-an-app-runs-on-your-computer). | A root agent, and an app [signed in](connected-apps.md) as the person. |
| Documentation (`docs`) | Search and read MATE's own documentation. Admins get every section, anyone else the user guides. See [Help in the dashboard](help.md). | Nothing. There is no checkbox; add `"docs": true` in the JSON. |

The [tool reference](../reference/tools.md) lists every key the JSON accepts.

An agent with **User Profile** ticked is given the profile of the person it is
talking to with each conversation, and so are the sub-agents of a root agent that has
it ticked. Other agents are not given it.

The profile is a list of short facts, each kept with `remember_about_user` (one fact,
at most 300 characters) and deleted with `forget_about_user`. The facts belong to the
root agent: it and its sub-agents share them, and another root agent, in the same
workspace or another, has its own. A fact is kept for a year after it was last saved;
saving the same fact again renews it. Up to 20 facts, the ones that best fit the
person's latest message, are given to the model, after any profile text written before
2.5. The older `update_user_profile` saves nothing any more and tells the agent to use
the new tools.

What an agent saves is checked first, as a fact [long-term memory](long-term-memory.md)
keeps: a fact with a password, a card or social security number, or an API key in it
is refused, and the agent's output guardrails can block or redact it. A refused fact
is not kept, and the agent is told why. A conversation without a known person (an
anonymous caller) keeps nothing.

## Where an agent's code runs

With **Code Executor** ticked, choose under **Code runs**:

- **In the sandbox**, which a newly ticked agent has: a container apart from the server. The
  code has no network and can't read the server's files or keys. It finds Python with
  matplotlib, numpy, openpyxl, pandas, Pillow and pypdf, and can't install more. The
  agent gets back what the code prints, and **files it makes**, such as a chart or a
  spreadsheet, appear in the conversation: up to 10 from one run, 20 MB together. The agent can
  use a file it made in a later run of the same conversation, and open one you attach to a
  message, an Excel file (`.xlsx`) too.
- **On the server:** with the server's permissions. The code can read its keys, and with them
  everyone's [connected accounts](connected-accounts.md). An agent that had the code executor
  before 2.7 stays here until you choose the sandbox. Try it first: code that reads a file on
  the server, uses the network or another package won't work there.

If the page says that the installation has no sandbox, the agent doesn't get the tool.
`docker compose up` starts one; for other installations see
[The sandbox](../dev/sandbox.md#without-compose).

Only a platform administrator changes this. An agent with a widget key, or one that an app may
call with an [app key](app-keys.md), doesn't get the code executor at all, and neither do the
agents below it.

An agent with the code executor also runs the scripts of its [skills](skills.md#scripts), in
the same place.

## Tools an app runs on your computer

With **Client Tools** ticked, an app such as
[MATE Workroom](https://github.com/antiv/mate_workroom), the desktop app, can offer the
agent tools it runs itself, on the person's computer: reading a file in a folder they allowed, or a
local MCP server they set up. The app sends the tools with each message, and the agent
sees them beside its own.

- **The app runs them, not the server.** When the agent calls one, the app runs it,
  usually after asking the person, and sends back the result. The agent then goes on.
- **The agent's approvals apply to them.** Name a client tool under
  `require_confirmation`, or give it [rules on its arguments](#rules-on-arguments), by
  the name the app gives it, such as `local_run_code`. A call that asks shows the
  approval card first, and the app is handed the call only once the person approves it.
  The card says why it asks: the rule's reason, never its condition, or that the tool
  always asks. A call a rule refuses never reaches the app, and the agent is told the rule's reason.
  The person chatting answers these cards, whatever **Who approves** says: only the app
  can run the tool. What the app asks on its own comes on top. For an agent with
  client tools ticked, the approvals dialog lists MATE Workroom's under **Tools on the
  person's computer**: `local_run_code`, `local_write_file`, `local_read_file`,
  `local_list_directory` and `get_local_time`. Click one to add it to the tools that ask
  first; the rule and **Try** fields suggest the names too.
- **The agent's own tools keep their names.** An app's tool named like one of the
  agent's tools, an MCP server's included, is left out, and the agent's tool runs.
- **What the rules can't do.** They decide which calls the server hands the app. An
  app that runs a call it wasn't handed does so on the person's computer, without the
  server, and its result doesn't reach the agent. A tool the app declares under another
  name has no rules under that name; the audit log records each result by the name the
  app gave.
- **Only on the agent you tick.** Root agents only: a sub-agent never gets them. The
  chat widget on a website never passes them. The **Desktop Assistant** and
  **MATE Workroom Showcase** templates have them ticked, and ask before every
  `local_run_code`, so code runs on the person's computer only once they approve the
  card, whatever MATE Workroom is set to ask. A project made from an earlier version
  gets this with **Check for Updates**. The showcase is a root agent
  with a researcher and a coder under it, and MATE Workroom opens it first when it
  connects to a server that has it.
- **What comes back is checked.** A result goes through the agent's
  [guardrails](guardrails.md) like a message. A guardrail that blocks it gives the
  agent an error in its place, and one that redacts it gives the redacted text.
- **What the audit log keeps.** Each result is recorded as `client_tool.result`, with
  the tool's name and whether it returned, failed, or was blocked or redacted. What the
  file or tool returned is not kept there. See [Usage and audit](usage-and-audit.md).

Tools a client sends on the [OpenAI-compatible API](personal-access-tokens.md), such as
a coding assistant's, work on an agent exposed as a model, with or without this box.

## Ask before a tool runs

To make an agent pause and wait for the person's approval before it uses a tool,
list the tool's function name under `require_confirmation` in the JSON:

```json
{
  "memory_blocks": true,
  "require_confirmation": ["delete_shared_block"]
}
```

The name is the one the model sees: a function of the tools above, or a tool of one of
the agent's MCP servers. With several servers, it holds for each tool of that name. A
tool that can't ask is left out of the agent, with an error in the server's log.

When the agent reaches the tool, the chat shows an approve/reject card with the
tool's name and arguments, and the agent waits. Approve and the tool runs; reject
and the agent is told it may not. The paused conversation is saved, so it can be
answered later, even after the server has restarted.

If the agent asks for several approvals at once (it wants to run the tool more
than once in the same step), each gets its own card, and each answer runs or skips
only that call:

- the agent carries on once every card has been answered;
- the exception is the ADK runtime with `RESUMABILITY_ENABLED` off, the default:
  there the agent replies after the first answer, treating the calls not yet
  answered as still waiting, and answering them later still runs or skips them.

Each card is answered once: a second click, or an answer after an administrator
decided, is not passed on to the agent.

### Who approves, and who is told

The easiest way to set this is the **Visual Builder**: select the agent and click
**Configure** under **Approvals**. On the agent's page, **Approval settings** in the
**Tools** section opens the same dialog; there the settings are stored with the
agent's next **Save**. The dialog has:
- the tools that ask first;
- rules on arguments, and **Try a call** ([below](#rules-on-arguments));
- who decides a request from a chat;
- where to send a message when a request waits;
- how long to wait before rejecting.

It checks what you enter before it saves. The panel then shows a summary, such as
"1 tool · an administrator decides · tells slack".

In the agent's JSON, `require_confirmation` is then an object instead of the list:

```json
{
  "require_confirmation": {
    "tools": ["issue_refund"],
    "approver": "inbox",
    "notify": {"type": "slack", "url": "https://hooks.slack.com/services/..."},
    "expires_after_minutes": 120
  }
}
```

| Setting | What it does |
|---|---|
| `tools` | The tools that ask first, as in the list |
| `approver` | Who decides a request from a chat. `chat` (the default): the person chatting. `inbox`: only an administrator, on the [Approvals](approvals.md) page; the chat's card has no buttons and says it waits for an administrator. `either`: both, and the first answer counts |
| `notify` | Where to say that a request waits for an administrator. `type` is `http`, `email`, `slack`, `discord` or `telegram`, with `url`, or `to` for email, as for an [alert rule](alerts.md); for `slack`, a `channel` instead of `url` is posted by the workspace's Slack app with buttons; `telegram` takes a `channel`, a chat id, posted by the workspace's Telegram bot with buttons |
| `expires_after_minutes` | How long a request waits for an administrator before it is rejected. Without it, a day |
| `approver_role` | An agent role of the workspace whose members decide the requests too, besides owners and admins, never one of their own run (see [Members who decide](approvals.md#members-who-decide)) |
| `rules` | Rules on a call's arguments, per tool ([below](#rules-on-arguments)) |

- **A run nobody is chatting in** always waits for an administrator, whatever
  `approver` says (below).
- **The message** names the agent, the tool, where the run came from and the
  arguments' names, not their values, with a link to the request.
- **Without `notify`:** an agent of the Default workspace uses the destination your
  administrator set (`APPROVALS_NOTIFY_TYPE`, `APPROVALS_NOTIFY_URL`,
  `APPROVALS_NOTIFY_TO`, `APPROVALS_NOTIFY_CHANNEL`). Agents of other workspaces get no
  message.
- **A Slack channel** instead of a webhook URL (`"notify": {"type": "slack", "channel":
  "#approvals"}`) is posted by the workspace's Slack app with Approve and Reject: see
  [Deciding in Slack](approvals.md#deciding-in-slack).
- **The link** is a full address when `MATE_PUBLIC_URL` is set.
- **Saving checks the settings.** An unknown `approver`, a `notify` without its
  address, an expiry that isn't a whole number of minutes, or a rule that isn't valid
  is refused.

### Rules on arguments

A tool can have rules on its arguments instead of asking on every call. Each rule has
a condition (`when`) and an outcome (`then`): `ask`, or `refuse`.

In the approvals dialog, **Add a rule** adds a rule with four fields:
- the tool's name;
- the condition;
- **asks** or **refuses**;
- an optional reason, which the agent is told when the rule refuses, and the approver
  sees when it asks.

The trash button removes a rule. A rule with no tool or no condition stops the save
and says which rule it is. A condition that isn't valid is refused when the agent is
saved, with the reason.

**Try a call** shows what a call would do with the rules as they are in the dialog,
before you save. Enter the tool's name and its arguments as JSON, such as
`{"amount": 150, "currency": "EUR"}`, then click **Try**. The answer is one of:
- **Runs without asking**;
- **Asks for approval**, naming the rule;
- **Refused**, with what the agent would be told.

Try also says when a rule can't be checked and why, such as `amount is missing`.

In the agent's JSON, the rules look like this:

```json
{
  "require_confirmation": {
    "tools": ["send_mail"],
    "rules": {
      "issue_refund": [
        {"when": "amount > 100", "then": "ask"},
        {"when": "currency not in ['EUR', 'RSD']", "then": "refuse", "reason": "Only EUR and RSD refunds"}
      ]
    }
  }
}
```

A condition uses the call's argument names. It can contain:
- `customer.country` for a field inside an object;
- numbers, `'text'` or `"text"`, `true`, `false`, `null`, and lists such as `['EUR', 'RSD']`;
- the comparisons `==` `!=` `<` `<=` `>` `>=`, `in` and `not in`;
- `and`, `or`, `not` and parentheses.

Nothing else is accepted, and saving the agent says which rule is wrong and why.

- **The strictest outcome counts:** refuse before ask, ask before run. The order of
  the rules doesn't matter.
- **When a rule can't be checked, the call asks,** even if the rule says refuse. That
  happens when an argument it names is missing, or has another type, such as
  `"5000"` as text where `amount > 100` expects a number, or is not a real number
  (NaN or infinity). It also happens when `'text' in field` meets a list in the field
  and no item equals the text but one contains it, such as `'@rival.com' in to` with
  `to` a list of addresses.
- **Text is compared without regard to case,** spaces around it, invisible characters
  and look-alike forms: `country == 'RU'` matches `ru`, `RU ` and the fullwidth `ＲＵ`,
  and `'DROP' in query` matches `drop table`. `<` and `>` compare text as it is.
- **No rule matches:** the call runs. If the tool is also in `tools`, it asks.

What happens to a call:

- **Refused:** the tool doesn't run. The agent is told the call was refused, with the
  rule's `reason`, or that a rule on its arguments refuses it. It never sees the
  condition. The refusal is in the audit log as `approval.refused_by_rule`, with the
  rule, but not the arguments.
- **Asked:** the call waits for approval like any other. The card shows the rule's
  `reason` (or that a rule asks), not its condition. On the
  [Approvals](approvals.md) page the request shows the rule's condition as **Asked
  by rule**.
- **Run:** the tool runs without asking.

The rules hold for a tool of an MCP server too, on both runtimes, and for a
[subagent](subagent-delegation.md), which keeps its parent's settings.

### When nobody is chatting

A run that nobody is chatting in has no card to click. Examples are a trigger, an
A2A or MCP call, the OpenAI-compatible API, Slack, Telegram, WhatsApp and an eval. Such a run stops at
the tool and its request waits for an administrator of the workspace.

- **Approving** runs the tool, and the agent carries on.
- **Rejecting** tells the agent it may not.
- **Either way,** the run continues from where it stopped, and a trigger then sends
  its answer to its destination (see [Triggers](triggers.md)).
- **Nobody decides:** after a day the request expires, as if it had been rejected.
  The agent's `expires_after_minutes` changes the wait; so does your administrator,
  for every agent without one (`APPROVALS_EXPIRE_MINUTES`, in minutes).
- **The agent is deleted first:** its waiting requests are cancelled.

An administrator decides on the **Approvals** page: see [Approvals](approvals.md).

### The record

MATE keeps a record of each request:
- the agent, the tool and its arguments;
- where the run came from;
- who answered, and how.

Each decision goes into the audit log (see [Usage and audit logs](usage-and-audit.md)):
`approval.approved`, `approval.rejected`, `approval.expired` or `approval.cancelled`,
with who decided and an administrator's note. The audit entry doesn't hold the
arguments.

## Connect an MCP server

MCP (Model Context Protocol) is a standard way for a program to offer tools to
agents. Many products publish an MCP server; connecting one gives the agent all of
its tools.

Open the agent's page and its **MCP servers** section, and enter a JSON mapping with
one entry per server:

```json
{
  "mcpServers": {
    "issues": {
      "url": "https://mcp.example.com/mcp",
      "headers": { "Authorization": "Bearer ${ISSUES_TOKEN}" }
    },
    "files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]
    }
  }
}
```

- An entry with a `url` is reached over HTTP. Add `headers` for authentication, and
  `"transport": "sse"` for an older server that only speaks SSE. Only `http` and
  `https` addresses are accepted.
- An entry with `command` and `args` is started on the MATE server as a subprocess.
  `env` passes it environment variables.
- `timeout` is the number of seconds to wait for a tool call (60 if not set).
- A result that a remote server sends as an event stream may have 16 MB; a larger one is
  an error the agent gets. A server that answers with JSON, and a stdio server, have no
  such limit.
- Write a secret as `${NAME}` and MATE reads it from the server's environment
  instead of storing it with the agent. If that variable is not set, the server is
  skipped rather than called without its credential.
- With `"auth": {"type": "oauth"}` in place of `headers`, each person connects their own
  account, and the agent has the tools only when it talks to a person signed in to MATE. A
  tool that may change something asks them first:
  see [Connected accounts](connected-accounts.md).
- A server with `command` and a `${NAME}` reference can only be set by a platform
  administrator, and a server with `command` runs only for agents of the Default
  workspace or of one a platform administrator has enabled code for. Outside the
  Default workspace, a server `url` on the server's own network (such as
  `localhost`) is skipped too (see [What only a platform administrator can set](agents.md#what-only-a-platform-administrator-can-set)).

## Use your agents from other tools

### Keys in an MCP server's settings

A key written into the settings is hidden once saved: in its place the dashboard, an
export and an agent that reads the configuration see `__stored__`. This covers the values
of `env` and `headers`, arguments and addresses that carry a key, and, in the tool
settings, the address that approval notifications go to, after its host. A `${VAR}` reference stays as
written, since it holds no key.

- **Leave `__stored__` as it is** and saving keeps the key. Type over it to change it.
- **Changing the server's address, command or arguments** takes its keys again: a stored
  key is sent only where it was sent before. So does renaming the server.
- **A copy, or an import as a new agent,** doesn't take the keys along. Copy asks you to
  enter them; an import says which are missing. **Clone to Project** and **Download
  Binary** do take them.

The keys are stored with the agent and in its versions, encrypted when the server has
`MATE_SECRET_KEY`. Without it, whoever can read the database can read them; a `${VAR}`
keeps them out of it.

It also works the other way round: an administrator can expose chosen agents as MCP
servers, at `/agents/<agent name>/mcp`, so that other MCP clients can call them.
This is switched on for named agents with the `MCP_EXPOSED_AGENTS` setting. A client
signs in with a [personal access token](personal-access-tokens.md).

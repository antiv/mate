---
title: Usage and audit logs
summary: See how much your agents are used and how well they answer, and the record of who changed what.
audience: user
order: 130
covers:
  - templates/dashboard/usage.html
  - templates/dashboard/index.html
  - templates/dashboard/audit_logs.html
  - shared/utils/audit_service.py
  - shared/utils/token_usage_service.py
  - shared/utils/usage_retention.py
  - shared/utils/response_metrics.py
  - shared/utils/approval_service.py
  - shared/utils/model_pricing.py
  - shared/utils/dashboard/dashboard_server.py::*usage*
  - shared/utils/dashboard/dashboard_server.py::*audit*
  - shared/utils/dashboard/dashboard_server.py::*quality*
  - shared/utils/dashboard/dashboard_server.py::*helpful*
  - shared/utils/dashboard/dashboard_server.py::*rated*
---

# Usage and audit logs

Three pages in the Control Room answer three different questions: is the
installation healthy, how are the agents being used, and who changed what.

The figures, the request list and the audit log are those of the workspace you are
working in. Usage of an agent with no configuration in the database (one defined in
code), and audit entries about the installation rather than a project, such as
sign-ins and user changes, are in the default workspace. A change made on
**Workspaces** is in the workspace it changed.

Times on these pages, and on every other page that lists them, are shown in your
browser's time zone as `YYYY-MM-DD HH:MM:SS`; the server stores them in UTC. A
missing value is shown as `—`.

**All workspaces.** A platform administrator sees an **All workspaces** box under the
page title. Ticking it shows every workspace's entries, each named with its workspace;
the choice stays in the page's address, so a reload or a shared link keeps it. Owners
and admins of a workspace don't have the box, and the API refuses them the view (403).
The audit and usage exports then have two more columns, `workspace_id` and `workspace`.

## Overview

The landing page of the Control Room. It shows the current workspace's last seven
days at a glance (requests, tokens, active users, number of agents, the busiest
agents) and whether
the agent server, the database, authentication and the rate limiter are up.

## Usage Analytics

One agent's model calls, with their tokens and cost per model, are also in the
**Usage** tab of its page.

Choose a period at the top. The **Analytics** view shows:

| Figure | Meaning |
|---|---|
| **Total Requests**, **Prompt Tokens**, **Response Tokens** | Volume. Tokens are what model providers bill for. |
| **Unique Users**, **Active Agents** | How many different MATE users and agents were involved. |
| **End Users** | How many people the runs were for, including an app's own users and widget visitors. See [End users](#end-users). |
| **Satisfaction** | The share of thumbs-up among answers that were rated. Unrated answers do not count. |
| **Response Latency** | How long answers took: p50 is the typical answer, p95 the slow ones. |
| **Tokens per Conversation** | The median size of a conversation. |

Below are what the period cost (see [Cost](#cost)), a daily trend, the split between
prompt and response tokens, the busiest agents, activity by hour, where the runs came
from (see [Where runs came from](#where-runs-came-from)), satisfaction per agent, and a
per-agent table with average response time and success rate.

The logs name the model that answered. For an agent on a
[model group](model-groups.md), the group is under it.

### Cost

Every successful model call is priced in US dollars when it is logged, at the list
price of its model (see [Model prices](settings.md#model-prices) for where prices come
from and how to set one).

| Figure | Meaning |
|---|---|
| **Cost (USD)** | What the period's calls cost. Calls without a price are not in it. |
| **Fallback Model Cost** | The part of it answered by agents' [fallback models](fallback-model.md) after their own model failed. |
| **Without a Price** | The share of tokens whose model has no known price. When it is high, the cost leaves much out; admins can follow **set prices** to fix that. |
| **Cost by Agent**, **Cost by Project** | The same cost per agent and per project, with the calls that have no price. An agent row also shows its fallback cost. |

A call counts toward the project its agent was in when the call was made, so moving,
renaming or deleting the agent later does not move its cost. Calls from before
MATE 1.6 are counted toward their agent's project at the time of the upgrade. Calls of
agents that were already deleted then, and of projects deleted since, are counted
under **No project**. Failed calls and refusals are never priced.

### Cost per helpful answer

**Satisfaction by Agent** has a column **Cost per helpful answer**: what each answer
rated helpful cost, counting the answers rated not helpful too. It is the cost of
every answer rated in the period, divided by the number rated helpful. An agent that
is cheap per call but often rated not helpful costs more per useful answer than its
call cost suggests.

- Only rated answers count, since an unrated one says nothing about success.
- An answer's cost is every call it made, including the sub-agents it handed to. The
  figure belongs to the agent the person was talking to.
- Each answer is counted on its own. When someone asks again because the first
  answer was poor, only the rated answer is counted, not the one before it.
- Calls without a price are not in the cost; their number is shown next to it.
- An agent with fewer than 10 rated answers shows the figure in grey: one rating
  more or less moves it a lot. An agent with no helpful answer shows
  **no helpful answers**.

### End users

An app that calls MATE with one token for all its users counts as one MATE user
under **Unique Users**. **End Users** counts the people behind it. **End Users by
Agent** lists them per agent, with how many were counted by IP address.

Each run is counted by the first of these that it has:

1. **The user the app names.** On the OpenAI API, in the `user` field or the
   `X-MATE-End-User` header. On `/run_sse` and the widget, in the `X-MATE-End-User`
   header. The same name from two different apps counts as two people.
2. **What MATE knows.** The person signed in to the dashboard, the Work Room or an app
   such as MATE Workroom, the desktop app. The `user_id` a server sends on `/run_sse`. A widget
   visitor's id, which the widget keeps in the visitor's browser. A person's id on
   Slack, Telegram or WhatsApp. A call to the OpenAI
   API that names no user counts as the token's owner.
3. **The visitor's IP address**, when nothing else is there. An address counts once
   a day: someone who comes back on three days counts three times over a week. Behind
   a reverse proxy, the server needs `TRUSTED_PROXY_HOSTS` set to the proxy's address.
   Without it, every visitor has the proxy's address and they all count as one.

MATE never keeps the name or the address itself. It keeps only a code made from it
with a secret key of the server, enough to tell two people apart. The day's key for
addresses is deleted the next day. The name only counts people. It doesn't sign
anyone in or give them any access.

Not counted: scheduled and webhook runs, A2A, voice, evals, usage from before 2.3, and
Slack's from before 2.5.

For example, an app that sends each of its customers' ids as `user`:

```bash
curl https://mate.example.com/v1/chat/completions \
  -H "Authorization: Bearer $MATE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"model": "support_bot", "user": "customer-1842",
       "messages": [{"role": "user", "content": "Where is my order?"}]}'
```

The counts follow the page: the period, the workspace, and for a member who isn't an
admin, their own runs only. They are also in `GET /dashboard/api/stats` as
`end_users`: `total`, `by_ip` and `per_agent`.

### Where runs came from

**By Origin** lists the period's model calls, tokens and cost by where the run came in:

| Origin | Runs |
|---|---|
| **Chat** | The dashboard and the Work Room, and scripts that call `/run_sse` |
| **App: *name*** | An app signed in as someone, such as **App: mate-desktop** for MATE Workroom, the desktop app. The name is the app's own, as **Connected apps** shows it. |
| **OpenAI API** | Calls of `/v1/chat/completions` |
| **Widget** | The chat widget on a website |
| **Triggers**, **Slack**, **Telegram**, **WhatsApp**, **Evals**, **MCP**, **A2A** | Scheduled and webhook runs, the chat platforms, test runs and the online judge, an agent's MCP server, A2A calls |
| **Not recorded** | Usage from before 2.3 |

In 2.5.0, Telegram and WhatsApp runs were recorded as **Chat**; those rows stay so.

Like the rest of the page, it follows the period and the workspace, and for a member
who isn't an admin, their own runs only. It is also in `GET /dashboard/api/stats` as
`by_origin`. In **Raw Data**, each call's origin is under its user.

### Which traffic you are looking at

Latency is only meaningful for comparable traffic, so it has its own selector:

| Selection | Covers |
|---|---|
| **Interactive** | People chatting in the dashboard, an app or the widget, and calls through the API. The default. |
| **Chat**, **API**, **Widget**, **Slack**, **Telegram**, **WhatsApp** | Each of those on its own. |
| **Apps** | Every connected app, such as MATE Workroom, the desktop app. |
| **Triggers** | Scheduled and webhook runs. |
| **Evals** | Test runs. |
| **MCP** | Calls of an agent's MCP server. |
| **A2A** | Calls from other agents over A2A. |
| **All** | Everything. |

### Individual requests

The **Raw Data** view lists every model call with its time, user and origin, agent, model, token
counts, cost and status, the newest first, for the period you choose and as many to a
page as the page-size menu says; the browser remembers both. Click a request id for the
details. This is where to look when one person
reports a problem, or when a cost spike needs explaining.

**Export CSV**, beside the page-size menu, downloads the calls of the chosen period as a
spreadsheet file, newest first, for a report or an invoice. It holds at most the newest
10,000 calls; when the period has more, a note beside the button says so. The columns are
`timestamp` (in UTC), `request_id`, `user_id`, `origin`, `agent_name`, `model_name`,
`model_group`, `prompt_tokens`, `response_tokens`, `cost_usd` and `status`. A call without a
price has an empty cost, not 0. A text that starts with `=`, `+`, `-` or `@` gets a `'` in
front, so that a spreadsheet doesn't run it as a formula.

People without the admin role see **My Usage** in the Work Room: the same figures for
their own requests only, in the workspace they are working in. Satisfaction counts the
ratings given in their own conversations, and cost covers their own calls. Their **Raw
Data** view lists their own model calls; the period, page size, paging and export there load
more of their own, and never anyone else's.

### How long usage is kept

By default, forever. Whoever runs the server can set a number of days (`USAGE_RETENTION_DAYS`), for
all workspaces; the page then says how long under its title. Every hour MATE deletes the calls and
the answer times that are older. This can't be undone, so export what you need for an invoice first.

- **31 days is the least,** since [budgets](rate-limits.md) count up to 30 days. A smaller number
  counts as 31.
- A longer period on the page shows only the days that are kept, and so do the counts and the cost on
  **Settings → Model prices**.
- **Ratings stay,** in **Rated answers** too, but the satisfaction figures cover only the days that are kept.
- Conversations have [a time of their own](conversation-retention.md), and so does the audit log.
- With `TRIGGER_RUNNER_ENABLED=false` nothing is deleted.

## Audit Logs

The audit log records who did what, and when. Entries cannot be edited, and are
removed only by the retention setting described below.

What is recorded:

- agents created, changed, cloned, deleted and rolled back to an earlier version
- an agent copied or moved to another workspace (`agent.copy_to_workspace`,
  `agent.move_to_workspace`), or a project moved (`project.move_to_workspace`), in the
  log of both workspaces
- the AI disclosure being switched off or back on
- an agent falling back to its fallback model
- users and projects created, changed and deleted
- sign-ins and sign-outs
- **every refusal of a person by an agent's role check**
- each approval given or refused for a tool that asks first, in a chat or by an
  administrator (in the inbox, or with Slack's or Telegram's buttons, the Slack or
  Telegram user beside it), and
  each one that expired or was cancelled with its agent
  (`approval.approved`, `approval.rejected`, `approval.expired`,
  `approval.cancelled`; see [Tools and MCP servers](tools-and-mcp.md))
- widget keys, [apps and their keys](app-keys.md), and rate limits created, changed and
  deleted
- templates imported, created, synced and deleted
- database migrations, and the agent server being started, stopped or restarted

The newest entries come first, 50 to a page. The search box finds entries that hold
every word you type, in the actor, the action (for example `agent.update` or
`rbac.denial`), the resource, its ID, the IP or the details. **From** and **To** keep
a date range. A click on a column's header sorts by it, and a second click reverses
it. **Export CSV** and **Export JSON** download what the search and the dates keep,
oldest first.

### How long entries are kept

By default, forever. Your administrator can set a retention period in days
(`AUDIT_RETENTION_DAYS`); the page shows the current setting, and **Run retention**
removes entries older than that now.

### The IP column

Behind a reverse proxy, the address shown is the visitor's only if the proxy is
listed as trusted on the server (`TRUSTED_PROXY_HOSTS`). Otherwise it is the proxy's
own address.

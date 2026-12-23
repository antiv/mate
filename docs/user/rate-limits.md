---
title: Rate limits and budgets
summary: Cap how many requests, tokens and dollars a user, an agent, a project, a chat integration, an app or the whole workspace may use, and choose what happens at the cap.
audience: user
order: 100
covers:
  - templates/dashboard/rate_limits.html
  - shared/utils/rate_limit_service.py
  - server/rate_limit_middleware.py
  - shared/utils/dashboard/dashboard_server.py::*rate_limit*
  - static/js/rate-limits-page.js
  - shared/utils/channels/__init__.py::over_limit
---

# Rate limits and budgets

Every message to an agent costs tokens, and on a public widget anyone can send
them. Limits put a ceiling on that. They are set in
**Control Room → Rate Limits**.

> Limits do nothing until your administrator sets `RATE_LIMIT_ENABLED=true` on the
> server. You can create configurations before that; they are simply not applied.

## What can be limited

A limit is attached to a **scope**: one user, one agent, one project, one chat
integration, one app, or the whole workspace.

| Scope | Scope ID | Limits you can set |
|---|---|---|
| **User** | the user id | Requests per minute, tokens per hour, tokens per day |
| **Agent** | the agent's name | Tokens per day, maximum tokens per request |
| **Project** | the project id | Tokens per month |
| **Whole workspace** | none: the workspace you are working in | Tokens per hour, per day and per month |
| **Channel integration** | picked from the workspace's integrations | Requests per minute, tokens per hour, per day and per month |
| **App** | picked from the workspace's apps | Requests per minute, tokens per hour, per day and per month |

Any scope but a channel integration and an app can also have a budget in **US dollars per day**
and **per month**.

Leave a field empty to set no limit of that kind.

A configuration belongs to the workspace it was made in, and the page lists only that
workspace's. An agent or project scope names one of the workspace's agents or
projects; any other is refused as not found. A user scope applies when the person
chats with the workspace's agents, and counts only what they used in this workspace,
so the same person can have a different limit in another one.

### Budgets in dollars

A dollar budget is what the scope may spend over the last 24 hours (**USD/day**) or
the last 30 days (**USD/month**). Spend is the sum of the [cost](usage-and-audit.md#cost)
of each call, at the model's list price.

- Each dollar budget is measured in its own scope: a user's budget against what that
  user spent, an agent's against the agent's calls, a project's against all its agents,
  and the workspace's against every agent of the workspace.
- **Calls whose model has no price do not count**, unless you tick **Treat calls
  without a price as over the dollar budget**. If an agent uses a model without a
  price, set one under [Model prices](settings.md#model-prices), or its spend stays
  invisible to the budget. With the box ticked, any successful call without a price
  in the period counts as reaching the budget, so **Block** refuses further requests
  until that call is more than 24 hours (or 30 days) old, or its model gets a price.
  Use it where a model can lose its price, for example `openrouter/` models on a
  server that cannot fetch OpenRouter's price list.
- A budget of 0 refuses every priced call (with **Block**).
- If the spend cannot be read from the database, a **Block** budget refuses the
  request ("Budget check failed"); **Warn** and **Throttle** let it through and log it.

### Including sub-agents

An agent's budgets count only the calls logged under that agent's name, in its
workspace: calls of an agent another workspace had under that name before don't
count. A project's budgets likewise count only its workspace's calls. A sub-agent
logs under its own name, so by default a root agent's budget leaves out what its
sub-agents use. Tick **Include sub-agents** on an agent config to count the agent and
every agent below it (following the parent agents set on each agent) in its daily
token limit and its dollar budgets. The option does nothing for user and project
configs; a project budget already counts every agent in the project.

### The whole workspace

A **Whole workspace** configuration is the ceiling over everything the workspace's
agents do, whoever calls them: its token limits and dollar budgets count every call
logged in the workspace, and nothing of another workspace. It has no scope id, since
it is always the workspace you are working in, and no requests per minute or maximum
tokens per request, which are per caller and per request. It applies on top of the
user, agent and project limits: a request is refused when any of them is reached.

### A chat integration

A **Channel integration** configuration limits one [Slack](slack.md),
[Telegram](telegram.md) or [WhatsApp](whatsapp.md) integration: everyone who writes to its bot or number counts
together. Its requests per minute are all their messages in the last minute, and its
token limits count what the agent and its sub-agents used for those people. That is
the limit for a public bot: a flood of messages stops at the integration's own limit,
before it uses up the agent's or the workspace's budget, and the agent's other
integrations, the widget and the dashboard keep working.

A message on a chat platform is checked against the integration's limit first, then
the person's, the agent's, its project's and the workspace's. A message a **Block**
limit stops never reaches the agent. The person gets "Too many messages right now.
Please try again later." at most once a minute, and never the limit's figures.
Deleting the integration deletes its limit. `/memories` and `/forget` are not
limited.

### An app

An **App** configuration limits one app of the [App keys](app-keys.md) page: everyone who
uses the app counts together, with any of its keys. Its requests per minute are all their
requests in the last minute, and its token limits count what the agent and its
sub-agents used for them. Anyone can take a key out of an app, so this is the limit that
stops a misused key before it uses up the agent's or the workspace's budget.

A request with an app key is checked against the app's limit first, then the user's, the
agent's, its project's and the workspace's. Deleting the app deletes its limit.

Limits apply to chat in the dashboard, to the website widget, to the
OpenAI-compatible API, and to Slack, Telegram and WhatsApp.

## What happens at the limit

Choose an **Action on limit** for each configuration:

| Action | Effect |
|---|---|
| **Warn** | The request goes through. The overrun is written to the server log. |
| **Throttle** | For the requests-per-minute limit, the request is delayed and then goes through. For token limits it behaves like Warn. |
| **Block** | The request is refused with a message saying which limit was reached and when to retry. |

Only **Block** actually stops spending. Start with Warn to learn what normal usage
looks like, then switch to Block with a limit comfortably above it.

## Add a limit

1. Click **Add Config**.
2. Choose the **Scope** and enter the **Scope ID** (none for **Whole workspace**; for
   **Channel integration** or **App**, pick it from the list).
3. Fill in the limits and the action, then **Save**.

Saving a configuration for a scope and id that already has one replaces it.

## See current usage

Click **Usage** on a configuration's row to see, under **Usage vs Limits**, the tokens
the scope used in the last hour, day and 30 days, whichever limits it has, its
requests in the last minute (a user's, or everyone's on an integration or in an app), and what it spent in dollars over the last
day and 30 days. For an agent config with **Include sub-agents**, the spend and the
tokens include the sub-agents. When the
scope had calls without a price, a warning under the spend gives their number and
says whether this budget ignores them or treats them as over budget. To
look up a scope that has no configuration, enter a user id, agent name or project id
and click **Load**, or click **Whole workspace** for the workspace's own figures. A
user's usage is what they used in this workspace.

## Being told before the limit

Notifications are not set here. To be told when a budget reaches, say, 80%, create
a budget rule on the **Alerts** page.

## A sensible setup for a public widget

- A **project** monthly budget with **Block**, as the overall ceiling (or a **Whole
  workspace** one, when the workspace has several projects). In dollars
  it is easier to set from what you are willing to pay; in tokens it also covers
  models without a price.
- An **agent** daily token limit with **Block**, so one bad day cannot use the month.
- On the widget's agent, a maximum tokens per request, so a single huge message
  cannot be expensive.

Requests per minute are counted per user. Widget visitors each have their own id, so
that limit protects against one visitor flooding the agent, not against many. On a
public Telegram or WhatsApp bot, set requests per minute and a daily token limit on
the **channel integration**: those count everyone who writes to it. A
request that is refused, for example because it names another user, is not counted.

If MATE runs as several server processes, request counts are kept per process unless
your administrator configures Redis.

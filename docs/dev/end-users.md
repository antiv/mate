---
title: Counting end users
summary: How a run's end user reaches the usage log as an HMAC tag, from the OpenAI API, the widget and the proxy, on both runtimes.
audience: dev
order: 53
covers:
  - shared/utils/end_users.py
  - server/end_users.py
  - shared/sql/migrations/sqlite/V065__token_usage_end_user.sql
  - shared/utils/dashboard/dashboard_server.py::_get_end_user_stats
---

# Counting end users

One token often serves a whole app, and the widget serves visitors who never sign in.
To count how many people use an agent, each row of `token_usage_logs` written for a
model call has `end_user`: a tag for the person the run was for. It is never the
value itself.

## The tag

`shared/utils/end_users.py` makes it:

| Tag | From |
|---|---|
| `id:<32 hex>` | a value: what the caller names, else what the entry point knows |
| `ip:<32 hex>` | the client's IP address, when there is no value |

The hex is an HMAC-SHA256, cut to 128 bits.

- **A named value** is keyed together with the caller that names it, so two apps
  that both call a user `42` count two people.
- **A known value**, such as a signed-in user's id, is keyed alone, so the same person
  counts once through any entry point.
- **Blank values** and the widget's `anonymous` don't count as values.

## The keys

Both keys are random, made the first time they are needed and kept in
`system_settings`. Each process reads them once.

- **`end_user_key`** keys values. It stays, so a person counts once over any period.
- **`end_user_ip_key:<UTC date>`** keys IP addresses. It is made for each UTC day, and
  making it deletes the earlier days' keys. An IP counts one visitor for one day.
  Once the day's key is gone, nobody can make that day's tags again and follow the
  address longer.

Two processes that make a key at once both end up with the one stored first: a key is
a row whose primary key is its name.

Neither the value nor the IP address is stored anywhere. The value is what the caller
says: it counts users and never authorizes anything.

## Where the tag is made

The auth server makes the tag, and the agent server gets only the tag. It travels on
the run request's `custom_metadata` under `mate_end_user`, which `server/end_users.py`
and `stamp()` always replace, so a caller can't put its own there.

| Entry point | Named | Known | IP |
|---|---|---|---|
| OpenAI API (`server/openai_routes.py`) | `user`, else `X-MATE-End-User` | the token's owner | never reached |
| OpenAI API with an app key | the same, keyed with `client_app_<app id>` | none: an app isn't a person | when the app names no user |
| Proxy `/run` and `/run_sse` (`server/proxy_routes.py`) | `X-MATE-End-User` | the run's `user_id`: the signed-in person's, or the one an admin's server runs as | when the body has no `user_id` |
| Widget `/widget/api/chat` (`server/widget_routes.py`) | `X-MATE-End-User` | the visitor id, scoped to the widget key | when the visitor has no id |
| Slack, Telegram, WhatsApp (`ChannelAdapter.person_of`) | never | the MATE user id of the platform's user | never |

The proxy and the widget take the IP address from `_client_ip` in
`shared/utils/audit_service.py`. Behind a reverse proxy, that is `X-Forwarded-For` only
when `TRUSTED_PROXY_HOSTS` names the proxy. Without it, every visitor has the proxy's
address and counts as one.

Runs that come in another way have no tag and a NULL `end_user`: triggers, A2A,
`run_live`, evals and calls to the agent server that don't go through the auth server.

## On the runtimes

- **ADK:** `log_token_usage_callback` in `shared/callbacks/token_usage_callback.py` reads
  the tag from `callback_context.run_config.custom_metadata`.
- **LangGraph:** `execute_run` in `shared/utils/langgraph/executor.py` reads it from the
  request's `custom_metadata` and passes it to `_log_token_usage`.

Both write it only when it has the tag's form (`of_metadata`), so a malformed value is
dropped. Rows for refused runs and errors have no tag.

## The column

Migration V065 adds `token_usage_logs.end_user` (`VARCHAR(40)`) on all three databases.
Rows from before it, and from runs without a tag, have NULL.

## The counts

`_get_end_user_stats` in `shared/utils/dashboard/dashboard_server.py` counts the
distinct tags of the period's successful rows, in the same scope as the rest of
`_get_usage_stats`: the workspace, and a member's own runs. It gives `end_users` in
`GET /dashboard/api/stats` and on the Usage page:

```json
{"total": 3, "by_ip": 1,
 "per_agent": [{"agent": "support", "end_users": 3, "by_ip": 1}]}
```

- **`by_ip`** counts the `ip:` tags.
- **Over several days,** an address counts once for each day it came, because each day
  has its own key.
- **`per_agent`** goes by the row's `agent_name`, the agent that answered. A person
  whose run a root agent handed to a sub-agent counts for both.

Tests: `shared/test/test_end_users.py` and `shared/test/test_end_user_stats.py`.

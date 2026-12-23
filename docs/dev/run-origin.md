---
title: Where a run came from
summary: How a run's origin (the dashboard, the widget, the OpenAI API, a connected app, a trigger) is stamped by the auth server and recorded by both runtimes on the usage log and agent responses.
audience: dev
order: 54
covers:
  - server/run_origin.py
  - shared/utils/response_metrics.py
  - shared/callbacks/metrics_plugin.py
  - shared/sql/migrations/sqlite/V067__run_origin.sql
  - shared/utils/dashboard/dashboard_server.py::_get_origin_stats
  - shared/utils/dashboard/dashboard_server.py::_origin_in
---

# Where a run came from

Each row of `agent_responses` and `token_usage_logs` has `origin`: the surface the run
came in through. The Usage page groups calls, tokens and cost by it, and its latency
selector filters responses by it.

## The values

| Origin | Run |
|---|---|
| `chat` | through the auth server's proxy (`/run`, `/run_sse`): the dashboard, the Work Room, a script with Basic auth or a token |
| `app:<client id>` | through the proxy or the OpenAI API with a connected app's access token, such as `app:mate-desktop` |
| `api` | the OpenAI-compatible API (`/v1/chat/completions`) |
| `widget` | the widget's chat |
| `a2a` | an A2A call (`run_surface`) |
| `trigger`, `eval`, `slack`, `telegram`, `whatsapp`, `mcp` | guessed from the run's ids, as before (`resolve_origin`) |

Usage rows written before 2.3 have no origin (`NULL`).

## Stamped by the auth server

The auth server knows the surface, and the agent server doesn't. Each entry point
puts it on the run request's `custom_metadata` under `mate_origin`:

- **The proxy:** `stamp_run_origin` in `server/run_origin.py`, after `stamp_run`.
- **The OpenAI API:** `_run_completion` in `server/openai_routes.py`.
- **The widget:** `server/widget_routes.py`.

Each replaces whatever the caller put there, under either spelling of
`custom_metadata`, as `stamp_metadata` does for the end-user tag.

`origin_of(request, surface)` gives `app:<client id>` for a request with a connected
app's access token, and `surface` otherwise. `server.auth.app_client` reads the
client id with the token's user (`app_tokens.access_of`), once a request.

## Recorded by the runtimes

`response_metrics.run_origin(metadata, user_id, session_id)` decides, in this order:

1. what the auth server stamped (`of_metadata`), which matches only the values above;
2. `run_surface.current()`, `a2a` while the agent server serves an A2A call;
3. `resolve_origin`: the markers of triggers, evals (`eval_runner`, and the online
   judge's `online_eval`), Slack, Telegram, WhatsApp, MCP and the OpenAI API's sessions; else `chat`.

It runs once a run, at its start:

- **ADK:** `MetricsPlugin.before_run_callback`, from the run's `RunConfig.custom_metadata`.
- **LangGraph:** `runner.run_sse_stream`.

Both pass the origin to `start_response` for the `agent_responses` row and put it in a
context variable (`set_run_origin`). `token_usage_service.insert_token_usage` takes it
from there, so every usage row the run writes carries it: model calls, errors and
access denials.

A row written outside a run, such as the online judge's calls, has no context
variable and is classified by its ids.

## On the Usage page

`_get_origin_stats` groups the period's successful calls by `origin`, scoped like the
rest of Usage, and the page shows them as **By Origin**. The latency selector's
`app` stands for every `app:%`: `_origin_in` builds the filter. **Interactive** is
`chat`, `api`, `widget` and `app`.

---
title: "Alerts: evaluation and payloads"
summary: How alert rules are evaluated, what each condition reads, and the payload a webhook receives.
audience: dev
order: 130
covers:
  - shared/utils/alert_service.py
  - shared/utils/trigger_runner.py
  - shared/utils/dashboard/dashboard_server.py
---

# Alerts

Rule-based notifications for the things that mean something is wrong: agents
failing, agents answering on their fallback model, guardrails firing repeatedly, and
token or dollar budgets running out.

## Enable

```
ALERTS_ENABLED=true
ALERTS_INTERVAL_SECONDS=60   # optional, default 60, minimum 10
```

Rules are evaluated by a job on the same APScheduler the trigger engine uses, so no extra
process is involved. Nothing is evaluated inside the request path — an alert can therefore
be up to one interval late, which is the trade for keeping model responses free of
database queries and outbound HTTP.

## Conditions

| Condition | Config | Reads |
|---|---|---|
| `agent_error_count` | `{"threshold": 5, "window_minutes": 15}` | `token_usage_logs` rows with `status='ERROR'` |
| `guardrail_count` | `{"threshold": 10, "window_minutes": 60, "guardrail_type": null, "action_taken": null}` | `guardrail_logs` |
| `budget_threshold` | `{"threshold_pct": 90, "period": "day", "token_limit": null}` | token or dollar sums vs. the budget |
| `model_fallback_count` | `{"threshold": 5, "window_minutes": 15}` | `audit_logs` rows with `action='agent.model_fallback'` |
| `online_eval_score` | `{"threshold_pct": 70, "window_minutes": 1440, "min_scored": 5}` | the average `score` of `online_eval_scores` rows with `status='scored'` and `scored_at` in the window, in percent |
| `token_expiring` | `{"threshold": 1, "days": 7}` | `personal_access_tokens` used within `TOKEN_IN_USE_DAYS` (30) that expire within `days` |
| `token_refused` | `{"threshold": 1, "window_minutes": 60}` | `personal_access_tokens` still expired whose `last_refused_at` is in the window |

For token budgets, `period` is `hour`, `day` or `month`. A null `token_limit` resolves the limit from the
matching `rate_limit_config` row for the same scope, so budgets stay configured in one place.

Dollar budgets: `budget_threshold` also accepts `{"unit": "usd", "threshold_pct": 90, "period": "day", "usd_limit": null}`.
USD budget rules measure dollar cost from `token_usage_logs` via `_measure_usd_budget`. They support only `day` or `month`
periods (not `hour`). When `usd_limit` is null, it resolves from the
matching `rate_limit_config` row (`usd_per_day` or `usd_per_month`). The spend comes from
`TokenUsageService.get_spend_since`, which also returns the number of successful calls with
no `cost_usd`; that count goes into the payload's `detail.unpriced_calls` and, when non-zero,
the message. The row's `include_sub_agents` is not applied to alerts. A database error
(`get_spend_since` returns `None`) makes the measurement `None`, so the rule does not fire.

RBAC denials are recorded as `ACCESS_DENIED`, not `ERROR`, so they never trip an error rule.

`online_eval_score` fires on a drop. Its measurement carries `below: true`, so `_crossed()`
fires it when the value is under the threshold. Every other condition fires at or
above. With fewer than `min_scored` scored conversations in the window, the
measurement is `None` and the rule doesn't fire. Agent and project scopes filter on
`agent_name`, user scope on the session's `user_id`. The route refuses a
`threshold_pct` that isn't a number above 0 and at most 100. The event is
`online_eval_alert`.

`agent_error_count` cannot separate failures the fallback model covered: on ADK the
primary's failure is an `ERROR` row before the fallback runs, and on LangGraph the
fallback swallows it and leaves none. `model_fallback_count` reads the audit log
instead, which both runtimes write: one `agent.model_fallback` entry per fallback, with
the agent in `resource_id` and the chatting user as `actor`. Agent and project scopes
filter on `resource_id`, user scope on `actor`.

The token conditions read `personal_access_tokens` of the rule's workspace, and only the
`global` and `user` scopes (`TOKEN_SCOPES`); the route refuses an agent or project scope,
and a measurement of one is `None`. `server/pat_auth.py` records a refusal of an expired
token in `last_refused_at` and `refused_count`, with a conditional `UPDATE` that counts at
most one refusal per `REFUSAL_RECORD_SECONDS` (60). `token_expiring` counts a token only
while its expiry isn't in the rule's `last_state.notified` (`{token id: expires_at}`),
which `_fire` fills after a delivery and prunes of past expiries: a token is reported
once per expiry, and extending it makes the new one count. The payload carries the
tokens (`id`, `name`, `prefix`, `user_id`, `expires_at`, `last_used_at`,
`last_refused_at`, `refused_count`), never the token itself.

## Scope

`agent`, `project`, `user`, or `global`, with `scope_id` naming the target (agent name,
project id, user id). Neither `token_usage_logs` nor `guardrail_logs` carries a project id,
so a project-scoped rule is expanded into that project's agent names at evaluation time.

`global` is the rule's whole workspace; the Alerts page calls it "Whole workspace". A
`global` budget rule measures the workspace's tokens (`get_workspace_tokens_since`) or
spend (`get_spend_since("workspace", ...)`), and a null limit resolves from the
`rate_limit_config` row of scope `workspace` and `scope_id` the workspace's id
(`_budget_scope`). The stored value stays `global`, which the API and existing rules
have used since 1.x.

Every rule has a `workspace_id`, set from the request on create, and the CRUD methods
take a `workspace_id` that keeps them to that workspace's rules (`_rule`): another
workspace's id answers as missing, and `evaluate_rule` returns `status: not_found`. The
dashboard routes check that an agent or project `scope_id` is the workspace's
(`_require_scope_in_workspace`). Every measurement reads only the rule's workspace:
the log rows through `workspaces.rows_of` (on `token_usage_logs`, `guardrail_logs` and
`audit_logs`, a row with no workspace counts as the default workspace's), the
`rate_limit_config` limit by the rule's `workspace_id`, and a user's tokens and spend
in that workspace only. An agent's or project's tokens and spend are those logged in
its own workspace, which is the rule's (`token_usage_service._spent_in`). So `global`
means every agent of the workspace. `update_rule`
sets only the fields in `_RULE_FIELDS`, never the workspace.

`guardrail_count` cannot be scoped to a user — guardrail hits are recorded per agent.

## Destinations

`to_dict()` masks a destination's address after its host and its headers' values
(`config_secrets.mask`). An update puts back what it hides (`require_config` in
`AlertService.update_rule`), and is refused with 400 when the address changed and a hidden
header came with it. `last_error` holds a failed delivery's status, never the address.

- `http` — `{"url": "...", "headers": {...}, "timeout": 30}`, POSTs the alert payload as JSON.
- `email` — `{"to": "ops@example.com", "subject": "..."}`, requires `SMTP_HOST` and friends.
  A rule of a workspace other than the default one is not sent (`refused: ...`): the
  SMTP account is the installation's.
- `slack` — `{"url": "https://hooks.slack.com/services/..."}`, a Slack incoming webhook.
  POSTs `{"text": "[MATE alert] <rule name>: <message>"}`, with `&`, `<` and `>` escaped
  so a name cannot carry a `<!channel>` mention or a link.
- `discord` — `{"url": "https://discord.com/api/webhooks/..."}`. POSTs the same text as
  `content`, with `allowed_mentions` empty so it cannot ping `@everyone`.

Chat webhooks take a fixed body, so they get the message line, not the payload below; a
test notification starts with `[MATE alert test]`. They do not go through the Slack
integration (`channel_integrations`), which is a bot keyed by workspace.

Payload:

```json
{
  "event": "agent_error_alert",
  "rule_id": 3,
  "rule_name": "Support bot failing",
  "condition_type": "agent_error_count",
  "scope": "agent",
  "scope_id": "support_root",
  "value": 7,
  "threshold": 5,
  "window_minutes": 15,
  "message": "agent support_root recorded 7 errors in the last 15 minutes",
  "fired_at": "2026-08-16T12:00:00+00:00"
}
```

`event` is `agent_error_alert`, `guardrail_alert`, `model_fallback_alert` or, for budgets,
`rate_limit_alert`. Budget alerts keep that historical name so webhooks written
against the old rate-limit alert keep working.

`message` names the scope as `<scope> <scope_id>` (`agent support_root`, `project 5`),
or `the whole workspace` for a global rule, which has no `scope_id`.

## Cooldown

`cooldown_seconds` (default 3600) is enforced from `alert_rules.last_fired_at` through a
conditional UPDATE. That means it survives a restart and two processes evaluating the same
rule cannot both deliver — only one can move the timestamp out of the window.

Budget rules additionally track which thresholds already fired in the current period, so
crossing 90% today alerts once today and again tomorrow rather than every cooldown until
the period rolls over.

A failed delivery still consumes the cooldown and is recorded in `last_error`, so a dead
endpoint is not retried in a tight loop.

## Dashboard

**Alerts** in the Control Room sidebar, under Workspace. Each rule shows its last fired time,
fire count and last delivery error. The test button measures the rule now and sends a
clearly-marked test notification without touching the cooldown or the fire count.

## API

- `GET /dashboard/api/alert-rules?scope=&condition_type=`
- `POST /dashboard/api/alert-rules`
- `PUT /dashboard/api/alert-rules/{id}`
- `DELETE /dashboard/api/alert-rules/{id}`
- `POST /dashboard/api/alert-rules/{id}/test`

All of them are admin-only (`server/dashboard_authz.py`).

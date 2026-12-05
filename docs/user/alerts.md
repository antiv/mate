---
title: Alerts
summary: Be told by webhook, Slack, Discord or email when an agent starts failing, keeps falling back to its fallback model, guardrails fire repeatedly, or a token or dollar budget is nearly used up.
audience: user
order: 140
covers:
  - templates/dashboard/alerts.html
  - static/js/alerts-page.js
  - shared/utils/alert_service.py
  - shared/utils/notify.py
  - shared/utils/dashboard/dashboard_server.py::*alert*
---

# Alerts

An alert rule watches one number and notifies you when it crosses a line. Rules are
in **Control Room → Alerts**.

> Rules are evaluated only when your administrator has set `ALERTS_ENABLED=true` on
> the server. They are checked once a minute, so a notification can arrive up to a
> minute after the event.

## What a rule can watch

| Condition | Fires when | You set |
|---|---|---|
| **Agent errors** | Failed requests reach a count within a time window. | **Threshold (count)** and **Window (minutes)** |
| **Guardrail hits** | Guardrail hits reach a count within a time window. | the same |
| **Fallback model used** | Requests answered by an agent's [fallback model](fallback-model.md) reach a count within a time window. | the same |
| **Online eval score drops** | The average [online eval](evals.md#score-real-conversations) score of the conversations scored in a time window is below a percentage, over at least 5 of them. | **Average score below (%)** and **Window (minutes)** |
| **Personal access token expiring** | Tokens used in the last 30 days expire within the days you set. Each token is reported once for its expiry; [extending](personal-access-tokens.md#extend-a-token) it makes the new expiry count again. | **Threshold (tokens)** and **Expiring within (days)** |
| **Expired personal access token used** | Tokens that have expired were still sent within the time window: a client is failing with 401. | **Threshold (tokens)** and **Window (minutes)** |
| **Budget threshold** | Token use or spend in dollars reaches a percentage of a budget. | **Budget in** tokens or US dollars, **Threshold (% of budget)**, the **Period** (hour, day or month; day or month for dollars) and optionally a limit |

A dollar budget counts the [cost](usage-and-audit.md#cost) of priced calls only; calls
whose model has no price add nothing. Its message reads, for example, "agent support
has used 90% of its day budget ($9.00 of $10.00)". When the period has calls without
a price, the message says so: "...; 3 calls without a price are not counted". A
dollar budget alert counts the scope's own calls, not its sub-agents', even when the
Rate Limits budget it takes its limit from includes them. If the spend cannot be read,
the rule does not fire that round.

For a budget rule, leave the limit empty to use the budget already configured
for the same scope on the [Rate Limits](rate-limits.md) page, so the number lives in
one place. A **Whole workspace** budget rule measures what every agent of the
workspace used or spent, against the workspace budget there.

A person being refused by an agent's role check is not counted as an agent error.

*Agent errors* cannot tell you whether the [fallback model](fallback-model.md)
covered a failure. On the ADK runtime the primary model's failure counts as an error
even when the fallback then answered; on the LangGraph runtime it does not count at
all. A *Fallback model used* rule counts only the requests the fallback answered, on
both runtimes, so you learn that a provider is down while people are still getting
answers.

## Create a rule

1. Click **New Rule** and give it a name that will make sense in a notification,
   such as "Support bot failing".
2. Choose the **Condition**.
3. Choose the **Scope** and enter its **Scope ID**:

   | Scope | Scope ID | Watches |
   |---|---|---|
   | **Agent** | the agent's name | that agent |
   | **Project** | the project id | every agent in the project |
   | **User** | the user id | that person's requests |
   | **Whole workspace** | none | every agent of the workspace |

   A rule belongs to the workspace it was made in and watches only what happens
   there: an agent or project of another workspace is refused as not found, and a
   user rule counts only the person's requests to this workspace's agents.

   Guardrail hits are recorded per agent, so a *Guardrail hits* rule cannot be scoped
   to a user.
4. Choose the **Destination**:
   - **HTTP POST** sends a JSON message to a **Webhook URL**.
   - **Email** sends to a **Recipient**. This needs outgoing mail configured on the
     server. It works in the Default workspace, and in another one only if a
     platform administrator has enabled email for it: otherwise the delivery reports
     `refused`, as the mail goes out from the server's own account.
   - **Slack (incoming webhook)** posts the alert as a message to a channel. In Slack,
     create an [incoming webhook](https://api.slack.com/messaging/webhooks) for the
     channel and paste its URL into **Webhook URL**.
   - **Discord (webhook)** does the same for a Discord channel: in the channel's
     settings, **Integrations → Webhooks → New Webhook**, then **Copy Webhook URL**.

   A Slack or Discord webhook URL lets anyone who has it post in the channel, so the
   rule list shows "Slack webhook" or "Discord webhook" instead of the URL. Once saved,
   any URL is shown only as far as its host, as in `https://hooks.slack.com/__stored__`.
   Leave it so to keep the stored one, or paste a new one over it.
   Outside the Default workspace, a URL on the server's own network (such as
   `localhost` or `192.168.x.x`) is not sent to: the delivery reports `refused`.
5. Set the **Cooldown**, then **Save**.

The two token conditions cover the workspace's [personal access
tokens](personal-access-tokens.md), with the scope **Whole workspace** or **User** (the
token's owner); agents and projects have no tokens. Their message names each token by
name, the start of the token, its owner and its expiry, for example "client
(mate_pat_5YcI…, admin, expired 2026-11-28)". An expired token's refusals are counted
at most once a minute, so a client retrying in a loop doesn't flood anything.

## How often you are notified

After a rule fires it stays quiet for its **Cooldown**, one hour unless you change
it, even if the condition is still true. A budget rule fires once when the threshold
is crossed in a period, and again in the next period.

If a notification cannot be delivered, the rule's row shows the error, and the
cooldown still applies. A broken webhook is therefore retried at most once per
cooldown.

The list shows when each rule last fired. Search it, keep one condition or one
scope with the two menus, or sort it by a click on a column's header. A rule's row
has four icons, each named on hover: **Test** sends a test notification to check the
destination, **Disable** (or **Enable**) pauses the rule without deleting it, then
**Edit** and **Delete**.

## Rules worth having

- **Agent errors**, scope Whole workspace, 5 in 15 minutes: something is broken, often a
  provider key or an outage.
- **Budget threshold**, 80% of the monthly project budget: time to look before the
  limit blocks people. Scope Whole workspace does the same for the workspace budget.
- **Guardrail hits**, on the agent behind a public widget: someone may be probing it.
- **Fallback model used**, scope Whole workspace, 10 in 15 minutes: a provider is failing and
  the fallback is carrying the load.
- **Online eval score drops**, on an agent with online evals, below 70% over 1440 minutes:
  its answers got worse, often after a change to its instruction or model.
- **Personal access token expiring**, scope Whole workspace, 1 token within 7 days: a client's
  token is about to stop working; extend it in time.
- **Expired personal access token used**, scope Whole workspace, 1 token in 60 minutes: a
  client is already failing.

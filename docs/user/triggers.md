---
title: Triggers
summary: Run an agent on a schedule or from a webhook and send the result somewhere.
audience: user
order: 60
covers:
  - templates/dashboard/triggers.html
  - templates/dashboard/modals/trigger_modal.html
  - static/js/triggers-page.js
  - shared/utils/trigger_runner.py
  - shared/utils/dashboard/dashboard_server.py::*trigger*
  - shared/utils/dashboard/dashboard_server.py::*system_job*
---

# Triggers

A trigger runs an agent without anyone opening a chat. It sends the agent a prompt
you wrote in advance, then delivers the answer to a memory block, a URL or an email
address.

Use one when the work should happen on its own: a report every weekday morning, a
summary each time your issue tracker reports a change, a nightly check that writes
its findings where another agent will read them.

Triggers are on the **Triggers** page in the sidebar. The page is for admins only.

## Create a trigger

Click **New Trigger** and fill in:

| Field | What to enter |
|---|---|
| **Name** | A label for the list. |
| **Type** | **Cron (schedule)** or **Webhook (HTTP POST)**. File Watch and Event Bus are listed but not implemented and cannot be selected. |
| **Project**, **Agent** | The agent to run. Choose the project first; the agent list follows it. Both must be of the workspace you are working in, which is also the only one whose triggers the page lists. |
| **Prompt** | The message the agent receives each time the trigger fires. |
| **Output Destination** | Where the answer goes. See [Where the answer goes](#where-the-answer-goes). |

Nobody is signed in when a trigger runs. When the agent has a server that works in people's
[connected accounts](connected-accounts.md), the form says that it won't have its tools.

Every run starts a new conversation. The agent does not remember earlier runs, so
the prompt has to carry everything it needs, or the agent has to read it from a
memory block or a tool.

## Run on a schedule

Choose **Cron (schedule)** and enter a five-field cron expression. All times are
**UTC**, not your local time.

```
minute  hour  day  month  weekday

0 9 * * 1-5      weekdays at 09:00 UTC
*/15 * * * *     every 15 minutes
0 0 1 * *        the first of each month at midnight UTC
```

Things to know:

- If the server is down at the scheduled time, that run is skipped. It is not made
  up when the server comes back.
- If the previous run of the same trigger is still going when the next one is due,
  the next one is skipped.
- An expression that is empty, does not have exactly five fields or has a field
  out of range (minute `61`, an unknown weekday) is refused when you save, with the
  reason shown.

## Run from a webhook

Choose **Webhook (HTTP POST)**. After you save, a banner shows two secrets:

- the **fire key**, which the caller sends to prove it may fire the trigger
- the **signing secret**, used only if you turn on signed requests

**Copy both immediately.** They are shown once, and the banner disappears after a
minute. If you lose one, open the trigger and use **Regenerate Key** or
**Regenerate Signing Secret**. The old value stops working at once.

The caller then sends a POST to the trigger's URL with the key in a header:

```bash
curl -X POST https://your-mate.example.com/triggers/7/fire \
  -H "X-MATE-Trigger-Key: <fire key>"
```

The request waits until the agent has finished and returns the agent's answer, so
the caller should allow for a long response time.

### Use the request body in the prompt

If the caller sends JSON, the prompt can use it through `{{ payload }}` placeholders:

| In the prompt | Becomes |
|---|---|
| `{{ payload }}` | the whole body |
| `{{ payload.key }}` | one field |
| `{{ payload.issue.fields.summary }}` | a nested field |
| `{{ payload.commits.0.id }}` | an item in a list, counted from 0 |

With the prompt `Issue {{ payload.key }} was {{ payload.action }}. Summarise it.` and
the body `{"key": "MT-32", "action": "updated"}`, the agent receives
`Issue MT-32 was updated. Summarise it.`

A field that is missing becomes empty text rather than an error. Each value is cut
off at 4,000 characters.

Whoever holds the fire key decides what text reaches your agent. Turn on the
prompt-injection guardrail for an agent whose trigger uses the payload, and choose a
narrow output destination.

### Require signed requests

A fire key shows that the caller is allowed to fire the trigger. It does not show
that the body is the one the sender wrote. Tick **Require signed requests** to make
MATE reject any request whose body was not signed with the signing secret.

For GitHub and GitLab, paste the signing secret into the webhook's **Secret** field
and they sign each request themselves. For your own callers, see the
[trigger engine guide](../dev/trigger-engine.md#signature-verification).

## Where the answer goes

| Destination | What happens | You provide |
|---|---|---|
| **Memory Block** | The answer replaces the contents of a memory block in the same project. The block is created if it does not exist. A read-only block, or an answer longer than the block's character limit, fails the run. | A label. Left empty, the block is named `trigger_<id>_output`. |
| **HTTP Callback** | The answer is sent as JSON to a URL; outside the Default workspace, not to one on the server's own network. | The URL, and optional headers as JSON. |
| **Email** | The answer is emailed as plain text. In the Default workspace, and in another one only if a platform administrator has enabled email for it: otherwise the run fails, as the mail goes out from the server's own account. | The recipient and an optional subject. Your administrator must have configured outgoing mail on the server. |

Once saved, a callback's URL is shown only as far as its host, and its headers' values as
`__stored__`. Leave them so to keep the stored ones; with another URL, enter the headers'
values again. An export has them hidden too, and importing it lists the triggers whose
values to enter.

A destination that is missing what it needs, such as an HTTP callback without a URL
or an email on a server without outgoing mail, is refused when you save. If a
delivery fails anyway, **Last Run** shows the run as failed with the reason.

**An agent that must ask before a tool.** Some agents ask for approval before they
run a tool (`require_confirmation`, see [Tools and MCP servers](tools-and-mcp.md)).
The run then waits for an administrator to decide on the [Approvals](approvals.md) page:
- **Last Run** shows an hourglass, and **Test fire** says the run is waiting;
- nothing is sent until the request is decided or expires;
- then the answer the agent gives goes to the destination, and **Last Run** shows how
  that went.

A memory block destination is how one agent hands work to another: a trigger writes
the block overnight, and an agent with memory blocks enabled reads it the next day.

## Find a trigger

Above the list:

- **All Projects** shows the triggers of one project.
- **All Types** shows only cron or only webhook triggers.
- **Search triggers** finds triggers by name, description, agent, type, schedule or
  output. Each word you type must match. Press Escape to clear the search.

Click a column's header to sort by it, and again to reverse the order. The list
shows 25 triggers at a time; the arrows under it move between pages.

## Test, pause, change, delete

Each row in the list has:

- **Test fire** (▶) runs the trigger now and shows the result. It works whether the
  trigger is enabled or not.
- The **Enabled** switch pauses and resumes a trigger immediately. A webhook trigger
  that is switched off refuses calls to its URL with `409 Trigger is disabled`.
- The pencil opens the trigger for editing; the bin deletes it.

**Last Run** shows when the trigger last fired and whether it succeeded. Token usage
from triggers appears on **Usage Analytics** under the user `trigger_runner`; pick
**Triggers** in its **Response Latency** list for their response times.

## System background tasks

Below your triggers, the page lists maintenance jobs that MATE runs itself, such as
removing expired trial agents and inactive temporary users. You can pause one or
change its schedule, but the change lasts only until the server restarts.

## Moving triggers between installations

Triggers are included when you export agents. After an import they are switched off
and webhook triggers have no key: enable each one, and regenerate the key for
webhook triggers, before relying on them.

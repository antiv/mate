---
title: Approvals
summary: Approve or reject the tool calls agents paused on when nobody was chatting, and look up every decision.
audience: user
order: 37
covers:
  - templates/dashboard/approvals.html
  - static/js/approvals-page.js
  - shared/utils/dashboard/dashboard_server.py::*approval*
---

# Approvals

An agent can be set to ask before it uses a tool: see
[Ask before a tool runs](tools-and-mcp.md#ask-before-a-tool-runs). A tool that may change
something in an account a person connected asks without being set to
([Connected accounts](connected-accounts.md#before-the-agent-changes-something)). In a chat, the
person chatting answers. Requests wait on the **Approvals** page instead when:

- nobody can click a card in the chat: a trigger, a call through the API, A2A or MCP,
  Slack, Telegram, WhatsApp, an eval;
- the agent's `approver` is `inbox`: an administrator decides, not the person
  chatting, whose card says it is waiting;
- the agent's `approver` is `either`: an administrator or the person chatting,
  whoever answers first.

A tool the person's app runs on their computer, such as MATE Workroom's, is always
answered in the chat: see [Tools an app runs on your computer](tools-and-mcp.md#tools-an-app-runs-on-your-computer).

In the Work Room and the widget, the card shows the decision when it is made here, with
**Approved**, **Rejected** or **Expired**, and the agent's reply follows below it, as if
the person chatting had answered. That takes a few seconds: the chat asks every 3 seconds
for two minutes, then every 15, while the page is open and in view. After a reload the
card isn't shown again, and the reply is in the conversation once the run has gone on.

An agent called over A2A answers its caller with the task in `input-required` while
the request waits. After the decision the task finishes with the agent's reply, which
the caller reads with `tasks/get`.

The agent's `notify` setting, or your administrator's default, sends a message when
a request starts waiting. The message has a link that opens the request on this page.

**Approvals** is in the Control Room, under **Workspace**. It is for admins
of the workspace, and for members an agent role of theirs lets decide (below). The
number beside it counts the requests waiting.

## Members who decide

An agent's requests can be decided by members who are no admins, such as a finance
team for an agent that issues refunds. In the agent's approval settings, enter an agent
role under **Members with this agent role decide too** (`"approver_role": "finance"` in
the tool config), and give that role to those members on **Members**.

- They see **Approvals** in their sidebar, beside the Work Room, and on it only the
  requests of agents that name their role, among those the inbox answers: not one the
  chat it came from answers. They see the tool and its arguments, not the run's
  session or what the tool returned. They see no other admin page.
- They decide them as an admin would, there or with [Slack's](#deciding-in-slack) or
  [Telegram's](#deciding-in-telegram) buttons.
- **Never a request of their own run**, such as one from their own conversation with
  the agent: someone else decides it.
- **A Slack or Telegram conversation's request** is decided with that platform's buttons,
  where MATE knows who clicked, and not by the person whose conversation it is. On the
  Approvals page only an owner or admin decides it, and a WhatsApp conversation's too:
  MATE can't tell which member a person there is.
- **A widget visitor** is anonymous: MATE can't tell when a member is the visitor, so
  a member holding the role could decide a request they made through the widget.
- Owners and admins still decide every request of the workspace.
- **Only while the agent's settings name the role:** a request recorded with it is the
  role's only while the setting still names it. Changing or clearing the setting takes
  the waiting requests from the role's members; owners and admins decide them.

## Waiting

The **Waiting** tab lists the requests that wait for you, the longest-waiting first:

| Column | Shows |
|---|---|
| **Waiting** | How long the run has been stopped |
| **Agent**, **Tool** | The agent and the tool it wants to run |
| **Source** | Where the run came from: `chat`, `trigger`, `api`, `a2a`, `mcp`, `slack`, `telegram`, `whatsapp` or `eval` |
| **Started by** | The user the run belongs to, such as `trigger_runner` for a trigger |
| **Expires** | When the request is rejected if nobody decides |

The list refreshes every 30 seconds. **Search requests** narrows it by any of the
columns.

Click the tool's name, or **Review**, to open the request. It shows:

- the arguments the agent wants to call the tool with;
- **Asked by rule**: the condition of the rule that asked, when one of the agent's
  [rules on arguments](tools-and-mcp.md#rules-on-arguments) did;
- the tool's own explanation, if it has one;
- **Open the session**, which opens the conversation the run belongs to on
  **Session Tracking**.

Then:

- **Approve** runs the tool, and the agent carries on.
- **Reject** tells the agent it may not use the tool, and the agent carries on
  without it.
- **Note** is optional. It is kept with the request and in the audit log, so say why
  when it isn't obvious.

The run continues in the background, so the dialog closes at once. A trigger sends
its answer to its destination once every request of its run is decided (see
[Triggers](triggers.md)). On Slack, Telegram and WhatsApp the agent's answer is posted to
the conversation the request came from ([The answer in a channel](#the-answer-in-a-channel)).

If someone else decided the request first, you are told so, and the lists show what
they chose.

## Deciding in Slack

A workspace with a [Slack integration](slack.md) can get the request in a Slack
channel with **Approve** and **Reject** buttons. In the agent's approval settings,
choose **Slack channel, with Approve and Reject** under **Tell someone a request
waits**, and enter the channel: its ID, or `#name`. It is the same as
`"notify": {"type": "slack", "channel": "#approvals"}` in the tool config.

- **The Slack app posts it:** the integration of the agent, or else the workspace's
  oldest active one. Invite the app to the channel (`/invite @your-app`), and give it the
  `users:read` and `users:read.email` scopes besides `chat:write`, then reinstall it.
  Interactivity has to be on, as for [buttons in answers](slack.md#buttons-in-answers).
- **Who may click:** an owner or admin of the request's workspace, or a member holding
  the role that decides it ([Members who decide](#members-who-decide)), not for their
  own run, whose MATE account has the email their Slack account has. For the Default
  workspace's Slack app, a platform administrator too. Anyone else is told so, in a message only they see, and nothing is
  decided.
- **After a click** the buttons give way to the outcome, such as "Approved in Slack by
  @ana", the Slack user who clicked; never their MATE account, which everyone in the
  channel would see. The decision is made as in the inbox: once, in the audit log with
  the MATE user and the Slack user beside it, and the run continues the same way. If it
  was decided already, the message says so ("Approved in MATE", "Rejected in Slack").
- **Two MATE accounts with the same email** decide nothing from Slack: whose click it
  is would be a guess.
- **Open in MATE** links to the request when `MATE_PUBLIC_URL` is set.

A Slack webhook URL still works, as a message without buttons. Without settings of its
own, an agent of the Default workspace uses `APPROVALS_NOTIFY_CHANNEL` when your
administrator sets `APPROVALS_NOTIFY_TYPE=slack` without a URL.

## Deciding in Telegram

A workspace with a [Telegram integration](telegram.md) can get the request in a
Telegram chat with **Approve** and **Reject** buttons. In the agent's approval settings,
choose **Telegram chat, with Approve and Reject** and enter the chat's id (a group's id
starts with `-`). It is the same as `"notify": {"type": "telegram", "channel": "-100123"}`
in the tool config.

- **The bot posts it:** the integration of the agent, or else the workspace's oldest
  active one. Add the bot to the group.
- **Link your account first.** Telegram doesn't tell MATE who you are, so open the
  account menu, **Linked chat accounts**, click **Get a code**, and send `/link` and the
  code to the bot in a private chat within 10 minutes. The bot answers which MATE user
  the account is now linked to. The link holds in that bot's workspace: link once
  through a bot of each workspace whose requests you decide. `/unlink` in the private chat, or **Unlink** in the
  account menu, removes the link.
- **Who may click:** as in Slack, an owner or admin of the request's workspace, or a
  member holding the role that decides it, not for their own run; for the Default
  workspace, a platform administrator too. Anyone else, or an account that isn't
  linked, is told so in an alert only they see, and nothing is decided.
- **After a click** the buttons give way to "Approved in Telegram" or "Rejected in
  Telegram". The decision is in the audit log with the MATE user and the Telegram user
  id beside it.

## The answer in a channel

When a person on Slack, Telegram or WhatsApp asked for something that needed approval,
the agent's answer is posted to the same conversation once the request is decided or
expires: in the Slack thread, the Telegram chat or topic, or the WhatsApp chat. Where a
conversation had several requests, the answer after each is posted.

If the platform doesn't take it, **History** shows **not delivered** under **Run**, and
**View** says why, such as a bot that was removed from the channel. The answer is kept in
the conversation. If the run itself could not continue, nothing is posted.

**On WhatsApp, decide within a day of the person's last message.** After 24 hours WhatsApp
refuses the answer. A request expires after a day by default, so the answer to an expired
one usually comes too late: give an agent on WhatsApp a shorter `expires_after_minutes`,
such as 1200 (20 hours).

## History

The **History** tab lists every request of the workspace, newest first, including
those a person answered in a chat:

| Column | Shows |
|---|---|
| **Decision** | `waiting`, `waiting in the chat`, `approved`, `rejected`, `expired` (nobody decided in time) or `cancelled` (the agent or the conversation was deleted) |
| **Decided by** | Who decided, and where: `inbox`, `slack`, `telegram`, `chat`, or `system` for an expiry |
| **Run** | After a decision in the inbox or an expiry: `resuming`, `continued`, `not delivered` if the person's channel didn't take the answer, or `failed` if the run could not be continued |

Filter it by decision and by source, or search by agent, tool or user. It shows 25
requests at a time.

**View** opens a request with:

- its arguments;
- the note;
- what the agent answered once the run continued, or why it could not continue.

A request **waiting in the chat** is answered by the person chatting, not here.

A decision reaches the agent once. If the person chatting clicks the card after you
decided, or clicks it twice, the agent gets only the first answer.

## When nobody decides

A request expires after a day, and the run continues as if it had been rejected.
The agent's `expires_after_minutes` sets its own wait. Your administrator can change
the default with `APPROVALS_EXPIRE_MINUTES`, in minutes.

Deleting an agent cancels its waiting requests. Deleting a conversation cancels its own,
and clears the arguments and notes of all its requests; the audit log keeps a digest of
the arguments.

## The record

Each decision, expiry and cancellation is also in the audit log, as
`approval.approved`, `approval.rejected`, `approval.expired` or
`approval.cancelled` (see [Usage and audit logs](usage-and-audit.md)). A call a rule
refused never waits here: it is in the audit log as `approval.refused_by_rule`.

---
title: Handing a conversation to a person
summary: Let an agent pass a conversation to a person of your team, by its own choice or when the person asks for one, and what happens until someone answers.
audience: user
order: 38
covers:
  - shared/utils/tools/handoff_tools.py
  - shared/utils/handoff.py
  - server/handoff_routes.py
  - templates/dashboard/handoffs.html
  - static/js/handoffs-page.js
  - shared/utils/handoff_prepare.py
  - static/js/widget/chat.js
  - shared/utils/handoff_slack.py
---

# Handing a conversation to a person

An agent can pass the conversation it is in to a person of your team, an operator.
From then on the agent doesn't answer in that conversation.

Operators answer on the **Handed over** page. The person gets their answers where they
wrote: in the widget, Slack, Telegram or WhatsApp.

## In the widget

When a reply says the conversation was passed on, the widget asks every few seconds
(every 15 after five minutes) for the team's answers, and keeps asking after a reload
until the conversation is back with the agent. An operator's answer has a green edge,
the team's name (or the operator's) and "a person from the team", so the visitor can
tell a person's answer from the AI's. The notices that the assistant is back, or that
no one came, are in the widget's language (every language the widget supports; other
languages get English).

## Turn it on

On the agent's page, under **Tools**, tick **Hand over to a person**. This sets
`"handoff": true` in the agent's tool JSON. Tick it on the root agent: a conversation
belongs to its root agent, and the settings are read from it.

To change the defaults, write an object instead:

```json
"handoff": {
  "wait_minutes": 15,
  "team_name": "Support team",
  "words": ["human", "operator", "čovek"]
}
```

| Setting | What it does | Default |
|---|---|---|
| `wait_minutes` | How long a handed-over conversation waits for an operator before it goes back to the agent (1 minute to 7 days) | 15 |
| `team_name` | The name the person is told, as in "passed on to Support team" | Support team |
| `words` | Words that hand the conversation over when the person writes one of them, whole words, upper or lower case | none |
| `guardrails` | Input guardrails whose block hands the conversation over instead of the block's message: a list of types, such as `["pii_detection", "content_policy"]`, or `true` for any | none |
| `operators` | Agent roles whose members may answer this agent's conversations, besides the workspace's owners and admins | none |
| `show_operator_name` | Show the operator's display name on their answers instead of `team_name` | false |
| `notify` | Where the team is told of a new hand-over: `{"type": "slack", "url": ...}` or `"channel": "#support"`, `http`, `email` or `discord`, as approvals take it | the agent's approvals' `notify`, else the default workspace's `APPROVALS_NOTIFY_*` |
| `summary` | Write a summary of the conversation for the operator | true |
| `summary_model` | The model that writes it | the agent's own model |

`"handoff": {"enabled": false}` turns it off and keeps the settings.

## How a conversation is handed over

- **The agent decides.** The agent has the tool `handoff_to_human`. It calls it when
  the person asks for a human, or when it can't help them and someone of the team
  could, with a short reason for the team. It then tells the person that someone from
  the team will answer.
- **The person asks.** When a message has one of the agent's `words`, the agent isn't
  called: the conversation is handed over and the person is told
  "Your message was passed on to Support team. A person will answer here."
- **A guardrail blocks the message.** When one of the agent's input guardrails named in
  `guardrails` blocks the person's message, the person gets the same notice instead of
  "I cannot process this request", and the conversation waits for the team. The block
  is still on the guardrail log, and the agent never sees the message.

Only a conversation with a known person can be handed over: a widget visitor, a Slack,
Telegram or WhatsApp user, a signed-in user or a person an app names. In other conversations the tool
answers that no one would see the team's answer, and the words do nothing.

## While it waits

Every message the person sends gets the same notice instead of the agent's answer.
The messages stay in the conversation, so the operator will see them.

When no one takes the conversation within `wait_minutes`, it goes back to the agent,
and the person is told: "No one from the team is available now. The assistant will go
on helping you." When an operator hands it back, the person is told "The assistant is
back and answers here again."

Back with the agent, the agent knows what happened meanwhile: the person's messages
and the operator's answers are part of its history, the operator's marked as theirs.
Long-term memory and the profile tools don't take what the operator wrote as facts
about the person.

## In Slack

In a Slack conversation, an operator's answer is posted to the conversation's thread
(or the direct message) as soon as they send it, by your workspace's Slack app:
"*Support team* (a person from the team): ...". So are the notices that the assistant
is back or that no one came. The integration must be your workspace's, for the same
Slack team as the conversation.

## In Telegram and WhatsApp

An operator's answer, and the notices, are sent to the person's chat the same way, by
the workspace's integration of that bot or number. WhatsApp takes an answer only
within 24 hours of the person's last message: a later one stays in the conversation,
and the **Handed over** page shows **Not delivered** under it, with why. The list marks
such a conversation **not delivered**. See
[Telegram](telegram.md) and [WhatsApp](whatsapp.md#the-24-hour-window).

## The team is told

Within about 20 seconds of a hand-over, MATE tells the team at the `notify`
destination: which agent, why, and a link to the conversation on **Handed over**. The
message never holds what the person wrote.

At the same time a model writes a short summary of the conversation: what the person
wants, what the agent did and what is open. The operator sees it when they open the
conversation. It is written on your workspace's key for the model, and its tokens show
under the agent in **Usage**, as user `handoff`. An agent whose model has its own
endpoint or key needs `summary_model`. A conversation of an agent on a model group kept
to your own servers is not sent to another model. `"summary": false` turns it off,
and a conversation an app sends with `"store": false` gets none.

## Answer as an operator

Owners and admins of the workspace are operators of every agent. A member is an
operator of an agent whose `operators` name one of their agent roles; they see its
conversations, but never one of their own. A member who is an operator gets
**Handed over** in the sidebar.

1. Open **Handed over**. **With the team** lists the conversations waiting and the ones
   an operator took, oldest first, with how many messages the person sent since.
2. Click one to read the conversation and the agent's note.
3. **Take** it. The first operator to take it gets it; it no longer goes back to the
   agent by itself.
4. Write in **Your answer** and **Send**. The answer is added to the conversation under
   the team's name (or yours, with `show_operator_name`). The agent's output
   guardrails check it first, as they check the agent's answers: one that blocks keeps
   it from the person and tells you why, so you can rewrite it; one that redacts sends
   it redacted. A hallucination check is not run on a person's answer.
5. **Hand back to the agent** when you are done. The agent answers the next message
   again. A member hands back a conversation they took, or one that waits; an admin
   any.

**History** lists every hand-over and how it ended.

## Take over a conversation yourself

An owner or admin of the workspace can take any conversation from its agent, also one
the agent never handed over and one of an agent without these settings. Open
**Session Tracking**, **Inspect** the session and click **Take over**. The agent stops
answering at once: the person's next messages get the notice that a person will
answer. The **Handed over** page opens on the conversation, taken by you, and you
answer and hand it back as above. The team isn't notified and no summary is written.
A conversation already handed over is taken as **Take** takes it; one another operator
took can't be taken over.

An app that signs in to MATE, such as MATE Workroom, can do the same with the routes of
[A client's contract](../dev/client-contract.md#handed-over-conversations), and hear of a
new hand-over within seconds from its notifications.

Each hand-over, each one taken, answered (without the text), held back by a guardrail,
handed back or that ran out is in the audit log (**Usage and audit**), as
`handoff.start`, `handoff.take`, `handoff.answer`, `handoff.answer_blocked`,
`handoff.close` and `handoff.expire`. What an operator did is under their name; a
start by the agent and an expiry are by `system`. See also [EU AI
Act](eu-ai-act.md#when-a-person-answers-instead-of-the-agent).

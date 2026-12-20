---
title: Handing a conversation to a person
summary: Let an agent pass a conversation to a person of your team, by its own choice or when the person asks for one, and what happens until someone answers.
audience: user
order: 38
covers:
  - shared/utils/tools/handoff_tools.py
  - shared/utils/handoff.py
---

# Handing a conversation to a person

An agent can pass the conversation it is in to a person of your team, an operator.
From then on the agent doesn't answer in that conversation.

This is the first part of the feature (MATE 2.5). The operator inbox, where operators
see the handed-over conversations, take them and answer, comes next. Until then a
handed-over conversation waits and goes back to the agent when no one takes it.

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

`"handoff": {"enabled": false}` turns it off and keeps the settings.

## How a conversation is handed over

- **The agent decides.** The agent has the tool `handoff_to_human`. It calls it when
  the person asks for a human, or when it can't help them and someone of the team
  could, with a short reason for the team. It then tells the person that someone from
  the team will answer.
- **The person asks.** When a message has one of the agent's `words`, the agent isn't
  called: the conversation is handed over and the person is told
  "Your message was passed on to Support team. A person will answer here."

Only a conversation with a known person can be handed over: a widget visitor, a Slack
user, a signed-in user or a person an app names. In other conversations the tool
answers that no one would see the team's answer, and the words do nothing.

## While it waits

Every message the person sends gets the same notice instead of the agent's answer.
The messages stay in the conversation, so the operator will see them.

When no one takes the conversation within `wait_minutes`, it goes back to the agent,
which answers the next message as before.

Each hand-over and each that ran out are in the audit log (**Usage and audit**), as
`handoff.start` and `handoff.expire`.

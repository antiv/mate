---
title: Integrations
summary: The Integrations page connects a root agent to Slack, Telegram or WhatsApp; what happens to an integration when its agent is copied, moved, exported or made from a template.
audience: user
order: 94
covers:
  - shared/utils/integration_carry.py
  - shared/utils/agent_move.py::_move_agents
---

# Integrations

**Integrations** in the sidebar lists the workspace's chat integrations: each one
connects a root agent to a [Slack](slack.md) workspace, a [Telegram](telegram.md) bot
or a [WhatsApp](whatsapp.md) number. **New Integration** adds one; the guide of each
platform says what to enter. The **Active** column says whether it answers:

- **Yes**: messages on the platform reach the agent.
- **No**: switched off. Edit it and tick **Active** to switch it on.
- **Needs its token**: it came here without its token, and stays off until you enter
  one (below).

## Carried without their tokens

An agent's integrations go where the agent goes, as the agent does: without their
keys. That is the case for:

- **Export** and **Import** of agents, and **Save as Template** and a project made from
  the template;
- **Copy to workspace**, **Move to workspace** and moving a whole project.

What goes is the platform, the agent, the label and, for WhatsApp, the number's id.
The bot or access token, the signing or app secret, WhatsApp's verify token and the
bot or team the token named stay behind. The integration arrives switched off, shown
as **Needs its token**, and the result of the copy, move or import lists it among what
to enter.

To switch it on, edit it, enter the token (and for Slack and WhatsApp the secret),
tick **Active** and save. The token is checked with the platform as for a new
integration: a bot or number another integration has already is refused. Switching
it on without a token is refused.

A bot, Slack team or WhatsApp number belongs to one integration. After a move, the
integration in the old workspace stays there switched off and still holds it: delete
it there first, then enter the same token in the new one. After a copy, the original
keeps answering, so the copy needs a bot or number of its own.
An import over agents that have an integration of the same platform and label makes
no second one.

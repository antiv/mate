---
title: Slack
summary: Let people talk to an agent by mentioning it in a Slack channel or messaging it directly.
audience: user
order: 95
covers:
  - server/slack_routes.py
  - templates/dashboard/integrations.html
---

# Slack

Connect an agent to a Slack workspace and people can ask it questions by mentioning
it in a channel or by sending it a direct message. Integrations are in
**Studio → Integrations**. Slack, [Telegram](telegram.md) and [WhatsApp](whatsapp.md) are the platforms available today; the others in the
list are marked as coming soon.

You need a MATE address that Slack can reach from the internet, and two values from
Slack: a **Bot User OAuth Token** and the **Signing Secret**. MATE reads the team id
from the token, so MATE must also be able to reach `slack.com`.

## 1. Create the Slack app

1. At <https://api.slack.com/apps>, choose **Create New App → From scratch** and
   pick your workspace.
2. On **Basic Information**, copy the **Signing Secret**.
3. On **OAuth & Permissions**, under **Bot Token Scopes**, add `app_mentions:read`
   and `chat:write`.
4. Click **Install to Workspace**, then copy the **Bot User OAuth Token**. It starts
   with `xoxb-`.

## 2. Create the integration in MATE

1. Check the agent's **Allowed Roles** first. Slack users are given the `user` role,
   so the list must include `user`.
2. On the Integrations page, copy the **Slack Event Request URL** shown at the top.
   Once the integration exists, **Setup** (the plug icon) in its row lists all three
   addresses your Slack app needs: events, interactivity and slash commands.
3. Click **New Integration**, choose **Slack**, the project and the root agent, and
   enter the bot token and the signing secret.
4. Leave **Active** ticked and click **Create**. MATE asks Slack which team the token
   is of; the list then shows the team's name and id.

If Slack refuses the token, nothing is saved and the message names Slack's reason, such
as `invalid_auth` or `token_revoked`. If Slack cannot be reached, nothing is saved
either; try again later.

A Slack team connects to one integration on the whole installation, because Slack
names only the team when it delivers a message. A team that is already connected,
in any workspace, is refused with "This Slack team is already connected", which doesn't
say where. To move the team to another agent, edit the existing integration. The first
workspace to connect a team keeps it; if another workspace connected yours, a platform
administrator can switch to that workspace and delete its integration. The project and agent must be
of the workspace you are working in, and the list shows only that workspace's
integrations.

When you edit the integration later, leave the two secret fields empty to keep the
stored values. The team id is shown but cannot be changed by hand: a new bot token is
checked with Slack as above, and the integration takes that token's team.

In MATE 2.0 and earlier the team id was typed in. Such an integration works as before until
you edit it. Saving it as active then checks the stored token and takes the token's
team; saving it as inactive skips the check.

## 3. Point Slack at MATE

1. In the Slack app, open **Event Subscriptions** and switch **Enable Events** on.
2. Paste the Request URL. Slack checks it immediately and shows **Verified**; MATE
   has to be running and reachable for this.
3. Under **Subscribe to bot events**, add `app_mention`.
4. Save, and reinstall the app if Slack asks.

## 4. Try it

Invite the bot to a channel with `/invite @YourBot`, then write
`@YourBot hello`. The agent answers in a thread under your message.

## How conversations work

- In a channel, the agent answers only when it is mentioned. Each Slack thread is one
  conversation: mention the bot again in the same thread and it remembers what was
  said there.
- Each Slack user is a separate MATE user in each Slack workspace, so usage and
  roles are tracked per person. They appear on the **Users** page as
  `slack_<team id>_<user id>`. The same Slack user id in two workspaces is two MATE
  users, with their own roles, profile, connected accounts and memory.
- An agent with [long-term memory](long-term-memory.md) or the **User Profile** tool
  remembers each Slack user by that id, as it does a signed-in user.
- For an agent outside MATE's Default workspace the id names that workspace too,
  `slack_w<workspace id>_<team id>_<user id>`. Whatever team its integration names, a
  Slack user there is never one of the Default workspace's users, with their roles.

### Upgrading from 1.5 or earlier

Before 1.6 the id was `slack_<user id>`, without the workspace. After the upgrade:

- A Slack user's first message creates the new id with the roles you gave the old
  one (its platform roles, and its agent roles in the Default workspace), so nobody
  loses access to a restricted agent. This holds for an agent of the
  Default workspace, where the old id was used; an agent of another workspace starts
  each Slack user with the default role. The **Audit Log** records it as
  a user created by `system`, naming the old id. Change the new id's agent roles on
  the **Members** page from then on; the old id is no longer used.
- The bot starts every existing thread and direct-message conversation afresh: it
  does not see what was said before the upgrade.
- The old id keeps its conversations, usage and audit entries, so they are still
  on the **Users** page, in **Session Tracking** and on the **Usage** page. Its profile, memory and
  connected accounts (Google Drive, Calendar) are not carried over; each person
  connects them again.
- There is no option to answer every message in a channel; the agent always waits
  to be mentioned there.

## Direct messages

To let people message the bot privately, change three things in the Slack app:

1. **App Home → Show Tabs**: enable the **Messages Tab** and allow users to send
   messages from it.
2. **OAuth & Permissions**: add the `im:history` scope.
3. **Event Subscriptions**: add the `message.im` bot event.

Reinstall the app when Slack asks. A direct message needs no mention, and the whole
direct-message channel is one continuous conversation.

## Buttons in answers

Some agents answer with cards that have buttons. MATE turns these into Slack
messages with real buttons. For the buttons to do anything, switch on interactivity
in the Slack app:

1. Open **Interactivity & Shortcuts** and turn **Interactivity** on.
2. As **Request URL**, enter the same address as the events URL but ending in
   `/integrations/slack/interactions`.
3. Save.

Clicking a button then sends its value to the agent as if the person had typed it,
and the reply appears in the same thread. No extra scopes are needed. Buttons that
open a link work without this step.

The same setting carries **Approve** and **Reject** on a request waiting for approval,
when an agent sends its requests to a Slack channel. That needs the `users:read` and
`users:read.email` scopes too: see [Deciding in Slack](approvals.md#deciding-in-slack).

When a request made in a Slack conversation is decided or expires, the agent's answer is
posted to that thread or direct message: see
[The answer in a channel](approvals.md#the-answer-in-a-channel).

## What the agent keeps about you

A person can see and delete what the agent keeps about them with `/memories` and
`/forget` ([Long-term memory](long-term-memory.md)). Slack takes a message that starts
with `/` as one of its own commands, so add them to the Slack app:

1. Open **Slash Commands** and choose **Create New Command**.
2. Command `/memories`, **Request URL** the events URL ending in
   `/integrations/slack/commands`, a short description such as "What the bot keeps
   about you". Save.
3. Do the same for `/forget`, with the usage hint `[number | all]`.

Reinstall the app when Slack asks. The answer is shown only to the person who sent the
command. Typed in a direct message to the bot, without the slash command set up, the
bot answers too; mentioned in a channel, it asks for a direct message instead.

## Trying it on your own machine

Slack can only call an address on the public internet over HTTPS. To test against a
MATE running locally, open a tunnel to port 8000 with a tool such as `ngrok` or
`cloudflared`, and use the tunnel's HTTPS address in the Request URL.

## If nothing happens

- **Slack does not verify the URL.** MATE is not reachable from the internet at that
  address, or the signing secret is wrong.
- **The bot does not answer.** The integration is not **Active**, its team id is not
  the one Slack sends (the server log names the team id it received; edit and save an
  integration from MATE 2.0 or earlier, or enter the bot token of the right workspace),
  or the agent's Allowed Roles does not include `user`. An integration whose agent was
  moved to another workspace stays behind disabled, names the agent followed by `~`
  and a number, and answers nothing, even when made **Active** again: create one in
  the agent's new workspace.

When the agent can [hand a conversation to a person](handoff.md#in-slack), the team's
answers are posted to the conversation's thread, marked as a person's.

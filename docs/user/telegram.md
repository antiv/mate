---
title: Telegram
summary: Let people talk to an agent through a Telegram bot, in a private chat or by naming the bot in a group.
audience: user
order: 96
covers:
  - server/telegram_routes.py
  - shared/utils/channels/telegram.py
  - static/js/integrations-page.js
  - templates/dashboard/integrations.html
---

# Telegram

Connect an agent to a Telegram bot and people can talk to it in a private chat with the
bot, or in a group by naming the bot or replying to it. Integrations are in
**Studio → Integrations**.

You need a bot token from Telegram, and MATE's public address in `MATE_PUBLIC_URL`: an
`https://` address Telegram can reach. MATE uses it to tell Telegram where to send the
bot's messages. MATE must also be able to reach `api.telegram.org`.

## 1. Create the bot

1. In Telegram, open a chat with **@BotFather** and send `/newbot`.
2. Give the bot a name and a username. BotFather answers with the bot's token, which
   looks like `123456789:AAF...`.
3. For a group, add the bot to it. By default a bot sees only the group's messages
   that name it or reply to it, which are the ones MATE answers.

## 2. Create the integration in MATE

1. Check the agent's **Allowed Roles** first. Telegram users get the `user` role, so
   the list must include `user`.
2. On the Integrations page, click **New Integration** and choose **Telegram**, the
   project and the root agent.
3. Paste the bot token. Leave the signing secret empty: MATE makes a secret token
   itself.
4. Click **Create**. MATE asks Telegram which bot the token is of, and tells Telegram
   to send the bot's messages to MATE with that secret token. The list shows the bot's
   username and id.

If Telegram refuses the token, nothing is saved, and the message says why. If
`MATE_PUBLIC_URL` is not set, or is not an `https://` address, the integration is
saved, but you get the message "Telegram webhook not set": set the address, then click
**Setup** (the plug icon) in the integration's row and **Point the bot at MATE again**.

**Setup** also shows where MATE expects Telegram to send the bot's messages, where
Telegram sends them now, how many wait, and Telegram's last error, such as when MATE
couldn't be reached.

A bot connects to one integration on the whole installation. A bot that is already
connected, in any workspace, is refused with "This Telegram bot is already connected".

When you edit the integration later, leave the token empty to keep it. A new token or a
new secret tells Telegram again where to send messages. Deleting the integration tells
Telegram to stop sending them.

## What people see

- **Private chat:** every message goes to the agent, and the whole chat is one
  conversation.
- **Group:** only a message that names the bot (`@yourbot`) or replies to one of its
  messages goes to the agent. The group is one conversation; a forum topic is a
  conversation of its own.
- **Cards** the agent shows come as text with buttons under the message. A button that
  sends a message to the agent works as if the person typed its text. A link button
  opens the link. After a MATE restart, a button whose text is long answers "This
  button has expired".
- **Long answers** are split into several messages.
- `/memories` and `/forget` work as in Slack: in a private chat only, since the list is
  the person's own.
- **Hand-over:** when the agent hands a Telegram conversation to the team, an
  operator's answer is posted to the chat as "Support team (a person from the team):
  ..." at once. A notice that the assistant is back comes the same way.

- **Approval:** when a request the agent made here is decided or expires, its answer is
  posted to the chat ([The answer in a channel](approvals.md#the-answer-in-a-channel)).

Each Telegram user is a person of their own for the agent's memory and rate limits.

## Approvals and linking your account

The bot can post an approval request with **Approve** and **Reject** buttons (see
[Deciding in Telegram](approvals.md#deciding-in-telegram)). To decide with them, link
your Telegram account to your MATE user: in the account menu, **Linked chat accounts**
→ **Get a code**, then send `/link` and the code to the bot in a private chat. `/unlink`
removes the link. After five wrong codes the bot stops taking `/link` from you for a
few minutes.

A link holds in the workspace of the bot you sent the code to. To decide requests of
another workspace too, get a new code and send it to that workspace's bot; **Linked
chat accounts** lists each link with its workspace. A workspace's admins hold its bot's
secret, so they could send their own bot a message in your name: keeping your link to
that workspace means nothing sent through it changes your links elsewhere.

## What MATE checks

Every message from Telegram must carry the integration's secret token, otherwise it is
refused. A message Telegram delivers twice is answered once. An integration whose
workspace is closed or suspended, or whose agent moved to another workspace, gets no
messages.

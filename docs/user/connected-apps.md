---
title: Connected apps
summary: Sign an app such as MATE Workroom, the desktop app, in as yourself through the browser, see which apps are signed in, and sign one out.
audience: user
order: 116
covers:
  - server/app_auth_routes.py
  - server/client_context.py
  - templates/app_authorize.html
  - templates/base.html
---

# Connected apps

An app such as [MATE Workroom](https://github.com/antiv/mate_workroom), the desktop
app, signs in as you through your browser. You don't type
your password into the app, and you don't create a token for it.

## Signing an app in

1. In the app, choose to sign in to your MATE server. The app opens your browser.
2. If you are not signed in to the dashboard, the login page opens. Sign in as you
   always do, with your username and password or with Google or GitHub.
3. A page asks **Allow an app?** It names the device, the app and your account.
   - **Allow** sends the browser back to the app, which is then signed in. You can
     close the tab.
   - **Deny** tells the app you refused, and nothing is signed in.

An account that is still waiting to be let in can't sign an app in.

On a phone, the app opens a sign-in sheet instead of the browser, and **Allow** returns
to the app. This works only for the phone apps your server's admin allowed in
`APP_REDIRECT_SCHEMES` or `APP_REDIRECT_URLS`; MATE Workroom's need
`APP_REDIRECT_SCHEMES=rs.antonijevic.mate.desktop`
([App sign-in](../dev/app-sign-in.md#phone-apps)).

## What a signed-in app can do

The app acts as you:

- **Access.** It can do what you can on the dashboard and with your agents, with your
  roles as they are at that moment. If an administrator removes a role, the app loses
  it as well.
- **Workspaces.** It works in all of your workspaces. The app picks the workspace for
  each request, as the workspace switcher does.
- **OpenAI-compatible API.** It can call the API only if your role allows it there, as
  with a [personal access token](personal-access-tokens.md).

The app stays signed in as long as it is used at least once every 30 days. When your
account is set back to waiting, or deleted, the app can no longer sign in.

An app can also offer an agent the tools it runs on your computer, such as reading a
file you allowed, when the agent has **Client Tools** ticked. See
[Tools an app runs on your computer](tools-and-mcp.md#tools-an-app-runs-on-your-computer).

## An agent's context in the app

An app can show how full an agent's context is: how much of the model's window the
conversation takes, and when the server will next shorten it. MATE Workroom shows this
in its context view. The server tells the app, for an agent you may chat with:

- **The model and its window**: the model the next message would go to (for an agent on
  a [model group](model-groups.md), the group's first usable model), and how many
  tokens it takes in. The window is left empty when MATE doesn't know the model.
- **Compaction**: whether long conversations are summarized, and after how many
  messages. An administrator turns it on with `CONTEXT_COMPACTION_ENABLED` and sets it
  with `CONTEXT_COMPACTION_INTERVAL`, `CONTEXT_COMPACTION_OVERLAP_SIZE` and
  `CONTEXT_COMPACTION_SUMMARIZER_MODEL`.
- **Context caching**: whether the unchanged start of each request is cached, and for
  how long (`CONTEXT_CACHE_MIN_TOKENS`, `CONTEXT_CACHE_TTL_SECONDS`,
  `CONTEXT_CACHE_INTERVALS`).
- **What every message carries before the conversation**, in estimated tokens: the
  agent's instruction, its tools, its MCP servers' tools, its [skills](skills.md), and
  what it [remembers about you](long-term-memory.md).

The tool figures are left empty when the agent server can't list them, such as when an
MCP server doesn't answer. On the LangGraph runtime compaction and caching show as off,
since it does neither. The conversation itself the app counts from the session.

## Seeing and signing out apps

Open the user menu (your initials, top right) and choose **Connected apps**. The list
shows each signed-in app:

| Column | Shows |
|---|---|
| **Device** | the name the app gave, such as the computer's name |
| **App** | the app's name for itself, such as `mate-desktop` |
| **Signed in** | when you allowed it |
| **Last used** | when it last reached the server, to the minute |

**Sign out** on a row, then **Sign out** in the confirmation, ends that app's access
straight away. To use it again, sign it in again from the app. Sign out an app you
don't recognise, or one on a device you no longer have.

Signing out from within the app ends its access the same way.

## On the Usage page

The runs of a signed-in app are on the [Usage](usage-and-audit.md#where-runs-came-from)
page under **By Origin** as **App: *name***, such as **App: mate-desktop**, and the
latency selector's **Apps** shows how long its answers took. They count as the
person's own usage.

## In the audit log

Each sign-in is recorded in the audit log as `app.sign_in`, and each sign-out as
`app.revoke`, with the device and app names. See [Usage and audit](usage-and-audit.md).

An app is signed out on its own when one of its earlier sign-in tokens is used again,
which happens when a copy of it is used somewhere else. The audit log then records
`app.revoke` with the reason, and the app has to be signed in again.

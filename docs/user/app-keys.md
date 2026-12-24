---
title: App keys
summary: Let a mobile, desktop or web app call chosen agents with a key that is no person's, limit it, and replace the key while older versions keep working.
audience: user
order: 117
covers:
  - server/client_app_routes.py
  - shared/utils/client_apps.py
  - templates/dashboard/app_keys.html
  - static/js/app-keys-page.js
  - shared/sql/migrations/*/V080__client_apps.sql
---

# App keys

An app key lets an app you ship, on a phone, a desktop or the web, use your agents
through the OpenAI-compatible API at `https://<your MATE>/v1`. Unlike a
[personal access token](personal-access-tokens.md), it isn't a person: it opens only
the agents you chose for the app, and nothing else in MATE.

**Anyone can take a key out of an app.** Whoever has it can talk to the app's agents
until you revoke it, and spend tokens doing so. So give the app only the agents it
needs, give those agents only the tools the app needs, and [set a limit](#limit-the-app).

## Give an app its agents and a key

Admins of the workspace do this on **Studio → App keys**.

1. On each agent's page, turn on **Expose as model** and add the role `client_app` to
   **Allowed roles**. Add the role to its sub-agents too: one without it refuses the
   part of the work it is handed.
2. On **App keys**, click **New app**, enter a name and tick the agents the app may
   call. Only root agents exposed as a model are listed, each with what is still
   missing.
3. In the dialog that opens, name the key after the version that will carry it, for
   example `Version 1.4`, and click **Create key**.
4. **Copy** the key. It starts with `mate_app_` and is **shown only once**: MATE keeps
   only a hash of it.

An agent that runs code, itself or in a sub-agent, can't be given to an app. If the
[code executor](../dev/code-executor.md) is turned on for one later, the agent doesn't
get it while the app can call it, and the page says so.

## Use it in the app

| Setting | Value |
|---|---|
| Base URL | `https://<your MATE>/v1` |
| API key | the app key, sent as `Authorization: Bearer mate_app_...` |
| Model | the agent's name |

`GET /v1/models` lists the app's agents. Every other agent answers 404, and every other
address of MATE treats the key as an unknown one.

### Name the user

Send an id of the user with each request, in OpenAI's `user` field or in the
`X-MATE-End-User` header. Each user then has their own conversations, and their own
memories when the agent has [Long-term memory](long-term-memory.md).

- **Make the id random**, for example a UUID the app makes when it is installed, and
  keep it on the device. MATE can't check who sends an id: someone with the key who
  knows or guesses another user's id gets that user's conversation. An email address or
  a running number is easy to guess.
- MATE stores a digest of the id, not the id.
- A user with several conversations at once needs a random id for each, in
  `X-MATE-Conversation-Id`. Without it, two conversations of one user with one agent
  that open with the same words are one.

A request that names no user is answered too. It gets a conversation of its own, and
the messages the app sends with it are its whole history. Memory is not kept. An agent
that hands conversations to a person, asks for approvals or uses the app's own tools
needs the user named, so that the next request finds the same conversation.

### Get data back, and send files

- **JSON.** Send OpenAI's `response_format` with a JSON schema, and the answer is JSON that
  fits it. If the agent's answer doesn't fit, the app gets an error with the code
  `response_format_mismatch`, never a wrong answer.
- **PDFs.** Send up to 5 PDF files of 10 MB each with a message, as `file` parts.
- **Length.** `max_tokens` can shorten answers, but not go over the agent's own limit.

Your developer finds the details in
[OpenAI compatibility](../dev/openai-compatibility.md#json-answers-response_format).

### Don't keep the conversation

Send `"store": false` and MATE deletes the conversation once it has answered. The app
sends the whole history with each message, as OpenAI's libraries do. Usage and cost are
still counted. See
[Conversations that are not kept](../dev/openai-compatibility.md#conversations-that-are-not-kept-store-false).

## Limit the app

On **Control Room → Rate Limits**, add a configuration with the scope **App** and
pick the app. Its requests per minute and its tokens per hour, day and month count
everyone who uses the app together, with any of its keys. Choose **Block** to stop at
the limit. The app then gets `429` with a `Retry-After` header. See
[Rate limits and budgets](rate-limits.md#an-app).

Limits work only when your administrator has set `RATE_LIMIT_ENABLED=true`.

## Replace a key

An app can have up to 50 keys that work at the same time, so a new key doesn't break
the versions people have installed:

1. Open the app's **Keys** and create a key for the next version.
2. Ship the version with it.
3. Watch **Last used** of the old key. It is recorded at most once a minute.
4. When no version you support uses the old key, click **Revoke**. Versions that
   still send it stop working at once, with `401`.

If someone misuses a key, revoke it the same way, right away.

**Delete** on the app's row revokes all its keys and deletes its limit and what the
agents remember of its users. The conversations stay on **Sessions**.

## Move an app from a personal access token

In the app, only the token changes: the address, the agent names and the requests stay
as they are.

1. Create the app and its key as above, with the agents the app calls now.
2. Put the key in place of the token in the next version of the app.
3. When **Personal Tokens** and your users show that the old version is gone, revoke
   the token. Everyone who has it can use every agent its owner can, so don't wait
   longer than you must.

The conversations people had through the token stay with the token's owner. With the
key they start new ones.

## Where the app shows up

- Its runs belong to users whose ids start with `client_app_<number>_`, shown in the
  **User ids start with** column. Look for them on **Usage** and **Sessions**.
- Creating, changing and deleting an app, and creating and revoking a key, are in the
  audit log as `client_app.create`, `client_app.update`, `client_app.delete`,
  `client_app_key.create` and `client_app_key.revoke`.
- When an agent is renamed, the app follows it, and the app must then send the new name.
  When it is deleted or moved to another workspace, the app loses it.
- The keys of a suspended or closed workspace don't work.

## When a call is refused

| Answer | Why |
|---|---|
| `400` | The request asks for something the agent can't do, or carries a file that can't be used. The answer says what. |
| `401` | The key is wrong or revoked, or the workspace is closed or suspended. |
| `403` | The agent doesn't have the role `client_app` in **Allowed roles**. |
| `404` | The app wasn't given the agent, or the agent is disabled or no longer exposed as a model. |
| `429` | A limit was reached: the app's, or the agent's, the project's or the workspace's. |
| `502` | The agent failed, or with the code `response_format_mismatch`, its answer isn't the JSON the app asked for. |

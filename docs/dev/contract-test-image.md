---
title: Testing a client against a real server
summary: Run the published image with a seeded agent on a scripted model, so a client's CI can test its side of the contract end to end, with no model key.
audience: dev
order: 44
covers:
  - shared/contract_test/**
  - .github/workflows/docker.yml
---

# Testing a client against a real server

`shared/test/test_client_contract.py` checks the server's side of
[A client's contract](client-contract.md). A client such as MATE Workroom checks its
own side against a real server: the image `ghcr.io/antiv/mate`, with a seed and a
scripted model (#587, 3.4). It needs no model key and no network.

## What runs

- **The scripted model** (`shared/contract_test/fake_model.py`) is an OpenAI-compatible
  server, `contract-fake`, on port 9000. It serves `POST /v1/chat/completions`, streamed
  or not, and answers the same way every time:
  - after a tool's result, it says `Tool result: <the result>`;
  - for a message `call <tool> <JSON arguments>` that names a tool the request offers,
    it calls that tool with those arguments;
  - for anything else, it says `You said: <the message>`.
- **The seed** (`shared/contract_test/seed.py`) migrates the database and makes the
  root agent `contract_bot` in the default project. It runs again without harm.
  - The agent's model is the scripted one, at `--model-url`.
  - The agent takes client tools.
  - A call of the client tool `write_file` with `path` `secret.txt` asks first, on an
    approval card answered in the chat.
  - One with `path` `/etc/passwd` is refused with the reason "Not that file".
- **The person** is the server's administrator, `AUTH_USERNAME` and `AUTH_PASSWORD`. A
  client signs in the way every app does ([App sign-in](app-sign-in.md)): the login
  form, then **Allow** on `/auth/app/authorize`.

Run the seed before the server starts, since the server builds its agents when it
starts. Never seed a server people use: its agent answers from a script.

## In a client's CI

```bash
docker run -d --name mate -p 8000:8000 -e AUTH_PASSWORD=contract-test \
  ghcr.io/antiv/mate:latest sh -c \
  "python -m shared.contract_test.fake_model & \
   python -m shared.contract_test.seed --model-url http://127.0.0.1:9000/v1 && \
   exec python auth_server.py"
until curl -fsS http://127.0.0.1:8000/health; do sleep 3; done
```

`/health` is the auth server's. The agent server comes up a little later, and until then
step 2 below answers 503: try it again until it doesn't (`curl --retry 20 --retry-delay 3`).

Then, for example:

1. `GET /api/client/info` and the PKCE sign-in, then a refresh.
2. `POST /apps/contract_bot/users/<user_id>/sessions/s1`, where `user_id` comes from
   `GET /api/client/me`.
3. `/run_sse` with `client_tools` `[write_file]` and the message
   `call write_file {"path": "notes.md"}`. The run pauses on a `functionCall` whose
   `id` is in `longRunningToolIds`. Send its `function_response`, and the agent answers
   `Tool result: ...`.
4. The same with `secret.txt`, which pauses on `adk_request_confirmation`, and with
   `/etc/passwd`, which the agent gets as a refused call.
5. `GET /api/client/notifications` while the card waits.

A test can pin a version tag (`ghcr.io/antiv/mate:2.5`), and check `features` in
`GET /api/client/info` before it uses a feature.

## On a release

`docker.yml` runs the image built for the smoke test this way before it pushes
anything. Besides `/health`, it checks that `contract_bot` answers a message through
`/run_sse`. A release whose seed or scripted model is broken is never published.

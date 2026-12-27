---
title: Deployment
summary: Run MATE locally, in Docker and in production, and package one agent as a standalone application.
audience: dev
order: 70
covers:
  - Dockerfile
  - docker-compose.yml
  - docker-compose.local.yml
  - .dockerignore
  - .github/workflows/docker.yml
  - build_standalone_agent.py
  - standalone_server.py
  - server/csp.py
  - server/widget_routes.py::*origin*
  - server/widget_routes.py::widget_chat
  - shared/migrate.py
  - shared/utils/secret_box.py
  - server/loop_monitor.py
---

# Deployment

Upgrading a 1.x installation to 2.0: read [Upgrading from 1.x to 2.0](upgrading-to-2.0.md)
first.

## Local

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock
cp .env.example .env        # set at least one model provider key
python auth_server.py
```

The dashboard is at `http://localhost:8000`. The database is created and migrated on
first start.

The auth server starts the agent server with the interpreter it is running under, so
calling the virtual environment's interpreter by path (`.venv/bin/python auth_server.py`)
works without activating it.

## Docker

### Published image

Every release tag publishes `ghcr.io/antiv/mate` for `linux/amd64` and `linux/arm64`,
tagged with the version (`1.5.0`), the minor version (`1.5`) and, for the newest
release only, `latest` (`.github/workflows/docker.yml`; see [Releases](releases.md)). The workflow first builds the image for the runner and
starts it, and pushes nothing unless it answers `/health` within three minutes and the
[contract test's seeded agent](contract-test-image.md) answers through `/run_sse`.

```bash
export AUTH_PASSWORD=$(openssl rand -hex 16); echo "MATE password: $AUTH_PASSWORD"
docker run -d --name mate -p 127.0.0.1:8000:8000 \
  -e AUTH_PASSWORD -e GOOGLE_API_KEY=your-key \
  -e DB_PATH=data/my_agent_data.db -v mate-data:/app/data \
  ghcr.io/antiv/mate:latest
```

- Settings are environment variables: pass them with `-e`, or keep them in a file and
  use `--env-file .env`. `-e AUTH_PASSWORD` with no value passes the shell's variable.
- `127.0.0.1:8000:8000` publishes the port on this machine only. Plain `-p 8000:8000`
  publishes it on every interface; use that only behind a reverse proxy with TLS.
- `DB_PATH=data/my_agent_data.db` puts the SQLite database in `/app/data`, so it
  survives on the `mate-data` volume. Without it the database is in `/app` and is lost
  with the container. Mount `/app/artifacts` too if agents keep files there
  (`ARTIFACT_SERVICE=local_folder`).
- The image contains no hardcoded agents (`agents/` holds none in the repository);
  agents come from the database, including the built-in `mate_help`.
- To use the agents from an MCP client, add `-e MCP_EXPOSED_AGENTS=mate_help` (or your
  agents), sign in, create a personal access token from the account menu, and connect to
  `http://localhost:8000/agents/<agent>/mcp` with `Authorization: Bearer mate_pat_...`.
  See [Exposed MCP servers](mcp-servers.md).

### Docker Compose

```bash
docker compose up --build
```

What the image and the compose file set up:

- Python 3.11, with Chromium installed for the browser tool.
- The process runs as a non-root user and exposes port 8000 only. The agent server's
  port stays inside the container.
- A health check on the auth server.
- `./data` and `./artifacts` mounted as volumes, for the SQLite database and for
  files agents produce.
- A second service, `sandbox`, for the code agents run: four containers without a network
  that together take about 35 MB while idle. See [The sandbox](sandbox.md), also
  for a MATE that isn't started by Compose, such as an application in Dokploy. If no agent
  runs code, leave it out with `SANDBOX_REPLICAS=0` in `.env`.
- The `docs/` folder is copied into the image, so the Documentation page works.
- `.env` is passed to the container with `env_file`, so LLM keys and other settings
  in it reach the app. The image does not contain `.env`. Values in the compose file's
  `environment:` list take precedence over `.env`. A missing `.env` is not an error;
  this needs Docker Compose 2.24 or newer. `.dockerignore` keeps every `.env` out of
  the build, the ones in `agents/` and `shared/template_agent/` too, so an image built
  from a working copy holds no keys.

Things to adjust in `docker-compose.yml` before relying on it:

- `DB_TYPE` and `ARTIFACT_SERVICE` come from `.env` and default to `sqlite` and
  `local_folder`, which is what the mounted `./data` and `./artifacts` volumes serve.
  To use PostgreSQL or Supabase, set them in `.env` along with their connection
  settings; [Artifact storage](artifact-storage.md) covers each artifact backend. `DB_HOST` defaults to `localhost`, which inside the container is the
  container itself, so point it at your database host.
- It requires `AUTH_PASSWORD` to be set and refuses to start otherwise. `DB_PASSWORD`
  is optional and only matters for PostgreSQL or MySQL.
- The build argument `AGENTS_LIST` names the hardcoded agents to include.

### Fully local, with Ollama

`docker-compose.local.yml` adds Ollama beside MATE and points MATE's own defaults at it,
so the server sends nothing to a model provider:

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml up --build
```

- **Two more containers:** `ollama`, with its models on the `ollama` volume, and
  `ollama-models`, which pulls the models once and exits. MATE starts after it. The first
  start downloads the models from Ollama's registry; Ollama's port isn't published.
- **Models:** `qwen3:8b` answers and `nomic-embed-text` embeds memory blocks. Set
  `LOCAL_CHAT_MODEL` and `LOCAL_EMBEDDING_MODEL` in `.env` for others. `qwen3:8b`
  needs about 6 GB of memory free for Docker; take `qwen3:4b` on a smaller machine. The chat model has to call tools.
- **What it sets:** `GEMINI_MODEL`, the model of every agent without one (`mate_help`
  too), and `EMBEDDING_MODEL` go to Ollama. LiteLLM uses its bundled price table instead
  of downloading one (`LITELLM_LOCAL_MODEL_COST_MAP`, `LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS`).
  The provider keys `.env` usually holds (Google, OpenAI, Anthropic, DeepSeek, OpenRouter,
  Tavily) are cleared.
- **Ollama outside Docker:** Docker on macOS gets no GPU. Run Ollama on the machine
  itself, pull the models there, and set `LOCAL_OLLAMA_URL=http://host.docker.internal:11434`
  in `.env`. On Linux with an NVIDIA GPU, uncomment the `deploy` block of `ollama`.

After the first sign-in, as a platform administrator:

1. On **Control Room → Platform → Model groups**, edit `local`: add
   `ollama_chat/qwen3:8b`, tick **Call tools** (confirm it on the model's row if asked) and
   **Own servers only**, and save.
2. Put agents on `group/local`. The group refuses a model that isn't on your network, on
   every call. The seeded chess agents are on OpenRouter and don't answer until you move
   them.

What the profile doesn't stop: tools that work elsewhere (`google_search` falls back to
DuckDuckGo without a Tavily key), a provider key a workspace saves on **Models and
keys**, and the CDNs the dashboard loads in the viewer's browser. [What leaves your
server](../user/what-leaves-your-server.md) lists each. Workspaces other than Default
reach Ollama only with `OUTBOUND_ALLOW_PRIVATE_NETWORK=true`, which also lets their
webhooks and MCP servers reach your network.

## Production checklist

Set `MATE_ENV=production`. The server then refuses to start with the default
password or one the docs have shown (`change-me`), without a `SECRET_KEY` or a `MATE_SECRET_KEY`, or without a reachable
database, and forces the session cookie to HTTPS only. `MATE_ALLOW_INSECURE_DEFAULTS`
lets it start all the same.

| Setting | Why |
|---|---|
| `AUTH_PASSWORD` | The default is public. |
| `SECRET_KEY` | Signs the session cookie. Without it, sessions end at every restart. |
| `MATE_SECRET_KEY` | Encrypts the secrets MATE stores; see [Secrets at rest](#secrets-at-rest). Without it they are stored in the clear: the server refuses to start in production, and logs a warning elsewhere. |
| `DB_TYPE=postgresql` and its connection settings | SQLite is fine for one small installation; use a server database for anything shared. |
| `ALLOWED_ORIGINS` | The CORS allowlist. The default is localhost. |
| `TRUSTED_PROXY_HOSTS` | Your reverse proxy's address. The default `*` lets any client spoof `X-Forwarded-*`, and audit logs then record the socket address instead. Without it, widget visitors counted by IP address all have the proxy's (see [Counting end users](end-users.md)). |
| `OAUTH_ALLOWED_DOMAINS` or `OAUTH_ALLOWED_EMAILS` | With single sign-on enabled and neither set, anyone with a Google or GitHub account can create a session. |
| `RATE_LIMIT_ENABLED=true` | Limits and budgets are not applied otherwise. |
| `WIDGET_ORIGIN_STRICT=true` | A widget key's allowed origins are only logged otherwise. |
| `CSP_EXTRA_SOURCES` | Only if your pages load scripts, styles, fonts or frames from a host of your own: the Content-Security-Policy is enforced by default and blocks them otherwise. See [Content-Security-Policy](content-security-policy.md). |
| `ALERTS_ENABLED=true` | Alert rules are not evaluated otherwise. |
| `AUDIT_RETENTION_DAYS` | Entries are kept forever by default. |
| `USAGE_RETENTION_DAYS` | The usage log is kept forever by default, and grows with every model call. See [How long usage is kept](../user/usage-and-audit.md#how-long-usage-is-kept). |

The [configuration reference](../reference/configuration.md) lists every variable.

### One process

Run the auth server as a single process. Bearer tokens, request counters and the
cron scheduler live in its memory: a second worker would reject the first one's
tokens and fire every scheduled trigger twice. `python auth_server.py` already runs
one process. Several instances behind a load balancer are not supported while cron
triggers are in use, since each instance would fire them; `REDIS_URL` shares the
request counters only.

One process also means one event loop. Every request waits while anything holds
it: a dashboard page and a client's streamed reply alike, and long enough is a 502
from the proxy. Routes that query the database are plain functions, which FastAPI
runs in its thread pool, and the async ones keep their database work in a thread
(`shared/test/test_routes_do_not_block.py` fails on an async route that awaits
nothing). To see whether the loop is held in a running instance:

- The log warns `Event loop blocked for N ms; requests in flight: ...` when it is held
  longer than `EVENT_LOOP_LAG_WARN_MS` (250 by default, `0` turns it off). The request
  that held it is among those listed, the longest-running first. With `none`, it was
  work outside a request.
- `; garbage collection: generation 2 for N ms` at the end of the warning means Python's
  collector held it, from whichever thread started the collection, such as a scheduled
  job's. Before it serves, the auth server freezes what it has loaded (`gc.freeze()`), so
  a full collection scans only the objects made since. Without that, a collection scanned
  some 600,000 objects: about 100 ms on a fast laptop and several hundred on a small VPS.
- `/metrics` has the histogram `mate_event_loop_lag_seconds`: how late a 100 ms timer
  woke. Its high buckets filling is the loop being held, whatever held it.

### Behind a reverse proxy

Terminate TLS at the proxy and forward to port 8000. Chat responses are
server-sent events and the Work Room's browser panel uses a WebSocket, so the proxy
must not buffer responses and must allow connection upgrades. Allow long-lived
requests: a webhook trigger answers only when its agent has finished.

### Secrets at rest

MATE stores some secrets it has to read back: a chat integration's (Slack, Telegram, WhatsApp) token and
signing secret, a webhook trigger's signing secret, an agent's **Model API Key**
when it is typed literally rather than as `${VAR}`, a workspace's provider keys
(**Models and keys**), the keys in an agent's MCP servers and tools, and the address and
headers a trigger or an alert rule sends to. With `MATE_SECRET_KEY` set, they
are encrypted in the database with Fernet (AES-128-CBC with an HMAC), those in an
agent's version history included. Generate a key with:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

- **Setting the key on an existing installation.** At its next start the auth
  server encrypts every value still stored in the clear, version history
  included, and logs how many per column.
- **A key that is not a Fernet key** stops the auth server at startup.
- **Keep the key with your database backups, separately from them.** It is not
  `SECRET_KEY`, so rotating the session secret does not touch it. A secret stored
  with one key does not decrypt without it: it reads as empty, the server logs an
  error, the chat platforms' requests and signed webhooks to it are refused, and the secret has
  to be entered again. There is no key rotation yet.
- **Without the key** the auth server refuses to start with `MATE_ENV=production`,
  unless `MATE_ALLOW_INSECURE_DEFAULTS` is set. Elsewhere nothing changes from 1.x,
  and the startup warning gives the number of secrets stored in the clear; a
  workspace's provider keys can't be saved at all.

A stored value is either plain text or `enc:v1:` followed by the Fernet token, so
`shared/utils/secret_box.py` reads both. The columns use its `EncryptedText` type,
which encrypts on write and decrypts on read, so the code that uses them sees plain
text. The JSON columns (`mcp_servers_config`, `tool_config`, `output_config`,
`destination_config`) use `EncryptedSecrets`, which encrypts only the texts
`config_secrets.mask` would hide and leaves the rest of the JSON readable. With the wrong
key, or an earlier version of MATE, such a config is missing its secrets rather than lost.

### First sign-in

The built-in account (`AUTH_USERNAME`) gets the `admin` role on its first chat, so
agents with an empty Allowed Roles list admit it; see
[Authentication and access control](auth-and-access.md#layer-3-the-agent).

## Check a deployment

`/health` answers before anything else is known. These three checks show that the
database is migrated, an agent answers through the widget, and the widget's origin
allowlist is enforced. They need an agent the widget can use (see
[Website widget](../user/widget.md#before-you-start)) and a widget key whose
**Allowed Origins** lists one site, for example `https://allowed.example`.

### Migrations applied

Run this where the server runs, so it reads the same database settings:

```bash
python shared/migrate.py status
# in Docker: docker compose exec mate python shared/migrate.py status
```

Applied and available are the same number, and pending is 0. The start log shows
migrations only at INFO level, so this is the reliable check.

### A streamed reply from an allowed origin

```bash
curl -N "$MATE_URL/widget/api/chat" \
  -H "X-Widget-Key: $WIDGET_KEY" \
  -H "Origin: https://allowed.example" \
  -H "Content-Type: application/json" \
  -d '{"message": "Say hello"}'
```

The response is `text/event-stream`. MATE sends the first event,
`{"session_id": ..., "debug_mode": ...}`, before the model is called, so it proves
nothing on its own. After it come events with `"partial": true`, each carrying a piece
of the answer in `content.parts[].text`, and a last one with `"partial": false`. On
the ADK runtime (the default) that last event also has `"finishReason": "STOP"`; on
the LangGraph runtime (`AGENT_FRAMEWORK=langgraph`) it has no `finishReason`. An event
with `errorCode` (`error_code` on LangGraph) means the model call failed, even though
the status is 200.

### 403 from a disallowed origin

With `WIDGET_ORIGIN_STRICT=true`, the same request from a site that is not on the
list:

```bash
curl -i "$MATE_URL/widget/api/chat" \
  -H "X-Widget-Key: $WIDGET_KEY" \
  -H "Origin: https://not-allowed.example" \
  -H "Content-Type: application/json" \
  -d '{"message": "Say hello"}'
```

returns `403` with `{"detail":"Origin not allowed for this widget key"}`. If it is
answered instead, and the log shows `allowed because WIDGET_ORIGIN_STRICT is off`, the
setting has not reached the server.

The check only proves something when:

- The request sends an `Origin` header. A request with neither `Origin` nor `Referer`
  is not checked, and is answered in strict mode too.
- The key has Allowed Origins. A key without them accepts every origin.
- The disallowed origin is not MATE's own address. Requests from it always pass.

## Standalone build

A standalone build packages one agent tree as a desktop application: a small chat
server with no dashboard and no login, for handing an agent to someone who will not
run MATE.

```bash
python build_standalone_agent.py my_agent.json
cd build/standalone
python standalone_server.py       # try it; opens http://localhost:8080
```

`my_agent.json` is an export from the Agents page. The build folder contains the
server, a SQLite database with the agents, a `.env` to fill with model keys, and a
PyInstaller spec for producing the binary. **Download Binary** on the Agents page
runs the same build in the background.

What carries over and what does not:

- Triggers are bundled, and cron triggers run in the standalone server.
- The skills the agents name are bundled; one that doesn't pass the checks is left out.
- The AI disclosure is shown; `MATE_AI_DISCLOSURE` sets its wording.
- MCP servers that are started as local commands (for example through `npx`) need
  that command installed on every machine that runs the build.
- There is no authentication. Anyone who can reach the port can use the agent, so it
  listens on `127.0.0.1` by default (`STANDALONE_HOST`, `STANDALONE_PORT`).
- 👍/👎 ratings are shown only when the build can send them to a central MATE
  (`MATE_FEEDBACK_URL`, `MATE_FEEDBACK_KEY`); see
  [Standalone build](standalone-build.md#response-ratings).

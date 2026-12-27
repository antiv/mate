# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

MATE (Multi-Agent Tree Engine) is a production-ready web platform built on top of Google ADK that adds database-driven agent management, multi-LLM support, RBAC, MCP integration, token tracking, guardrails, and a dashboard UI.

## Running the Application

```bash
# Setup
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock
cp .env.example .env  # Set GOOGLE_API_KEY or other LLM provider key

# Run (auto-applies DB migrations, default SQLite)
python auth_server.py
# Dashboard: http://localhost:8000  (default login: admin/mate)

# Docker alternative
docker-compose up
```

Two servers run: **Auth Server** (port 8000, FastAPI with HTTP Basic Auth) proxies authenticated requests to the **Agent Server** (port 8001). The agent server framework is selectable via `AGENT_FRAMEWORK`: `adk` (Google ADK runtime, `adk_main.py`, default) or `langgraph` (LangGraph runtime, `langgraph_main.py`, emulates ADK's HTTP/SSE wire contract — see `docs/dev/langgraph-runtime.md`).

## Testing

```bash
# All tests
python -m unittest discover -s shared/test -t . -p "test_*.py" -v

# Single test file
python -m unittest shared.test.test_agent_manager_simple -v

# With coverage
coverage run -m unittest discover -s shared/test -t . -p "test_*.py"
coverage report
```

The tests run on a temporary SQLite database and don't load `.env` (`shared/test/__init__.py`). That only happens with `-t .`. Without it the package setup is skipped, and the tests migrate and write into the database `.env` configures.

The same run ends with a check that no test left a folder in `agents/`. A test that makes an agent's folder patches `dashboard_server.project_root` with a temporary folder.

Tests live in `shared/test/`, covering agent management, tool factory, model switching, RBAC, authorization, migrations, guardrails, tracing, and more.

## Database Migrations

```bash
python shared/migrate.py run       # Apply pending migrations
python shared/migrate.py status    # Check migration status
python shared/migrate.py create    # Create new migration (all three dialects)
```

Migrations auto-apply on server startup. Per-database migration files are in `shared/sql/migrations/{postgresql,mysql,sqlite}/`.

## Architecture

### Dual-Server Design
- `auth_server.py` — FastAPI server handling auth, dashboard routes, and proxying to the agent server
- `adk_main.py` — Google ADK web server with agent runtime (internal, not exposed directly)
- `langgraph_main.py` + `shared/utils/langgraph/` — alternative LangGraph agent runtime behind the same wire contract (`AGENT_FRAMEWORK=langgraph`)
- `server/` — Auth, proxy, widget, and rate-limit middleware

### Agent System
Agents can be **database-driven** (configured via dashboard, stored in `agents_config` table) or **hardcoded** (code in `agents/` subdirectories, each with an `agent.py`). `shared/utils/agent_manager.py` merges both and builds the agent tree at startup.

### Tool Factory
`shared/utils/tools/tool_factory.py` constructs tool sets from database config. Includes MCP tools, image generation, Google Drive, file search, memory blocks, and the self-building `create_agent_tool` that lets agents create/modify other agents at runtime.

### Callbacks & Middleware
`shared/callbacks/` hooks into the ADK request lifecycle for RBAC (`rbac_callback.py`), token tracking (`token_usage_callback.py`), and guardrails (`guardrail_callback.py`, `function_call_guardrail.py`). Rate limiting is in `server/rate_limit_middleware.py`.

### Dashboard routes
Every `/dashboard` route takes `ctx: RequestContext = Depends(get_request_context)` (`server/request_context.py`; routers in `server/` use `get_api_request_context`, which answers 401) and reads the caller from `ctx.user_id` and `ctx.is_admin`. `DashboardAuthzMiddleware` makes `/dashboard/api/*` admin-only outside its allowlists. `shared/test/test_route_inventory.py` fails on a route that skips either. A route filters by `ctx.workspace_id` and answers 404 for another workspace's row; `shared/test/test_cross_workspace.py` checks every route that is not in its `NOT_YET_SCOPED` or `PLATFORM_ONLY` lists. See `docs/dev/auth-and-access.md`.

### MCP Integration
`shared/utils/mcp/` exposes agents as MCP servers and implements MCP client consumption. Agents can both serve and consume MCP protocol tools.

### Database Layer
SQLAlchemy ORM models in `shared/utils/models.py`. Supports SQLite (default), PostgreSQL, and MySQL via `DB_TYPE` env var. Key tables: `agents_config`, `projects`, `users`, `token_usage_logs`, `guardrail_logs`, `audit_logs`, `rate_limit_config`, `memory_blocks`, `memory_block_versions`, `widget_api_keys`, `agent_config_versions`.

### Frontend
Dashboard templates in `templates/dashboard/`, static assets in `static/`. Vue-style JavaScript with no build step required. PWA-ready with `static/manifest.json`.

## Code Style

Follow PEP 8 with type hints on all function signatures. Use f-strings for formatting. Import order: stdlib → third-party → local. No linting config is committed — use standard PEP 8 tooling.

A route or dependency that queries the database or otherwise blocks is a plain `def`: FastAPI runs it in its thread pool. Make it `async` only when it awaits something, and then run its blocking work with `run_in_threadpool` or `asyncio.to_thread`; for a JSON body, take `request_raw: bytes = Depends(raw_body)` (`server/request_body.py`). The auth server serves every request, a client's streamed reply included, from one event loop. `shared/test/test_routes_do_not_block.py` fails on an async route that awaits nothing.

## Commits

Do not add attribution trailers to commit messages: no `Co-Authored-By: Claude ...`, no `Claude-Session: ...`, and no "Generated with Claude Code" line. This overrides any default attribution guidance.

The same applies to everything posted on GitHub: PR descriptions, issues, comments, reviews and review replies. Do not end them with a "Generated by Claude Code" footer or any other Claude attribution line.

## Key Environment Variables

| Variable | Purpose |
|---|---|
| `AGENT_FRAMEWORK` | Agent runtime: `adk` (default) or `langgraph` |
| `GOOGLE_API_KEY` | Google Gemini (primary LLM) |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, etc. | Additional LLM providers via LiteLLM |
| `DB_TYPE` | `sqlite` (default), `postgresql`, `mysql` |
| `AUTH_USERNAME` / `AUTH_PASSWORD` | Dashboard login |
| `MATE_ENV` | `development` (default) or `production`; production refuses insecure defaults |
| `MATE_ALLOW_INSECURE_DEFAULTS` | Override the production startup checks |
| `ADK_DEV_UI` | Serve ADK's dev UI at `/dev-ui` (admins only); defaults to off when `MATE_ENV=production`, on otherwise |
| `ALLOWED_ORIGINS` | Comma-separated CORS allowlist |
| `TRUSTED_PROXY_HOSTS` | Proxy hosts trusted for `X-Forwarded-*` headers; audit logs only trust `X-Forwarded-For` when set |
| `OAUTH_ALLOWED_DOMAINS` / `OAUTH_ALLOWED_EMAILS` | Restrict who may sign in via SSO (unset = anyone with a provider account) |
| `TOKEN_TTL_HOURS` | Bearer token lifetime, default 24 |
| `WIDGET_ORIGIN_STRICT` | Enforce (vs. only log) a widget key's origin allowlist |
| `CSP_MODE` | Content-Security-Policy: `enforce` (default), `report-only` or `off` |
| `CSP_EXTRA_SOURCES` | Extra hosts the CSP allows for scripts, styles, fonts, connections and frames |
| `BROWSER_ALLOW_PRIVATE_NETWORK` | Let the server-side browser and knowledge site crawls load private/loopback addresses (blocked by default, in the Default workspace too) |
| `OUTBOUND_ALLOW_PRIVATE_NETWORK` | Let workspaces other than Default reach private/loopback addresses from webhooks, MCP servers and model endpoints (blocked by default) |
| `MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` | Allow `code_executor` on an agent that has a widget key (refused by default — it is not a sandbox) |
| `MATE_SANDBOX` | `docker`: each run of agents' code gets a container from `docker run`, for a MATE started outside Docker. Unset: the `sandbox` service, where there is one |
| `WIDGET_LEGACY_ADMIN_KEY` | Transitional: let the public widget key work on `/widget/api` admin routes |
| `ADK_HOST` / `ADK_PORT` | ADK server address (default `127.0.0.1:8001`) |
| `ARTIFACT_SERVICE` | `local_folder`, `supabase`, or `s3` |
| `TAVILY_API_KEY` | Web search for `google_search`; falls back to DuckDuckGo when unset |
| `EVAL_JUDGE_MODEL` / `EVAL_IMPROVE_MODEL` | Judge for `llm_judge` evals / model that suggests instruction fixes (falls back to the judge) |
| `SKILL_GENERATOR_MODEL` | Model that drafts a skill on the Skills page, or an agent for an app (falls back to `EVAL_IMPROVE_MODEL`) |
| `EMBEDDING_MODEL` | Embedding model for memory block semantic search (litellm format); `off` by default, so memory search is by keyword |
| `KNOWLEDGE_EMBEDDING_MODEL` | Embedding model for knowledge sources that name none; `off` by default, so they are searched by keyword |
| `RATE_LIMIT_ENABLED` | Enable per-user/agent/project budgets |
| `ALERTS_ENABLED` / `ALERTS_INTERVAL_SECONDS` | Alert rules on agent errors, guardrail bursts and budget thresholds |
| `OTEL_TRACING_ENABLED` | OpenTelemetry distributed tracing (ADK runtime) |
| `LANGSMITH_TRACING` / `LANGSMITH_API_KEY` | LangSmith run tracing (langgraph runtime) |
| `AUDIT_RETENTION_DAYS` | Audit log retention (evidence toward EU AI Act Art. 12) |
| `USAGE_RETENTION_DAYS` | Usage log retention, at least 31 days; unset keeps everything |
| `MATE_AI_DISCLOSURE` | Standalone builds only: wording of the Art. 50 AI disclosure |

## Documentation

`docs/` is served by the dashboard and is part of every change. See `docs/README.md`.

- `docs/reference/` and `llms.txt` are generated. Never edit them by hand. After changing a route, an env var, a model or the tool registry, or adding a guide or changing a guide's `title`, `summary` or `order`, run `python scripts/gen_docs.py` and commit the result; CI fails on a stale reference or `llms.txt` (`--check`).
- `docs/user/` and `docs/dev/` are guides. Before finishing a task, run `python scripts/gen_docs.py drift --base origin/main`. For each guide it lists, read the guide against your change and either update it in the same commit or say in the PR description why it still holds.
- A new feature needs a user guide (what to click, what happens) and, if it has internals worth knowing, a dev guide. Give each a `covers:` list. Describe what the code does, not what it is meant to do.

## Important Documentation

- `AGENTS.md` — Architecture patterns and development guidelines (read before adding new agents or tools)
- `docs/` — User guides (`docs/user/`), developer guides (`docs/dev/`) and the generated reference (`docs/reference/`), also served at `/dashboard/docs`. Feature documentation lives here.
- `documents/` — Not documentation: screenshots for the README, the architecture PDF and its source, announcements.
- `shared/sql/README.md` — SQL directory guide: migration workflow, status queries, and links to the generated database reference


Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, and clarifying questions come before implementation rather than after mistakes.


---
title: "Exposed MCP servers"
summary: The MCP servers MATE serves (images, Google Drive, agents): endpoints, tools and client setup.
audience: dev
order: 54
covers:
  - shared/utils/mcp/**
  - shared/utils/tools/mcp_tools.py
---

# Exposed MCP Servers

MATE exposes:
1. Two built-in MCP (Model Context Protocol) servers (Image Generation, Google Drive)
2. Dynamic agent MCP servers (agents exposed as MCP endpoints)
3. Support for connecting to external MCP servers via agent configuration

## Built-in MCP Servers

### 1. Image Generation MCP Server (`/images/mcp`)

**Endpoints:**
- `GET /images/mcp/health` - Health check (no auth required; status only)
- `POST /images/mcp` - The MCP endpoint: what a client connects to
- `GET /images/mcp` - Server info endpoint; 405 when a client asks it for a stream
- `POST /images/mcp/initialize`, `/tools/list`, `/tools/call` - that method alone, without an MCP client: the body's `params` and `id` are optional
- `OPTIONS /images/mcp` - CORS preflight

**Available Tools (3):**
- `generate_image_gpt_image_1` - Generate images using GPT Image 1 model
  - Sizes: 256x256, 512x512, 1024x1024
  - Supports multiple images (1-10)
- `generate_image_dall_e_3` - Generate images using DALL-E 3 model
  - Sizes: 1024x1024, 1024x1792, 1792x1024
  - Quality: standard, hd
  - Single image only
- `generate_image_nano_banana` - Generate images using Nano Banana (Gemini 3.1 Flash Lite Image via OpenRouter) model
  - `asset_name` is accepted and ignored; `model_config` is no longer taken from callers
  - All three go through the agents' image tool path; see [Image generation](image-generation.md). The image is in the answer, as image content; a generation that failed has `isError: true`

Every route except the health check needs a caller, the same callers as the agent
MCP servers (see [Who may call](#who-may-call)): the tools generate with the
installation's provider keys, so outside a workspace with the server's credentials
(`platform_only.py`, the default workspace's) the caller has to be a platform
administrator, or it answers 403.

Every route except the health check needs a signed-in caller.

**Requirements:** Image generation API keys configured (OpenAI, Google, etc.)

---

### 2. Google Drive MCP Server (`/gdrive/mcp`)

It works with the installation's service account, so it answers a platform
administrator, or a caller whose token's workspace has the `server_credentials`
platform feature (the default workspace always); another workspace's token gets 403.

**Endpoints:**
- `GET /gdrive/mcp/health` - Health check (no auth required)
- `POST /gdrive/mcp` - The MCP endpoint: what a client connects to
- `GET /gdrive/mcp` - Server info endpoint; 405 when a client asks it for a stream
- `POST /gdrive/mcp/initialize`, `/tools/list`, `/tools/call` - that method alone, without an MCP client: the body's `params` and `id` are optional
- `OPTIONS /gdrive/mcp` - CORS preflight

**Available Tools (7):**
- `list_files_in_folder` - List all files in a Google Drive folder
  - Uses `GOOGLE_DRIVE_FOLDER_ID` env var if folder_id not provided
- `read_google_doc` - Read content from a Google Doc/PDF/text file by file ID. A PDF is read up to 50 MB, for at most 15 seconds ([Attached files](architecture.md#attached-files))
- `read_google_doc_by_name` - Read content from a Google Doc by searching for its name in a folder
- `search_files` - Search for files in a Google Drive folder using a query
- `get_file_metadata` - Get metadata for a specific Google Drive file
- `get_file_sharing_permissions` - Get detailed sharing permissions for a file, including email addresses
- `find_by_name` - Find files by name (returns single match with content, or list for multiple matches)

Every route except the health check needs a caller, the same callers as the agent
MCP servers (see [Who may call](#who-may-call)): the tools read Drive with the
server's service account, so outside a workspace with the server's credentials the
caller has to be a platform administrator, or it answers 403.

**Requirements:** `GOOGLE_SERVICE_ACCOUNT_INFO` environment variable must be set

---

### 3. Agent MCP Servers (`/agents/{agent_name}/mcp`)

**Dynamic MCP servers created for each configured agent**, allowing agents to be accessed via standard MCP protocol.

**Configuration:**
Set the `MCP_EXPOSED_AGENTS` environment variable with a comma or space-separated list of agent names. Unset or empty, no agent is exposed:

```bash
MCP_EXPOSED_AGENTS=creative_agent,main_entity,jira_agent
```

**Endpoints (for each agent):**
- `GET /agents/{agent_name}/mcp/health` - Health check (no auth required; shows the agent's name and description)
- `POST /agents/{agent_name}/mcp` - The MCP endpoint: what a client connects to
- `GET /agents/{agent_name}/mcp` - Server info endpoint; 405 when a client asks it for a stream
- `POST /agents/{agent_name}/mcp/initialize`, `/tools/list`, `/tools/call` - that method alone, without an MCP client: the body's `params` and `id` are optional
- `OPTIONS /agents/{agent_name}/mcp` - CORS preflight

`GET /mcp` lists the exposed agents the caller may use:

```json
{"agents": [{"name": "creative_agent", "description": "...",
             "url": "http://localhost:8000/agents/creative_agent/mcp"}]}
```

#### Who may call

Every route except health and CORS preflight, and `GET /mcp`, needs a caller:

- **Credentials:** a personal access token (`Authorization: Bearer mate_pat_...`),
  Basic auth, the dashboard's login token or a dashboard session. Without one the
  route answers 401.
- **API role:** the user is an admin or holds a role in `ALLOWED_API_ROLES`
  (default `admin`, `developer`), as for the OpenAI-compatible API. Otherwise 403.
- **The agent's workspace and roles:** the agent is in the token's workspace, and
  the user may use it there (`allowed_for_roles`; an agent with none is admin-only,
  and an admin passes it). Otherwise 403, and `GET /mcp` leaves the agent out.

`shared/utils/mcp/mcp_auth.py` does the check, using `get_pat_user` from
`server/pat_auth.py` and `RBACMiddleware.check_agent_access`. The agent
then runs as the caller, over `/run_sse`: its sub-agents' roles, the tools that need an
admin, usage, and the rate limits and budgets are the caller's. An approval request it
makes is recorded as an MCP run's, answered in the inbox
([Approval requests](approvals.md)); the call says what it waits for.
`/gdrive/mcp` applies the first two checks.

**Available Tools (1 per agent):**
- `call_{agent_name}_agent` - Call the agent with a message
  - **Parameters:**
    - `message` (required): The message to send to the agent
    - `session_id` (optional): calls of one caller with the same `session_id` continue one conversation; without it, each call is a conversation of its own. The session (`mcp_session_id`) is made from the caller, the agent and the `session_id`, so the same `session_id` of another caller is another conversation. It is among the caller's own in the Work Room
  - **Returns:** Agent's response as text content. A run that failed has `isError: true` and the error as its text

**Prompt and resource (1 each per agent):**
- Prompt `ask_{agent_name}` with a required `question` argument. `prompts/get`
  returns one user message that tells the client's model to call
  `call_{agent_name}_agent` with the question.
- Resource `mate://agents/{agent_name}/about` (`text/markdown`): the agent's name,
  description and the tool to call. It does not include the agent's instruction.
- Both are served on the JSON-RPC endpoint (`POST /agents/{agent_name}/mcp`), which
  `initialize` announces with the `prompts` and `resources` capabilities.

**How It Works:**
- Agent MCP servers are created dynamically at server startup
- Reads agent configurations from the `agents_config` database table
- Only agents listed in `MCP_EXPOSED_AGENTS` are exposed
- Each agent becomes accessible via MCP protocol
- Agent descriptions from the database are used as MCP server descriptions
- A tool call runs the agent over `/run_sse`, on either runtime

**Example Usage:**

```bash
# List tools for an agent
curl -u admin:mate -X POST http://localhost:8000/agents/creative_agent/mcp/tools/list \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "method": "tools/list", "id": 1}'

# Call an agent
curl -u admin:mate -X POST http://localhost:8000/agents/creative_agent/mcp/tools/call \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "method": "tools/call",
    "params": {
      "name": "call_creative_agent_agent",
      "arguments": {
        "message": "Write a creative story about a robot"
      }
    },
    "id": 1
  }'
```

**Requirements:**
- Agents must exist in the `agents_config` table
- Agents must not be disabled (`disabled = false`)
- Agent names must be listed in `MCP_EXPOSED_AGENTS` environment variable
- The agent server must be running

---

## External MCP Servers

Agents can connect to external MCP servers via the `mcp_servers_config` field in the `agents_config` database table. The remote server's tools are exposed to the agent as ordinary tools. A tool the server marks as only for its own view (`_meta.ui.visibility` without `model`, from MCP Apps) is left out: `for_model()` in `mcp_tools.py`, for both runtimes and for connected accounts.

Two transports are supported, chosen by what the server entry contains:

| Entry has | Transport | Use for |
|-----------|-----------|---------|
| `url` | Streamable HTTP (or SSE) | Remote servers reachable over the network |
| `command` + `args` | stdio | Servers that run as a local subprocess |

If an entry sets both, `url` wins and the command is ignored.

Outside the Default workspace two more rules apply, and a server that breaks one is
skipped with an error in the log while the agent keeps its other tools:

- a `url` on the server's own network (loopback, private, link-local) is refused
  (`outbound.outbound_refusal`; `OUTBOUND_ALLOW_PRIVATE_NETWORK=true` lifts it);
- a stdio server runs only when a platform administrator has enabled the `code`
  platform feature for the agent's workspace (`platform_only.may_use(FEATURE_CODE, ...)`).

### HTTP servers

**Configuration Format:**
```json
{
  "mcpServers": {
    "server_name": {
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer YOUR_TOKEN"},
      "transport": "streamable_http",
      "timeout": 60
    }
  }
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `url` | string | required | Server endpoint. Must be `http` or `https`; anything else is refused |
| `headers` | object | `{}` | Extra request headers, typically `Authorization` |
| `transport` | string | `streamable_http` | `streamable_http` or `sse` for older servers. `type` is accepted as a synonym |
| `timeout` | number | 60 | How long a tool call may take, in seconds. Raise it for slow tools |
| `connect_timeout` | number | 5 | How long to wait for the connection itself |
| `auth` | object | none | Each person signs in with their own account. Such a server isn't called yet: see [Connected accounts](connected-accounts.md) |

This replaces the older workaround of wrapping a remote server in `npx mcp-remote`
over stdio, which needed Node on the host and a subprocess per server.

### Secrets: `${VAR}` interpolation

Any string value in a server entry may reference the server's environment as
`${VAR}` — in `headers`, `url`, `command`, `args` or `env`. The value is read from
the environment when the toolset is built, so credentials stay out of the
`agents_config` row and out of config exports.

```json
{
  "mcpServers": {
    "tavily": {
      "url": "https://mcp.tavily.com/mcp",
      "headers": {"Authorization": "Bearer ${TAVILY_API_KEY}"}
    }
  }
}
```

Rules:

- Only `${NAME}` is a placeholder. A bare `$NAME` is left alone.
- **If a referenced variable is unset, the server is skipped** and the agent
  answers without its tools, with the missing names logged. Sending the request
  without the credential, or with the literal text `${NAME}` as the credential,
  are both worse failures.
- A variable that is set but empty is treated as a real value, not a miss.

Note that interpolation reads the server's environment, so anyone who can edit an
agent's MCP config can route an environment value to the URL they choose. That is
the same trust level agent configuration already carries.

### stdio servers

**Configuration Format:**
```json
{
  "mcpServers": {
    "server_name": {
      "command": "npx",
      "args": ["mcp-remote", "https://mcp.example.com/mcp/?apiKey=..."],
      "env": {},
      "timeout": 60
    }
  }
}
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `command` | string | required | Command to execute (e.g. `npx`) |
| `args` | array | required | Command arguments |
| `env` | object | `{}` | Environment variables |
| `timeout` | number | 60 | Request timeout in seconds. Use higher values (e.g. 300) for slow tools like `tavily_research`. |

**Example - Tavily Search MCP:**
```json
{
  "mcpServers": {
    "tavily-search-mcp": {
      "command": "npx",
      "args": ["mcp-remote", "https://mcp.tavily.com/mcp/?tavilyApiKey=..."],
      "env": {},
      "timeout": 300
    }
  }
}
```

External MCP servers are created via `create_mcp_tools_from_config()`, which dispatches on the server entry: `create_mcp_toolset_http()` for a `url` (`StreamableHTTPConnectionParams` or `SseConnectionParams`) and `create_mcp_toolset_command()` for `command`/`args` (`StdioConnectionParams`).

---

## Protocol Details

- **Server:** the MCP Python SDK's (`mcp.server.lowlevel.Server`), behind MATE's routes and authentication (`shared/utils/mcp/served.py`). It negotiates the protocol version and answers `ping`, notifications and messages that aren't valid
- **Transport:** streamable HTTP, stateless: each `POST` is answered on its own, with JSON. The servers send nothing on their own, so a `GET` that asks for `text/event-stream` gets 405, which MCP clients expect. The legacy HTTP+SSE transport isn't served
- **Headers:** `Content-Type: application/json` is required on the MCP endpoint. `Accept` may be anything
- **Arguments** are checked against the tool's schema; wrong ones, and an unknown tool, are error `-32602`
- **A request body** may have 4 MB
- **Checked with** the SDK's client (2.3.0), by `shared/test/test_mcp_served.py`, with `initialize` and with the newest protocol
- **CORS:** Enabled for web-based MCP clients
- **Authentication:** Every endpoint except health and CORS preflight requires a caller. Agent servers, `GET /mcp`, `/gdrive/mcp` and `/images/mcp` take a personal access token, Basic auth, the dashboard's login token or a session ([Who may call](#who-may-call)); `/gdrive/mcp` and `/images/mcp` only in a workspace with the server's credentials, or for a platform administrator
- **Availability:** both built-in servers answer 503 while their dependencies aren't configured; the image server's health check reports `degraded` with the reason

---

## Implementation

- **Shared layer:** `serve()` in `shared/utils/mcp/served.py` registers the routes of one server and hands its messages to the SDK
- **Servers:** `AgentMCPServer`, `ImageMCPServer` and `GoogleDriveMCPServer` in `shared/utils/mcp/` give it their tools, prompts and resources
- **Agent MCP Manager:** `AgentMCPManager` in `shared/utils/mcp/agent_mcp_manager.py` makes the server of each exposed agent
- **Initialization:** MCP servers are initialized in `auth_server.py` via `initialize_mcp_servers()`
- **Tool Creation:** External MCP tools are created via `create_mcp_tools_from_config()` in `shared/utils/tools/mcp_tools.py`

## Environment Variables

```bash
# Configure which agents to expose as MCP servers (comma or space-separated)
MCP_EXPOSED_AGENTS=creative_agent,main_entity,jira_agent

# ADK server configuration (for agent MCP calls)
ADK_HOST=127.0.0.1
ADK_PORT=8001
```

---

## MCP Client Configuration Examples

### Claude Desktop

Add to your Claude Desktop configuration file (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "mate-chess-mate-root": {
      "url": "http://localhost:8000/agents/creative_agent/mcp",
      "headers": {
        "Authorization": "Basic YWRtaW46bWF0ZQ=="
      }
    },
    "mate-main-entity": {
      "url": "http://localhost:8000/agents/main_entity/mcp",
      "headers": {
        "Authorization": "Basic YWRtaW46bWF0ZQ=="
      }
    },
    "mate-image-generation": {
      "url": "http://localhost:8000/images/mcp",
      "headers": {
        "Authorization": "Basic YWRtaW46bWF0ZQ=="
      }
    },
    "mate-google-drive": {
      "url": "http://localhost:8000/gdrive/mcp",
      "headers": {
        "Authorization": "Basic YWRtaW46bWF0ZQ=="
      }
    }
  }
}
```

**Note:** `YWRtaW46bWF0ZQ==` is the base64 encoding of `admin:mate` (default credentials). Replace with your actual credentials if different.

### Cursor IDE

Add to your Cursor MCP configuration (`~/.cursor/mcp.json` or similar):

```json
{
  "mcpServers": {
    "mate-chess-mate-root": {
      "command": "npx",
      "args": [
        "mcp-remote",
        "http://localhost:8000/agents/creative_agent/mcp",
        "--header",
        "Authorization: Basic YWRtaW46bWF0ZQ=="
      ]
    },
    "mate-main-entity": {
      "command": "npx",
      "args": [
        "mcp-remote",
        "http://localhost:8000/agents/main_entity/mcp",
        "--header",
        "Authorization: Basic YWRtaW46bWF0ZQ=="
      ]
    }
  }
}
```

### Generic HTTP MCP Client

For clients that support HTTP-based MCP servers:

```json
{
  "mcpServers": {
    "mate-chess-mate-root": {
      "type": "http",
      "url": "http://localhost:8000/agents/creative_agent/mcp",
      "auth": {
        "type": "basic",
        "username": "admin",
        "password": "mate"
      }
    }
  }
}
```

### Using Bearer Token Authentication

For the agent servers and `/gdrive/mcp`, use a personal access token from the
account menu in the dashboard: `"Authorization": "Bearer mate_pat_..."`. It lasts
until it expires or is revoked.

A login token works for every server, including `/images/mcp`, but expires after
`TOKEN_TTL_HOURS` (default 24):

1. **Get a token:**
   ```bash
   curl -u admin:mate -X POST http://localhost:8000/auth/token
   ```

2. **Use in MCP client config:**
   ```json
   {
     "mcpServers": {
       "mate-chess-mate-root": {
         "url": "http://localhost:8000/agents/creative_agent/mcp",
         "headers": {
           "Authorization": "Bearer YOUR_TOKEN_HERE"
         }
       }
     }
   }
   ```

### Testing MCP Connection

Test your MCP server connection:

```bash
# Health check
curl http://localhost:8000/agents/creative_agent/mcp/health

# Initialize
curl -u admin:mate -X POST http://localhost:8000/agents/creative_agent/mcp/initialize \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "method": "initialize", "params": {}, "id": 1}'

# List tools
curl -u admin:mate -X POST http://localhost:8000/agents/creative_agent/mcp/tools/list \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "method": "tools/list", "params": {}, "id": 1}'

# Call agent
curl -u admin:mate -X POST http://localhost:8000/agents/creative_agent/mcp/tools/call \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "method": "tools/call",
    "params": {
      "name": "call_creative_agent_agent",
      "arguments": {
        "message": "Hello, agent!"
      }
    },
    "id": 1
  }'
```

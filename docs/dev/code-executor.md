---
title: "Code executor setup"
summary: What the code executor tool runs, where, and how to contain it.
audience: dev
order: 220
covers:
  - server/attached_files.py
  - shared/utils/tools/code_executor_tools.py
  - shared/utils/tools/tool_factory.py
  - templates/dashboard/modals/config_modals.html
  - static/js/agent-tools.js
---

# Code Executor Tool

## Overview

The Code Executor tool allows agents to write and run Python scripts (and shell commands) at runtime. This is useful for agents that need to perform calculations, data transformations, generate files, or execute any logic that is easier expressed as code than natural language.

## Tools Provided

When enabled, the agent receives two tools. Where they run is the agent's setting `code_executor.run_in`:

| `run_in` | |
|---|---|
| `sandbox`, or nothing | In [the sandbox](sandbox.md): a container without a network, the server's environment or its files. On an installation without one the agent doesn't get the tools, and its page and the log say so |
| `server` | On the server, as the server's user. Agents that had the tool before 2.7 have this, by migration V088, until a platform administrator changes it |

`sandbox.run_in(tool_config)` reads it. An imported agent, one from a template, or an older
version that is restored has no `run_in`, so its code runs in the sandbox.

### `execute_python_code`

Runs Python source code: `script.py` in the sandbox's `/work`, or, on the server, in a temporary directory (`mate_exec_*`).

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `code` | `str` | *required* | Python source code to execute |
| `files` | `list[str]` | none | Only in the sandbox: names of the conversation's artifacts to put in the script's folder |
| `timeout_seconds` | `int` | 30 | Max execution time (capped at 120s) |

**Returns:**
```json
{
  "status": "success",
  "stdout": "Hello world\n",
  "stderr": "",
  "exit_code": 0,
  "timed_out": false
}
```

In the sandbox, what the script saves in the folder `out` becomes the conversation's files. The
answer then has their names in `files`, and in `files_not_saved` those that were
[over the limits](sandbox.md#limits) or couldn't be saved. The [chats](client-contract.md) get them as
any artifact, in the event's `artifactDelta`: an image is shown, another file is a button that
downloads it. An image drawn by code isn't marked as made by AI, as a model's image is.

**A file a person attaches** in the Work Room, the standalone chat or the widget is saved as an
artifact too, before the run, when the agent or one below it runs code in the sandbox
(`server/attached_files.py`). The message then tells the model its name. The model still gets the
file as without code (an image, a PDF, or the text), but of a text over 20,000 characters only the
start, since code can read all of it. An `.xlsx` file reaches the model by its name alone; without
such an agent it is refused with a `400`. Attachments on `/v1`, over A2A and in the channels aren't
saved.

Empty code returns only `status` and `error_message`:
```json
{
  "status": "error",
  "error_message": "No code provided."
}
```

An exception, or a sandbox that is busy or stopped, adds `"exit_code": -1, "timed_out": false` to that. A timeout returns `"status": "error"` with `stdout` empty, the timeout message in `stderr`, `"exit_code": -1` and `"timed_out": true`.

### `execute_shell_command`

Runs a shell command: with `bash` in the sandbox's `/work`, or, on the server, with `sh` in the server's working directory.

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `command` | `str` | *required* | Shell command to execute |
| `timeout_seconds` | `int` | 30 | Max execution time (capped at 120s) |

**Returns:** The same shapes as `execute_python_code`, including on an empty command, an exception or a timeout.

## Configuration

### Enable via Dashboard

1. Open the agent in the Dashboard
2. Click **Tool Configuration**
3. Check the **Code Executor** checkbox
4. Under **Code runs**, leave **In the sandbox** or choose **On the server**
5. Click **Save**

The page keeps the agent's `timeout`, and warns when the installation has no sandbox, when the sandbox isn't running, and what code on the server can read.

### Enable via `tool_config` JSON

```json
{
  "code_executor": true
}
```

`false` is off. With a custom default timeout (seconds), on the server:

```json
{
  "code_executor": {
    "timeout": 60,
    "run_in": "server"
  }
}
```

### Enable via SQL

```sql
UPDATE agents_config
SET tool_config = '{"code_executor": true}'
WHERE name = 'my_agent';
```

## Limits & Safety

| Limit | Value |
|---|---|
| Max timeout | 120 seconds |
| Default timeout | 30 seconds |
| Max output size | 50,000 characters (stdout/stderr each) |

The sandbox has [more limits](sandbox.md#limits), and nothing is kept there between two calls: a file an earlier call made is named in `files`.

On the server, Python is the first `python` on `PATH`, not necessarily `sys.executable`. Scripts get the packages of that `python`, which is the server's own environment only if its `python` comes first on `PATH`. Both tools inherit the server's environment variables there.

### Never on a public agent

On the server this tool is not a sandbox. There it grants host code execution to anyone who can prompt that agent, running as the server user with the server's environment and full filesystem and network access.

MATE enforces two strict protections against exposure, wherever the code runs. The first: **an agent that has a widget API key, or that is below one that has, does not receive the code executor tools.** Below means a sub-agent at any depth, or a node of a graph (`workspaces.agents_above`). A widget key makes the agent promptable by anonymous visitors on an embedding site, which would turn the executor into remote shell access for the public internet. The refusal is logged at load time, and the dashboard modal (`templates/dashboard/modals/config_modals.html` / `static/js/agent-tools.js`) warns when you tick the box on an agent with a key of its own.

The second: **an agent that a client app may call, or that is below such an agent (a sub-agent at any depth, or a node of a graph), does not receive them either.** Anyone can take an [app key](../user/app-keys.md) out of an app. The App keys page refuses an agent whose tree runs code, and `ToolFactory._agent_in_client_app` refuses the tools to one that got the executor afterwards. No variable skips this check. To use the executor, take the agent out of the app.

With workspaces, the executor is also platform-only (`shared/utils/platform_only.py`): only a platform administrator can give it to an agent or change its configuration, and an agent receives it only in a workspace with the `code` platform feature: the default workspace, or one a platform administrator has enabled it for (`may_use(FEATURE_CODE, ...)`). That refusal is logged at load time too. See [Authentication and access control](auth-and-access.md#what-only-a-platform-administrator-may-give-an-agent).

All these checks are `ToolFactory.code_executor_allowed(config)`. A skill's scripts ask the same method: an agent runs them only when it has the executor and passes it ([Skills](skills.md#scripts)).

A widget key counts whether or not it is currently active. Reactivating an inactive key is a dashboard toggle that does not touch the agent configuration, so an inactive key represents exposure waiting to happen. To use the executor on such an agent, delete the widget key, or take the agent out of the tree the key opens.

An agent gets its tools when it is loaded, so creating or deleting a widget key, or giving it another agent, reloads the agents (`_reload_agents` in `server/widget_routes.py`).

| Variable | Effect |
|---|---|
| `MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET` | `1`, `true`, or `yes` skips the widget check. Only set this if the widget key is not reachable by untrusted users. |

The checks fail closed: if it cannot reach the database to determine exposure, the tools are refused rather than granted.

## Example Agent Instruction

```
You are a data analysis agent. When users ask you to compute, transform, 
or analyze data, write a Python script using the execute_python_code tool 
and return the results. Use pandas, numpy, or standard library as needed.
Always print your final results to stdout.
```

## Architecture Notes

These are about code on the server:

- For Python executions, a temp directory (`mate_exec_*`) is created and `script.py` is written to it. Cleanup removes `script.py` and attempts `os.rmdir(tmp_dir)`. If the script wrote additional files into that directory, `rmdir` fails silently and the temporary folder remains on disk.
- Shell commands run directly with `shell=True` in the server's working directory without a temporary folder.
- `execute_python_code` runs with `os.environ` plus `PYTHONDONTWRITEBYTECODE=1`; `execute_shell_command` passes no `env`, so the shell gets `os.environ` unchanged.
- Timed-out processes trigger a timeout error. For `execute_shell_command`, only the spawned `/bin/sh` shell process is killed; child processes it launched can continue running in the background.
- `run_capped(argv, timeout, cwd, env)` runs a command without a shell under the same timeout and output cap; a skill's scripts run through it (`skill_tools.run_script`). `configured_timeout(tool_config)` reads the agent's `timeout` for both.
- Prefer the sandbox. Code on the server can read `MATE_SECRET_KEY`, so an agent tree with such an agent gets no [connected accounts](connected-accounts.md).


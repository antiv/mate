---
title: "Workflow (graph) agents"
summary: Route between sub-agents with a graph: conditional edges, routers, retries and approval.
audience: user
order: 25
covers:
  - shared/utils/agent_manager.py::GraphWorkflow
  - shared/utils/agent_manager.py::_initialize_agent
  - shared/utils/tools/tool_factory.py::_apply_confirmation_wrapping
  - static/js/agents-visual-builder.js
  - static/js/workflow-edges.js
---

# Workflow Agents (ADK 2.x Graph Runtime)

MATE `graph` agents compile to the ADK 2.x Workflow graph engine. The graph is
configured in the agent's `planner_config`: on the agent's page, in the **Planner**
section, where the JSON goes.

Graph agents run on the ADK runtime only. With `AGENT_FRAMEWORK=langgraph`, building
one fails with "has type 'graph' which is not supported by the langgraph runtime".

## Conditional routing

```json
{
  "edges": [
    ["START", "classifier"],
    {"from": "classifier", "to": "intent_router"},
    {"from": "intent_router", "to": "refund_agent", "route": "refund"},
    {"from": "intent_router", "to": ["faq_agent", "log_agent"], "route": "faq"}
  ],
  "router_nodes": [
    {
      "name": "intent_router",
      "state_key": "classifier_output",
      "routes": ["refund", "faq"],
      "default_route": "faq"
    }
  ]
}
```

- **`edges`** — list entries are sequential chains (`["a", "b", "c"]`); dict
  entries are `{"from", "to", "route"}`. `to` may be a list (fan-out), and so may
  `route` (any of them). A node is named by a sub-agent's name, a router's or join's
  name, or `START`.
  - An edge **without** `route` is always followed, whatever route the node emitted.
  - An edge with a `route` is followed when the node emits that route.
  - An edge with `"route": "__DEFAULT__"` is followed when none of the node's other
    routed edges matched.
  - Without `edges`, the sub-agents run one after another, in order.
- **`router_nodes`** — deterministic routers. Each reads `state[state_key]`
  (falling back to `state["<state_key>_output"]`, where LLM sub-agent output
  lands via `output_key`), matches it against `routes` (exact then substring,
  case-insensitive) and emits that route. No match → `default_route`; with no
  `default_route` either, it emits none, and only the router's edges without a
  `route` are followed.
- **`join_nodes`** — names treated as fan-in JoinNodes (names containing
  "join" are auto-detected).

A node that is an agent has to be an agent of the graph agent's own workspace.
Saving a `planner_config` that names an agent of another workspace answers "Not an
agent of this workspace", and a graph agent saved that way earlier doesn't load.
It doesn't have to be the graph agent's sub-agent. It is built with the graph, from its
saved configuration, so what holds for the graph's sub-agents holds for it too: which
tools it gets, and whether the graph can use [connected accounts](connected-accounts.md).
A graph agent whose nodes lead back to itself doesn't load.

## Draw the routing in the Visual Builder

**Studio → Visual Builder** draws a graph agent's `edges` as dashed teal lines with
their route labels, and its routers and joins as pills. You can also edit them there,
without writing the JSON:

- **Add an edge:** drag from the bottom of one sub-agent to the top of another sub-agent
  of the same graph agent. A router or join pill can be either end. To set where the
  graph starts, drag from the graph agent itself to a sub-agent: that is an edge from
  `START`. A drag to an agent outside the graph agent doesn't make a routing edge.
- **Give it a route:** click the edge. In the side panel, type the route, or several
  separated by commas, and click **Apply**. Leave it empty for an edge that is always
  followed. Tick **Default route** for `__DEFAULT__`.
- **Delete it:** **Delete edge** in the side panel, the **Delete** tool on the canvas,
  or select the edge and press Backspace.

The changes are drawn at once but not saved yet. A bar above the canvas says which
graph agents changed. **Save routing** writes their `edges` and keeps the rest of
`planner_config` as it is. **Discard** draws the saved routing again. The bar also
warns when a graph agent has no edge from `START`, as it would not start.

An edge in a chain (`["a", "b", "c"]`) that you give a route, or delete, is taken out
of the chain: the rest of the chain stays a chain. An edge with several targets is
split the same way. A hardcoded graph agent can't be changed.

## Retry (framework-level resilience)

```json
{
  "retry_config": {"max_attempts": 3, "initial_delay": 1.0, "backoff_factor": 2.0},
  "node_retry": {"refund_agent": {"max_attempts": 2}}
}
```

- `retry_config` in any agent's `planner_config` applies to that agent node
  (llm or graph). On a graph agent, every node without its own retry policy takes
  it. A failed node is retried on its own, while the other nodes keep running. When
  its attempts are spent, the graph fails and is not run again from the start.
- `node_retry` (graph agents) applies per sub-agent/router node, and replaces the
  graph's `retry_config` for that node. A node that is itself a workflow agent
  (graph or loop) gets it too.
- Note: broad `try/except` inside tools masks failures and disables framework
  retries — let exceptions propagate from tools that should be retried.

## Human-in-the-loop approval

- `tool_config: {"require_confirmation": ["tool_name", ...]}` makes the named
  tools, an MCP server's too, ask first: the invocation pauses
  and waits for user approval before executing the tool. The object form also
  says who approves and who is told, and can hold rules on a call's arguments: see
  [Who approves, and who is told](tools-and-mcp.md#who-approves-and-who-is-told).
- `RESUMABILITY_ENABLED=true` (env, ADK runtime) makes the App resumable so paused/failed
  invocations can be resumed from the last event.

## App-wide plugin mode

On the ADK runtime, `MATE_PLUGINS_ENABLED=true` (env) registers
`shared/callbacks/mate_plugin.py` (RBAC, guardrails, user profile, token tracking,
model error logging) as an ADK Plugin on the App
instead of per-agent model callbacks. This covers every agent in the app,
including agents created at runtime via `create_agent_tool`. When enabled,
`agent_manager` skips per-agent callback wiring to avoid double execution.

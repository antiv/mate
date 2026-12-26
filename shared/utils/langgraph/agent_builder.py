"""
Builds compiled LangGraph graphs from agents_config DB rows.

v1 supports `llm` type agents (create_react_agent). Sub-agent delegation uses a
transfer_to_agent handoff tool (same name/semantics as ADK): each agent in the
tree becomes a node in a parent StateGraph, and a transfer persists across
turns via the checkpointed `current_agent` key. `graph`/`loop` workflow types
are reported as unsupported and produce a friendly error event instead of
failing.
"""

import asyncio
import json
import logging
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional, Set, Tuple

from shared.utils import account_tools, run_options
from shared.utils.model_groups import group_of
from shared.utils.person_stamp import Person
from shared.utils.tools.user_profile_tools import profile_enabled

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent.parent
CHECKPOINT_DB_PATH = PROJECT_ROOT / "lg_checkpoints.db"

TRANSFER_TOOL_NAME = "transfer_to_agent"
# Graphs kept that were built for a run's options
_OPTIONS_KEPT = 64
# ADK's name for the tool that carries a structured final answer
SET_MODEL_RESPONSE_TOOL_NAME = "set_model_response"

_STRUCTURED_RESPONSE_NOTE = (
    "IMPORTANT: You have access to other tools, but you must provide your final "
    f"response using the {SET_MODEL_RESPONSE_TOOL_NAME} tool with the required structured "
    f"format. After using any other tools needed to complete the task, always call "
    f"{SET_MODEL_RESPONSE_TOOL_NAME} with your final answer in the specified schema format."
)


class AgentNotFoundError(Exception):
    pass


class UnsupportedAgentTypeError(Exception):
    def __init__(self, agent_name: str, agent_type: str):
        self.agent_name = agent_name
        self.agent_type = agent_type
        super().__init__(f"Agent '{agent_name}' has type '{agent_type}' which is not supported by the langgraph runtime")


@dataclass
class Accounts:
    """What a person's run has of the tree's servers that people sign in to."""
    person: Person
    found: List[account_tools.Found]

    def of(self, agent_name: str) -> List[account_tools.Found]:
        return [f for f in self.found if f.server.agent_name == agent_name]


class BuiltAgent:
    """A compiled graph plus per-agent metadata for the run loop."""

    def __init__(self, name: str, graph: Any, model_name: str, config: Dict[str, Any],
                 guardrail_engines: Optional[Dict[str, Any]] = None,
                 model_names: Optional[Dict[str, str]] = None,
                 fallback_models: Optional[Dict[str, str]] = None,
                 group_models: Optional[Dict[str, Any]] = None,
                 client_tool_names: Optional[Set[str]] = None,
                 account_servers: Optional[List[account_tools.AccountServer]] = None):
        self.name = name
        # The tree's MCP servers that people sign in to
        self.account_servers = account_servers or []
        # The client's tools the root agent has (the agent's own win a name clash)
        self.client_tool_names = set(client_tool_names or ())
        self.graph = graph
        self.model_name = model_name
        self.config = config
        self.guardrail_engines = guardrail_engines or {}
        # author (agent name) → model name, for token logging in multi-agent trees
        self.model_names = model_names or {name: model_name}
        # author → configured fallback model, for agents that have one
        self.fallback_models = fallback_models or {}
        # author → its GroupChatModel, for agents that name a model group
        self.group_models = group_models or {}


_checkpointer = None


async def get_checkpointer():
    """Shared checkpointer holding graph state (messages, interrupts) per thread/session."""
    global _checkpointer
    if _checkpointer is None:
        try:
            import aiosqlite
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
            conn = await aiosqlite.connect(str(CHECKPOINT_DB_PATH))
            _checkpointer = AsyncSqliteSaver(conn)
            await _checkpointer.setup()
            logger.info(f"LangGraph checkpointer: sqlite at {CHECKPOINT_DB_PATH}")
        except Exception as e:
            from langgraph.checkpoint.memory import InMemorySaver
            logger.warning(f"Falling back to in-memory checkpointer (no session persistence): {e}")
            _checkpointer = InMemorySaver()
    return _checkpointer


def _load_agent_config(agent_name: str) -> Optional[Dict[str, Any]]:
    from shared.utils.database_client import get_database_client
    from shared.utils.models import AgentConfig

    db_client = get_database_client()
    session = db_client.get_session() if db_client else None
    if not session:
        raise RuntimeError("Database not available")
    try:
        row = session.query(AgentConfig).filter(
            AgentConfig.name == agent_name,
            AgentConfig.disabled == False
        ).first()
        return row.to_dict() if row else None
    finally:
        session.close()


def _load_child_configs(parent_name: str) -> List[Dict[str, Any]]:
    """All enabled agents of the parent's workspace that list parent_name among their
    parent_agents (D1, as AgentManager.get_subagents)."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import DEFAULT_WORKSPACE_ID, AgentConfig, Project
    from shared.utils.workspaces import agent_workspace

    db_client = get_database_client()
    session = db_client.get_session() if db_client else None
    if not session:
        return []
    try:
        workspace_id = agent_workspace(session, parent_name) or DEFAULT_WORKSPACE_ID
        rows = session.query(AgentConfig).join(Project, AgentConfig.project_id == Project.id).filter(
            AgentConfig.disabled == False, Project.workspace_id == workspace_id).all()
        return [row.to_dict() for row in rows if parent_name in row.get_parent_agents()]
    finally:
        session.close()


def _json_field(config: Dict[str, Any], key: str) -> Dict[str, Any]:
    raw = config.get(key)
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


def _schema_model(config: Dict[str, Any], key: str, suffix: str) -> Optional[Any]:
    """The Pydantic model for the agent's `input_schema` / `output_schema`, or None.

    Parsed as AgentManager does on ADK: a JSON string or a dict, converted with
    json_schema_to_pydantic_model. An invalid schema is logged and ignored.
    """
    from shared.utils.agent_manager import json_schema_to_pydantic_model

    agent_name = config.get("name", "unknown")
    raw = config.get(key)
    if not raw:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning(f"Invalid JSON in {key} for agent {agent_name}")
            return None
    if not raw:
        return None
    try:
        return json_schema_to_pydantic_model(raw, f"{agent_name.replace('_', '').title()}{suffix}")
    except Exception as e:
        logger.warning(f"Failed to convert {key} to Pydantic model for agent {agent_name}: {e}")
        return None


def _make_set_model_response_tool(output_model: Any):
    """ADK's set_model_response: the agent ends its turn by calling it with the
    final answer, which must match the output schema. return_direct ends the
    run there, with the validated JSON as the tool's result."""
    from langchain_core.tools import StructuredTool

    def set_model_response(**kwargs: Any) -> str:
        return output_model(**kwargs).model_dump_json(exclude_none=True)

    return StructuredTool.from_function(
        func=set_model_response,
        name=SET_MODEL_RESPONSE_TOOL_NAME,
        description="Provide the final structured response in the required format.",
        args_schema=output_model,
        return_direct=True,
    )


def _make_response_tool(schema: Dict[str, Any]) -> Any:
    """set_model_response for a run's response_format (shared/utils/run_options.py): the
    caller's JSON schema as it is, and the arguments as the answer. The OpenAI API
    checks it."""
    from langchain_core.tools import BaseTool

    class ResponseTool(BaseTool):
        def _run(self, /, **answer: Any) -> str:
            return json.dumps(answer, ensure_ascii=False)

    return ResponseTool(name=SET_MODEL_RESPONSE_TOOL_NAME,
                        description="Give the final answer, in the required format.",
                        args_schema=schema, return_direct=True)


def _generation_config(config: Dict[str, Any], options: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The agent's generate_content_config, with what the run's caller asked for."""
    own = _json_field(config, "generate_content_config")
    if not options:
        return own
    return {**own, **run_options.generation(options, config.get("model_name"), own.get("max_output_tokens"))}


def _current_turn(messages: List[Any]) -> List[Any]:
    """Messages from the latest human message on: include_contents="none"."""
    from langchain_core.messages import HumanMessage

    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            return messages[index:]
    return messages


def _fallback_model(config: Dict[str, Any]) -> Optional[str]:
    """The agent's fallback model, or None when unset or the same as its own model."""
    from shared.utils.langgraph.model_factory import litellm_model_name

    fallback = (config.get("fallback_model") or "").strip()
    # Compared as litellm sees them: a run tells the two apart by that name.
    # A group brings its own fallbacks
    if not fallback or group_of(config.get("model_name")) is not None or litellm_model_name(fallback) == litellm_model_name(config.get("model_name")):
        return None
    return fallback


def _make_prompt(instruction: Optional[str], transfer_note: Optional[str] = None,
                 structured_note: Optional[str] = None, include_contents: Optional[str] = None,
                 with_profile: bool = False, account_note: Optional[str] = None):
    """Prompt runnable: instruction + optional transfer note + the person's profile (for
    an agent with the profile tools, or whose root agent has them) and memories, which
    the executor read for the run (RunContext.profile, RunContext.memories).

    include_contents="none" shows the model only the current turn, as on ADK."""
    from langchain_core.messages import SystemMessage
    from langchain_core.runnables import RunnableLambda
    from shared.utils.langgraph.tool_adapter import get_run_context

    def build_messages(state, config=None):
        sections = []
        if instruction:
            sections.append(instruction)
        if transfer_note:
            sections.append(transfer_note)
        if structured_note:
            sections.append(structured_note)
        if account_note:
            sections.append(account_note)
        run_context = get_run_context()
        if with_profile and run_context is not None and run_context.profile:
            sections.append(run_context.profile)
        if run_context is not None and run_context.memories:
            sections.append(run_context.memories)
        messages = list(state["messages"])
        if include_contents == "none":
            messages = _current_turn(messages)
        if sections:
            return [SystemMessage(content="\n\n".join(sections))] + messages
        return messages

    return RunnableLambda(build_messages)


def _build_transfer_note(agent_name: str, tree: Dict[str, Dict[str, Any]],
                         children_of: Dict[str, List[str]]) -> Optional[str]:
    """System-prompt transfer instructions, mirroring ADK's wording
    (google/adk/flows/llm_flows/agent_transfer.py) so routing behaves the same:
    the sub-agent list with descriptions, an explicit rule to call the tool
    instead of answering, and a separate back-transfer line for parents."""
    children = children_of.get(agent_name, [])
    parents = [parent for parent, kids in children_of.items() if agent_name in kids]
    if not children and not parents:
        return None

    allowed = sorted(children + parents)
    formatted_names = ", ".join(f"`{name}`" for name in allowed)

    sections = []
    if children:
        agents_info = "\n".join(
            f"\nAgent name: {child}\nAgent description: {tree[child].get('description') or ''}"
            for child in children
        )
        sections.append(f"You have a list of other agents to transfer to:\n{agents_info}")
    sections.append(
        "If you are the best to answer the question according to your description, "
        "you can answer it.\n\n"
        "If another agent is better for answering the question according to its "
        f"description, call `{TRANSFER_TOOL_NAME}` function to transfer the question "
        "to that agent. When transferring, do not generate any text other than the "
        "function call."
    )
    sections.append(f"**NOTE**: the only available agents for `{TRANSFER_TOOL_NAME}` "
                    f"function are {formatted_names}.")
    for parent in parents:
        sections.append(
            "If neither you nor the other agents are best for the question, "
            f"transfer to your parent agent {parent}."
        )
    return "\n\n".join(sections)


def _make_handoff_tool(source_name: str, targets: Dict[str, str],
                       require_run_context: bool = True):
    """The transfer_to_agent tool (ADK-compatible name/args) for one agent node.

    A transfer is checked against the user's roles for the target. Without a run
    context there is no user to check, so it is refused, unless the graph was
    built for LangGraph Studio (require_run_context=False), a developer tool that
    runs with no MATE user.
    """
    from langchain_core.messages import ToolMessage
    from langchain_core.tools import InjectedToolCallId, StructuredTool
    from langgraph.types import Command

    def transfer_to_agent(agent_name: str,
                          tool_call_id: Annotated[str, InjectedToolCallId]) -> Any:
        if agent_name not in targets:
            return f"Unknown agent '{agent_name}'. Available agents: {sorted(targets)}"
        from shared.utils.langgraph.hooks import check_rbac_message
        from shared.utils.langgraph.tool_adapter import get_run_context
        run_context = get_run_context()
        if run_context is not None:
            denied = check_rbac_message(run_context.user_id, agent_name)
            if denied:
                return denied
        elif require_run_context:
            logger.error(f"Transfer from '{source_name}' to '{agent_name}' refused: no run context")
            return "Transfer refused: the user's access to that agent could not be checked."
        return Command(
            goto=agent_name,
            graph=Command.PARENT,
            update={
                "current_agent": agent_name,
                "messages": [ToolMessage(content=f"Transferred to agent '{agent_name}'.",
                                         name=TRANSFER_TOOL_NAME, tool_call_id=tool_call_id)],
            },
        )

    target_lines = "; ".join(f"{name}: {description or 'no description'}"
                             for name, description in sorted(targets.items()))
    return StructuredTool.from_function(
        func=transfer_to_agent,
        name=TRANSFER_TOOL_NAME,
        description=f"Transfer the conversation to another agent. Available agents — {target_lines}",
    )


def _require_llm(config: Dict[str, Any]) -> None:
    agent_type = (config.get("type") or "llm").lower()
    if agent_type != "llm":
        raise UnsupportedAgentTypeError(config["name"], agent_type)


class AgentBuilder:
    """Caches compiled graphs per app name; invalidated by the reload endpoints."""

    def __init__(self, require_run_context: bool = True):
        self._cache: Dict[Tuple[str, str], BuiltAgent] = {}
        # Graphs built for a run's options, the latest used last: an app sends the same
        # few, but anyone with its key can send others. And those with the tools of a
        # person's connected accounts, which are that person's alone
        self._with_options: "OrderedDict[Tuple[str, ...], BuiltAgent]" = OrderedDict()
        # app name -> setup_of()'s measure
        self._setup: Dict[str, Dict[str, Optional[int]]] = {}
        # False only for LangGraph Studio: see _make_handoff_tool
        self._require_run_context = require_run_context

    def invalidate(self, agent_name: str) -> None:
        for cache in (self._cache, self._with_options):
            for key in [k for k in cache if k[0] == agent_name]:
                cache.pop(key, None)
        self._setup.pop(agent_name, None)

    def invalidate_all(self) -> None:
        self._cache.clear()
        self._with_options.clear()
        self._setup.clear()

    async def get(self, app_name: str,
                  client_tools: Optional[List[Dict[str, Any]]] = None,
                  options: Optional[Dict[str, Any]] = None,
                  person: Optional[Person] = None) -> BuiltAgent:
        """person is who the run may act as (person_stamp.py): the graph has the tools of
        the accounts they connected."""
        # Tools the caller declares are part of the graph's identity: two callers
        # offering different tools cannot share one compiled graph.
        from shared.utils.langgraph.client_tools import client_tools_key
        accounts = None
        if person is not None:
            # The graph without accounts says which servers the tree has
            plain = await self.get(app_name, client_tools, options)
            if not plain.account_servers:
                return plain
            accounts = Accounts(person, list(await asyncio.gather(
                *(account_tools.find(person, server) for server in plain.account_servers))))
        if options or accounts:
            key: Tuple[str, ...] = (app_name, client_tools_key(client_tools),
                                    json.dumps(options or {}, sort_keys=True))
            if accounts:
                key += (account_tools.digest(person, accounts.found),)
            built = self._with_options.get(key) or await self._build(
                app_name, client_tools=client_tools, options=options, accounts=accounts)
            self._with_options[key] = built
            self._with_options.move_to_end(key)
            while len(self._with_options) > _OPTIONS_KEPT:
                self._with_options.popitem(last=False)
            return built
        cache_key = (app_name, client_tools_key(client_tools))
        if cache_key in self._cache:
            return self._cache[cache_key]
        built = await self._build(app_name, client_tools=client_tools)
        self._cache[cache_key] = built
        return built

    async def _build(self, app_name: str, use_checkpointer: bool = True,
                     client_tools: Optional[List[Dict[str, Any]]] = None,
                     options: Optional[Dict[str, Any]] = None,
                     accounts: Optional["Accounts"] = None) -> BuiltAgent:
        """use_checkpointer=False builds a graph without persistence — required when
        the graph runs under a host that provides its own (e.g. LangGraph Studio)."""
        root_config = _load_agent_config(app_name)
        if root_config is None:
            raise AgentNotFoundError(f"No enabled agent config found for '{app_name}'")
        # Before the checkpointer: an unsupported agent must not open its database
        _require_llm(root_config)
        checkpointer = await get_checkpointer() if use_checkpointer else None
        return await self.build_for_config(root_config, checkpointer, client_tools=client_tools,
                                           options=options, accounts=accounts)

    async def build_for_config(self, root_config: Dict[str, Any], checkpointer: Any = None,
                               client_tools: Optional[List[Dict[str, Any]]] = None,
                               options: Optional[Dict[str, Any]] = None,
                               accounts: Optional["Accounts"] = None) -> BuiltAgent:
        """Build the tree for a given root config, e.g. a stored version's snapshot.

        Sub-agents are loaded from their current config. The result is not cached.
        `options` are the run's (shared/utils/run_options.py), for every agent of the tree.
        """
        app_name = root_config["name"]
        _require_llm(root_config)
        from shared.utils.langgraph.client_tools import takes_client_tools
        if client_tools and not takes_client_tools(root_config):
            # The proxy refuses them already (server/client_tools.py); this is the runtime's own check
            logger.warning("Client tools for '%s' left out: the agent doesn't take them", app_name)
            client_tools = None

        # Collect the whole tree (children may themselves have children)
        tree: Dict[str, Dict[str, Any]] = {}
        children_of: Dict[str, List[str]] = {}
        self._collect_tree(root_config, tree, children_of)

        guardrail_engines = self._build_guardrail_engines(tree)
        model_names = {name: config.get("model_name") for name, config in tree.items()}
        fallback_models = {name: fallback for name, config in tree.items()
                           if (fallback := _fallback_model(config))}
        from shared.utils.langgraph.group_model import GroupChatModel
        from shared.utils.utils import model_context_of
        group_models = {name: GroupChatModel(group, model_context_of(config),
                                             _generation_config(config, options))
                        for name, config in tree.items()
                        if (group := group_of(config.get("model_name"))) is not None}

        client_tool_names: Set[str] = set()
        if len(tree) == 1:
            graph = await self._build_react_agent(root_config, children_of, checkpointer=checkpointer,
                                                  client_tools=client_tools,
                                                  group_model=group_models.get(app_name),
                                                  client_tool_names=client_tool_names, options=options,
                                                  accounts=accounts)
        else:
            graph = await self._build_multi_agent_graph(app_name, tree, children_of, checkpointer,
                                                        client_tools=client_tools, group_models=group_models,
                                                        client_tool_names=client_tool_names, options=options,
                                                        accounts=accounts)

        logger.info(f"Built LangGraph agent '{app_name}' ({len(tree)} agent(s) in tree)")
        return BuiltAgent(name=app_name, graph=graph, model_name=root_config.get("model_name"),
                          config=root_config, guardrail_engines=guardrail_engines,
                          model_names=model_names, fallback_models=fallback_models,
                          group_models=group_models, client_tool_names=client_tool_names,
                          account_servers=[server for name, config in tree.items() for server in
                                           account_tools.servers_in(config.get("mcp_servers_config"), name)])

    def _collect_tree(self, config: Dict[str, Any], tree: Dict[str, Dict[str, Any]],
                      children_of: Dict[str, List[str]]) -> None:
        name = config["name"]
        if name in tree:
            return
        tree[name] = config
        children = []
        for child_config in _load_child_configs(name):
            child_type = (child_config.get("type") or "llm").lower()
            if child_type != "llm":
                logger.warning(f"Skipping sub-agent '{child_config['name']}' of '{name}': "
                               f"type '{child_type}' is not supported by the langgraph runtime")
                continue
            children.append(child_config["name"])
            self._collect_tree(child_config, tree, children_of)
        children_of[name] = children

    def _build_guardrail_engines(self, tree: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        from shared.utils.langgraph.hooks import build_guardrail_engines
        return build_guardrail_engines(tree)

    def _transfer_targets(self, agent_name: str, tree: Dict[str, Dict[str, Any]],
                          children_of: Dict[str, List[str]]) -> Dict[str, str]:
        """Allowed transfer targets: own sub-agents plus parents within the tree (back-transfer)."""
        targets = {}
        for child in children_of.get(agent_name, []):
            targets[child] = tree[child].get("description") or ""
        for parent, children in children_of.items():
            if agent_name in children:
                targets[parent] = tree[parent].get("description") or ""
        return targets

    async def _build_react_agent(self, config: Dict[str, Any],
                                 children_of: Dict[str, List[str]],
                                 checkpointer: Any = None,
                                 extra_tools: Optional[List[Any]] = None,
                                 transfer_note: Optional[str] = None,
                                 client_tools: Optional[List[Dict[str, Any]]] = None,
                                 group_model: Any = None,
                                 client_tool_names: Optional[Set[str]] = None,
                                 root_config: Optional[Dict[str, Any]] = None,
                                 options: Optional[Dict[str, Any]] = None,
                                 accounts: Optional["Accounts"] = None) -> Any:
        """The agent's react graph. client_tool_names, when given, gets the names of the
        client's tools the agent was given."""
        from langgraph.prebuilt import create_react_agent
        from shared.utils.langgraph.model_factory import create_chat_model
        from shared.utils.utils import model_context_of, resolve_agent_endpoint

        app_name = config["name"]
        planner_config = _json_field(config, "planner_config")
        if planner_config:
            logger.debug(f"Agent '{app_name}': planner_config is not supported by the langgraph runtime; ignoring")

        from shared.utils.model_groups import ModelGroupError, build_refusal
        refusal = await asyncio.to_thread(build_refusal, config)
        if refusal:
            raise ModelGroupError(refusal)
        base_url, api_key = resolve_agent_endpoint(config)
        group = group_of(config.get("model_name"))
        if group is not None and (base_url or api_key):
            raise ValueError(f"{config['model_name']} takes no endpoint or key of the agent's own; "
                             "those belong to one model")
        fallback = _fallback_model(config)
        # Accepted and parsed as on ADK, where input_schema only shapes an agent
        # called through AgentTool, which MATE does not use: no run-time effect.
        if _schema_model(config, "input_schema", "InputModel") is not None:
            logger.debug(f"Agent '{app_name}': input_schema has no effect at run time (as on ADK)")
        output_model = _schema_model(config, "output_schema", "OutputModel")
        include_contents = (config.get("include_contents") or "").strip() or None

        tools = await self._build_tools(config, accounts)
        if output_model is not None:
            tools.append(_make_set_model_response_tool(output_model))
        if extra_tools:
            tools.extend(extra_tools)
        if client_tools:
            from shared.utils.approval_config import parse as parse_approvals
            from shared.utils.langgraph.client_tools import build_client_tools
            from shared.utils.langgraph.hitl import apply_confirmation_wrapping
            reserved = {getattr(t, "name", None) for t in tools}
            # The agent's require_confirmation applies to them too, by the declared name:
            # a call that asks pauses for the answer before the client is handed it
            approvals = parse_approvals(_json_field(config, "tool_config"))
            built = build_client_tools(client_tools, reserved_names={r for r in reserved if r})
            if client_tool_names is not None:
                client_tool_names.update(t.name for t in built)
            tools.extend(apply_confirmation_wrapping(built, approvals.tools, agent_name=app_name,
                                                     rules=approvals.rules))

        structured_note = _STRUCTURED_RESPONSE_NOTE if output_model is not None else None
        # What the run's caller asked the answer to be; an agent's own output_schema stays
        response_format = (options or {}).get("response_format") if output_model is None else None
        provider_format = None
        if response_format:
            schema = (response_format.get("json_schema") or {}).get("schema")
            if not tools and group is None and all(
                    run_options.takes_schema(name) for name in (config.get("model_name"), fallback) if name):
                provider_format = response_format
            elif schema is not None:
                tools.append(_make_response_tool(schema))
                structured_note = run_options.RESPONSE_TOOL_NOTE
            if schema is None:
                structured_note = run_options.JSON_OBJECT_NOTE

        if group is not None:
            model = group_model.for_tools(tools)
        else:
            model = create_chat_model(
                config.get("model_name"),
                generate_content_config=_generation_config(config, options),
                api_key=api_key,
                base_url=base_url,
                context=model_context_of(config),
                response_format=provider_format,
            )
            if fallback:
                # Not the agent's endpoint and key, which belong to its own model: the
                # fallback is usually on another provider's host. Its key is the
                # workspace's or the server's (shared/utils/provider_keys.py).
                from shared.callbacks.model_fallback_callback import PROVIDER_OUTAGE_ERRORS
                model = model.with_fallbacks(
                    [create_chat_model(fallback,
                                       generate_content_config=_generation_config(
                                           {**config, "model_name": fallback}, options),
                                       context=model_context_of(config),
                                       response_format=provider_format)],
                    exceptions_to_handle=PROVIDER_OUTAGE_ERRORS)
        return create_react_agent(
            model,
            tools=tools,
            prompt=_make_prompt(config.get("instruction"), transfer_note,
                                structured_note, include_contents,
                                with_profile=profile_enabled(config.get("tool_config")) or profile_enabled(
                                    (root_config or {}).get("tool_config")),
                                account_note=account_tools.note(
                                    account_tools.servers_in(config.get("mcp_servers_config"), app_name),
                                    accounts.of(app_name) if accounts else None)),
            name=app_name,
            checkpointer=checkpointer,
        )

    async def _build_multi_agent_graph(self, root_name: str, tree: Dict[str, Dict[str, Any]],
                                       children_of: Dict[str, List[str]], checkpointer: Any,
                                       client_tools: Optional[List[Dict[str, Any]]] = None,
                                       group_models: Optional[Dict[str, Any]] = None,
                                       client_tool_names: Optional[Set[str]] = None,
                                       options: Optional[Dict[str, Any]] = None,
                                       accounts: Optional["Accounts"] = None) -> Any:
        from langgraph.graph import END, START, MessagesState, StateGraph

        # total=False: current_agent is routing state set by transfer_to_agent —
        # it must not be a required input field (e.g. in LangGraph Studio's form)
        class MultiAgentState(MessagesState, total=False):
            current_agent: str

        builder = StateGraph(MultiAgentState)

        for agent_name, config in tree.items():
            targets = self._transfer_targets(agent_name, tree, children_of)
            extra_tools = []
            transfer_note = None
            if targets:
                extra_tools.append(_make_handoff_tool(agent_name, targets,
                                                      self._require_run_context))
                transfer_note = _build_transfer_note(agent_name, tree, children_of)
            node_graph = await self._build_react_agent(
                config, children_of, checkpointer=None,
                extra_tools=extra_tools, transfer_note=transfer_note,
                # Only the root may hold the caller's tools; a sub-agent must
                # never end up with more than its parent.
                client_tools=client_tools if agent_name == root_name else None,
                group_model=(group_models or {}).get(agent_name),
                client_tool_names=client_tool_names if agent_name == root_name else None,
                root_config=tree[root_name], options=options, accounts=accounts)
            builder.add_node(agent_name, node_graph)
            builder.add_edge(agent_name, END)

        def route_entry(state) -> str:
            current = state.get("current_agent")
            return current if current in tree else root_name

        builder.add_conditional_edges(START, route_entry, {name: name for name in tree})
        return builder.compile(checkpointer=checkpointer)

    async def _build_tools(self, config: Dict[str, Any], accounts: Optional["Accounts"] = None) -> List[Any]:
        """Assemble tools via the existing ToolFactory, adapted for LangGraph.

        MCP servers are handled by mcp_client (the MCP SDK) instead of
        ADK's MCPToolset, and require_confirmation is stripped so ToolFactory does
        not wrap tools in ADK FunctionTool — the LangGraph HITL wrapper is applied
        here instead.
        """
        from shared.utils.langgraph.mcp_client import create_mcp_tools
        from shared.utils.langgraph.hitl import apply_confirmation_wrapping

        app_name = config.get("name", "unknown")
        own, skills, mcp_config, approvals = self._local_tools(config)
        tools = own + skills
        tools.extend(await create_mcp_tools(mcp_config, agent_name=app_name,
                                            project_id=config.get("project_id")))
        if accounts:
            from shared.utils.langgraph.account_tools import langchain_tools
            tools.extend(langchain_tools(accounts.person, accounts.of(app_name)))
        return apply_confirmation_wrapping(tools, approvals.tools, agent_name=app_name, rules=approvals.rules)

    def _local_tools(self, config: Dict[str, Any]) -> Tuple[List[Any], List[Any], Any, Any]:
        """(the agent's ToolFactory tools, its skill functions, its mcp_servers_config, its
        approval settings), the first two adapted for LangGraph. Blocking."""
        from shared.utils.tools.tool_factory import get_tool_factory
        from shared.utils.langgraph.tool_adapter import adapt_tools

        app_name = config.get("name", "unknown")
        factory_config = dict(config)
        mcp_config = factory_config.pop("mcp_servers_config", None)
        # Subtasks run on ADK and may have the agent's servers
        from shared.utils.tools.subagent_delegation_tool import SUBTASK_MCP_KEY
        factory_config[SUBTASK_MCP_KEY] = mcp_config

        from shared.utils.tools.file_search_tools import add_assigned_stores

        # The stores assigned in the dashboard, as AgentManager adds them on ADK
        tool_config = add_assigned_stores(_json_field(config, "tool_config"), app_name)
        from shared.utils.approval_config import KEY, parse
        approvals = parse({KEY: tool_config.pop(KEY, None)})
        # Skills: functions of our own, since ADK's SkillToolset doesn't run here
        from shared.utils.tools import skill_tools
        skills = skill_tools.load_agent_skills(skill_tools.skill_names({skill_tools.KEY: tool_config.pop(skill_tools.KEY, None)}),
                                               config.get("project_id"), app_name)
        factory_config["tool_config"] = json.dumps(tool_config) if tool_config else None

        own = adapt_tools(get_tool_factory().create_tools(factory_config))
        return own, adapt_tools(skill_tools.langgraph_skill_tools(skills, config)), mcp_config, approvals

    async def setup_of(self, app_name: str) -> Dict[str, Optional[int]]:
        """The estimated tokens of the root agent's own tools, its MCP servers' tools and
        its skill functions (shared/utils/agent_setup.py), for GET /api/agent-setup: the
        tools _build_tools gives it, after the approval wrapping, which leaves out a tool
        that must ask and can't. Not the tools the graph adds (set_model_response,
        transfer_to_agent), as on ADK. A kind is None when one of its MCP servers failed
        or didn't answer. A measure with nothing None is kept until invalidate(). Raises
        AgentNotFoundError."""
        from shared.utils.agent_setup import MCP, SKILLS, TOOLS, TOOLSET_TIMEOUT_SECONDS, langchain_tokens
        from shared.utils.langgraph.hitl import apply_confirmation_wrapping
        from shared.utils.langgraph.mcp_client import tools_by_server

        if app_name in self._setup:
            return dict(self._setup[app_name])
        config = await asyncio.to_thread(_load_agent_config, app_name)
        if config is None:
            raise AgentNotFoundError(f"No enabled agent config found for '{app_name}'")
        # On the event loop, as _build_tools builds them
        own, skills, mcp_config, approvals = self._local_tools(config)
        servers = await tools_by_server(mcp_config, app_name, config.get("project_id"), TOOLSET_TIMEOUT_SECONDS)

        def sent(tools: List[Any]) -> int:
            return langchain_tokens(apply_confirmation_wrapping(tools, approvals.tools, agent_name=app_name,
                                                                rules=approvals.rules))

        found: Dict[str, Optional[int]] = {
            TOOLS: sent(own), SKILLS: sent(skills),
            MCP: None if any(tools is None for tools in servers.values())
            else sum(sent(tools) for tools in servers.values())}
        if None not in found.values():
            self._setup[app_name] = found
        return dict(found)


_agent_builder: Optional[AgentBuilder] = None


def get_agent_builder() -> AgentBuilder:
    global _agent_builder
    if _agent_builder is None:
        _agent_builder = AgentBuilder()
    return _agent_builder

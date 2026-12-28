"""
Tools the CALLER executes, declared per request.

An external coding agent (OpenCode, Continue, Cline) reaching MATE over the
OpenAI-compatible bridge brings its own tools — read, write, edit, bash — that
only it can run. They arrive on RunConfig.custom_metadata and are surfaced here
as ADK long-running tools: the model may call them, the runtime emits the call
and stops instead of executing it, and the caller returns the result as a
function response, which resumes the invocation.

Resolved through a toolset rather than baked into the agent because
BaseToolset.get_tools() is re-evaluated on every LLM step, so a per-request tool
set needs no agent rebuild and no cache invalidation.

The agent's require_confirmation applies to them by the declared name (#555, 3.2),
and the client is handed a call only once it may run:

- the model's event keeps a call in longRunningToolIds only when its rules let it
  run (long_running_ids, applied by ApprovalCapturePlugin.on_event_callback), so
  the client never sees a call that asks or is refused as one to run;
- the tool decides each call when ADK runs it (ClientTool.run_async): refused, the
  agent is told why; asked, the approval card, as the agent's own tools ask;
- once approved, the call is handed to the client in an event of its own: the next
  model step answers with the call itself (take_approved, from the plugin's
  before_model_callback), long-running, and the tool lets it through (_handed).
"""

import asyncio
import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Set

from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.adk.tools.long_running_tool import LongRunningFunctionTool
from google.genai import types

logger = logging.getLogger(__name__)

# Must match server.openai_translate.CLIENT_TOOL_METADATA_KEY.
CLIENT_TOOL_METADATA_KEY = "mate_client_tools"

# The runtime's own function names: adk_request_confirmation, adk_request_credential,
# adk_request_input and the like, and transfer_to_agent. A client tool of such a name
# would let the model make what reads as the runtime's own call: an approval request
# with the tool, arguments and reason it makes up, recorded and shown as a real one.
_RUNTIME_PREFIX = "adk_"
_RUNTIME_NAMES = frozenset({"transfer_to_agent"})


def is_runtime_name(name: Any) -> bool:
    """Whether name is one the runtime uses for its own calls, which no client tool may take."""
    return isinstance(name, str) and (name.lower().startswith(_RUNTIME_PREFIX)
                                      or name.lower() in _RUNTIME_NAMES)

_JSON_TYPE_TO_SCHEMA_TYPE = {
    "string": "STRING",
    "number": "NUMBER",
    "integer": "INTEGER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
    "object": "OBJECT",
    "null": "NULL",
}


def json_schema_to_schema(schema: Any) -> types.Schema:
    """
    JSON Schema as sent by an OpenAI client to the google.genai Schema the model
    declaration needs.

    Unknown keywords are dropped rather than passed through: a Schema that fails
    to construct takes the whole tool declaration with it, and a tool the model
    cannot see at all is worse than one with a loose parameter description.
    """
    if not isinstance(schema, dict):
        return types.Schema(type="OBJECT")

    # anyOf/oneOf carry no type of their own.
    variants = schema.get("anyOf") or schema.get("oneOf")
    if variants and isinstance(variants, list):
        converted = [json_schema_to_schema(v) for v in variants if isinstance(v, dict)]
        if converted:
            return types.Schema(any_of=converted,
                                description=schema.get("description") or None)

    raw_type = schema.get("type")
    nullable = None
    if isinstance(raw_type, list):
        # ["string", "null"] is how many generators spell an optional field.
        non_null = [t for t in raw_type if t != "null"]
        nullable = len(non_null) < len(raw_type) or None
        raw_type = non_null[0] if non_null else "null"
    schema_type = _JSON_TYPE_TO_SCHEMA_TYPE.get(raw_type or "object", "OBJECT")

    kwargs: Dict[str, Any] = {"type": schema_type}
    if schema.get("description"):
        kwargs["description"] = schema["description"]
    if nullable:
        kwargs["nullable"] = True

    enum_values = schema.get("enum")
    if isinstance(enum_values, list) and enum_values:
        # Gemini only accepts string enums; anything else keeps the bare type.
        if all(isinstance(v, str) for v in enum_values):
            kwargs["enum"] = enum_values

    if schema_type == "OBJECT":
        properties = schema.get("properties")
        if isinstance(properties, dict) and properties:
            kwargs["properties"] = {
                key: json_schema_to_schema(value)
                for key, value in properties.items()
                if isinstance(value, dict)
            }
        required = schema.get("required")
        if isinstance(required, list) and required:
            kwargs["required"] = [r for r in required if isinstance(r, str)]
    elif schema_type == "ARRAY":
        items = schema.get("items")
        kwargs["items"] = json_schema_to_schema(items) if isinstance(items, dict) \
            else types.Schema(type="STRING")

    try:
        return types.Schema(**kwargs)
    except Exception as exc:
        logger.warning("Could not build a schema for a client tool parameter (%s); "
                       "falling back to an untyped object", exc)
        return types.Schema(type="OBJECT")


def _client_tool_stub(**kwargs: Any) -> None:
    """
    Body of every client tool.

    Returning None is what makes ADK treat the call as outstanding: it emits the
    function call with the tool's id in longRunningToolIds, declines to
    synthesise a response, and ends the invocation.
    """
    return None


# Calls approved in an invocation, not yet handed to the client, and calls handed to
# it, which the tool lets through without deciding again; by invocation id
_approved: Dict[str, Dict[str, types.FunctionCall]] = {}
_handed: Dict[str, Set[str]] = {}
_lock = threading.Lock()
# Invocations whose own tool names a ClientToolset keeps (own_names)
_OWN_NAMES_KEPT = 256


def take_approved(invocation_id: Optional[str]) -> List[types.FunctionCall]:
    """The calls approved in this invocation and not yet handed out; from now on handed."""
    with _lock:
        calls = list((_approved.pop(invocation_id, None) or {}).values())
        if calls:
            _handed.setdefault(invocation_id, set()).update(c.id for c in calls)
    return calls


def _handed_out(invocation_id: Optional[str], call_id: Optional[str]) -> bool:
    with _lock:
        return call_id in _handed.get(invocation_id, ())


def _take_handed(invocation_id: Optional[str], call_id: Optional[str]) -> bool:
    with _lock:
        handed = _handed.get(invocation_id)
        if not handed or call_id not in handed:
            return False
        handed.discard(call_id)
        if not handed:
            _handed.pop(invocation_id, None)
        return True


def forget_invocation(invocation_id: Optional[str]) -> None:
    """Drop what an invocation left: it ended before handing out or running a call."""
    with _lock:
        _approved.pop(invocation_id, None)
        _handed.pop(invocation_id, None)


class ClientTool(LongRunningFunctionTool):
    """A single caller-executed tool, declared from the caller's JSON Schema. With
    rules (or listed in require_confirmation), each call is decided before the
    client is handed it."""

    def __init__(self, name: str, description: str, parameters: Any,
                 rules: Optional[List[Any]] = None, listed: bool = False, agent_name: str = "") -> None:
        stub = _client_tool_stub
        super().__init__(func=stub)
        # FunctionTool takes its identity from the wrapped function; these tools
        # all share one stub, so name and declaration are set explicitly.
        self.name = name
        self.description = description or f"Tool '{name}' executed by the calling client."
        self._client_parameters = parameters
        self._rules = list(rules or ())
        self._listed = listed
        self._agent_name = agent_name

    @property
    def ruled(self) -> bool:
        return bool(self._rules) or self._listed

    def decision(self, args: Any) -> Any:
        from ..approval_rules import decide
        return decide(self._rules, args, self._listed)

    async def run_async(self, *, args: Dict[str, Any], tool_context: Any) -> Any:
        if not self.ruled:
            return await super().run_async(args=args, tool_context=tool_context)
        from ..approval_rules import ASK, ASK_DETAIL_KEY, REFUSE, ask_detail, ask_hint, refusal, rejection
        invocation_id = getattr(tool_context, "invocation_id", None)
        call_id = getattr(tool_context, "function_call_id", None)
        if _take_handed(invocation_id, call_id):
            return None
        decision = self.decision(args)
        if decision.outcome == REFUSE:
            from ..approval_service import log_refusal
            invocation = getattr(tool_context, "_invocation_context", None)
            session = getattr(invocation, "session", None)
            await asyncio.to_thread(
                log_refusal, agent_name=self._agent_name,
                app_name=getattr(invocation, "app_name", None) or self._agent_name,
                user_id=getattr(invocation, "user_id", None), session_id=getattr(session, "id", None),
                tool_name=self.name, args=args, rule=decision.rule)
            return {"error": refusal(self.name, decision)}
        if decision.outcome == ASK:
            confirmation = tool_context.tool_confirmation
            if not confirmation:
                tool_context.request_confirmation(hint=ask_hint(self.name, decision),
                                                  payload={ASK_DETAIL_KEY: ask_detail(decision)})
                tool_context.actions.skip_summarization = True
                return {"error": "This tool call requires confirmation, please approve or reject."}
            if not confirmation.confirmed:
                return {"error": rejection(self.name)}
            # Approved: the next model step hands it to the client (take_approved)
            with _lock:
                _approved.setdefault(invocation_id, {})[call_id] = types.FunctionCall(
                    id=call_id, name=self.name, args=dict(args or {}))
        return None

    def _get_declaration(self) -> Optional[types.FunctionDeclaration]:
        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters=json_schema_to_schema(self._client_parameters),
        )


class ClientToolset(BaseToolset):
    """
    Surfaces the tools carried on RunConfig.custom_metadata for this request.

    Inert for every other caller: without the metadata key it contributes
    nothing, so attaching it to an agent does not change existing behaviour.
    """

    def __init__(self, reserved_names: Optional[Any] = None, approvals: Any = None,
                 agent_name: str = "", own_toolsets: Optional[Iterable[BaseToolset]] = None) -> None:
        super().__init__()
        # The agent's own tools win a name collision — the operator configured
        # those deliberately, and the agent's instruction may depend on them. A
        # toolset's (MCP, skills) are known only by listing them (own_names): ADK
        # keeps the last tool of a name, so a client tool of the same name would
        # take the agent's calls, and the run resumed after an approval too.
        self._reserved_names = frozenset(reserved_names or ())
        self._own_toolsets = tuple(own_toolsets or ())
        self._own_by_invocation: "OrderedDict[Any, frozenset]" = OrderedDict()
        # The agent's require_confirmation (approval_config.ApprovalConfig), by declared name
        self._approvals = approvals
        self._agent_name = agent_name

    async def get_tools(self, readonly_context: Any = None) -> List[BaseTool]:
        declarations = self._declarations(readonly_context)
        if not declarations:
            return []
        try:
            own = await self.own_names(readonly_context)
        except Exception as e:
            # Fail closed: no client tool may take the name of one the agent may have
            logger.warning("The agent's tools could not be listed; no client tools this time: %s", e)
            return []
        tools: List[BaseTool] = []
        for declaration in declarations:
            name = declaration.get("name")
            if not name or is_runtime_name(name):
                continue
            if name in own:
                logger.warning("Client tool '%s' collides with a tool the agent already "
                               "has; keeping the agent's own tool", name)
                continue
            tools.append(ClientTool(
                name=name,
                description=declaration.get("description") or "",
                parameters=declaration.get("parameters"),
                rules=self._approvals.rules.get(name) if self._approvals else None,
                listed=bool(self._approvals) and name in self._approvals.tools,
                agent_name=self._agent_name,
            ))
        return tools

    def long_running_ids(self, invocation_context: Any, calls: Iterable[types.FunctionCall],
                         marked: Iterable[str]) -> Set[str]:
        """Of the ids a model event marks long-running, those the client may run: a call
        of a client tool with rules stays only when they let it run, or when it is an
        approved call being handed out."""
        declared = {d.get("name") for d in self._declarations(invocation_context)}
        invocation_id = getattr(invocation_context, "invocation_id", None)
        kept = set(marked)
        for call in calls:
            if call.id not in kept or call.name not in declared:
                continue
            tool = self._ruled_tool(call.name)
            if tool is None or _handed_out(invocation_id, call.id):
                continue
            from ..approval_rules import RUN
            if tool.decision(call.args or {}).outcome != RUN:
                kept.discard(call.id)
        return kept

    def has_rules(self, name: Optional[str]) -> bool:
        """Whether the agent's require_confirmation covers this name."""
        return bool(self._approvals) and bool(name) and (
            name in self._approvals.rules or name in self._approvals.tools)

    async def own_names(self, context: Any) -> frozenset:
        """The names of the agent's own tools, its toolsets' included; listed once an
        invocation, as ADK lists the toolsets again on every model call."""
        if not self._own_toolsets:
            return self._reserved_names
        readonly = context if isinstance(context, ReadonlyContext) else ReadonlyContext(context)
        key = readonly.invocation_id
        if key in self._own_by_invocation:
            return self._own_by_invocation[key]
        names = set(self._reserved_names)
        for toolset in self._own_toolsets:
            names.update(t.name for t in await toolset.get_tools(readonly))
        self._own_by_invocation[key] = frozenset(names)
        while len(self._own_by_invocation) > _OWN_NAMES_KEPT:
            self._own_by_invocation.popitem(last=False)
        return self._own_by_invocation[key]

    async def is_client_tool(self, context: Any, name: Optional[str]) -> bool:
        """Whether name is a tool this run's client declared, and not the agent's own.
        False when the agent's toolsets can't be listed: the agent's own approver then
        decides, which is the stricter."""
        if not name or not any(d.get("name") == name for d in self._declarations(context)):
            return False
        try:
            return name not in await self.own_names(context)
        except Exception as e:
            logger.warning("The agent's tools could not be listed; '%s' is decided as its own: %s", name, e)
            return False

    def _ruled_tool(self, name: Optional[str]) -> Optional[ClientTool]:
        """A ClientTool deciding by the agent's rules, for a name they cover; None otherwise."""
        if not self.has_rules(name) or name in self._reserved_names:
            return None
        return ClientTool(name=name, description="", parameters=None,
                          rules=self._approvals.rules.get(name), listed=name in self._approvals.tools,
                          agent_name=self._agent_name)

    async def close(self) -> None:
        return None

    @staticmethod
    def _declarations(readonly_context: Any) -> List[Dict[str, Any]]:
        run_config = getattr(readonly_context, "run_config", None)
        metadata = getattr(run_config, "custom_metadata", None)
        if not isinstance(metadata, dict):
            return []
        declarations = metadata.get(CLIENT_TOOL_METADATA_KEY)
        if not isinstance(declarations, list):
            return []
        return [d for d in declarations if isinstance(d, dict)]

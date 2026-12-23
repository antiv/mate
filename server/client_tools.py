"""
Client tools on /run_sse (#498, 9.2): tools a client such as MATE Workroom, the desktop
app, runs on the person's computer, declared with each run request.

A run request through the proxy may carry

    "client_tools": [{"name": ..., "description": ..., "parameters": <JSON schema>}]

The agent's model is offered them beside the agent's own tools. A call to one pauses the
run: the agent server emits the call (its id is in longRunningToolIds) and stops. The
client runs the tool and posts the result on /run_sse as a function_response part with
the call's id and the tool's name, declaring its tools again, and the run resumes.

prepare_run() is the only way client tools reach the agent server from the proxy:

- it always removes mate_client_tools from the caller's custom_metadata, so a request
  can't hand an agent tools around these checks, and mate_run_options, which the OpenAI
  API checks before it sets it;
- only a root agent whose tool_config has "client_tools": true takes them;
- the declarations and each result have limits;
- a result names a tool the request declares, goes through the agent's input
  guardrails like a message, and is in the audit log by name and outcome, never its
  content.

The OpenAI API (server/openai_routes.py) declares its client's tools itself, for an
agent exposed as a model, and doesn't pass through here.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from server.run_body import run_field
from shared.utils import audit_service
from shared.utils.run_options import METADATA_KEY as RUN_OPTIONS_KEY
from shared.utils.tools.client_toolset import CLIENT_TOOL_METADATA_KEY, is_runtime_name

logger = logging.getLogger(__name__)

# The request field a client declares its tools in
REQUEST_FIELD = "client_tools"
# The agent's tool_config key that allows them
SETTING = "client_tools"
# ADK's answer to an approval card is a function response too, and is not a client tool's
CONFIRMATION = "adk_request_confirmation"

MAX_TOOLS = 64
MAX_TOOL_BYTES = 16 * 1024
MAX_RESULT_BYTES = 256 * 1024
# A function name as Gemini and OpenAI accept it
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")

ACTION_RESULT = "client_tool.result"
# What a function response through the proxy may hold
RESPONSE_FIELDS = {"id", "name", "response"}


class ClientToolsRefused(Exception):
    """A run request the proxy doesn't forward: status and a message for the client."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def checked_declarations(raw: Any) -> List[Dict[str, Any]]:
    """The client's tools as {name, description, parameters}; ClientToolsRefused names
    the first that breaks a limit."""
    if not isinstance(raw, list):
        raise ClientToolsRefused(400, f"{REQUEST_FIELD} must be a list")
    if len(raw) > MAX_TOOLS:
        raise ClientToolsRefused(400, f"At most {MAX_TOOLS} client tools")
    declarations: List[Dict[str, Any]] = []
    for tool in raw:
        if not isinstance(tool, dict):
            raise ClientToolsRefused(400, "A client tool must be an object")
        name = tool.get("name")
        if not isinstance(name, str) or not _NAME.match(name):
            raise ClientToolsRefused(400, "A client tool's name must be 1 to 64 letters, digits, "
                                          "_ . or -, starting with a letter or _")
        if is_runtime_name(name):
            raise ClientToolsRefused(400, f"Client tool {name}: names starting with adk_, and "
                                          "transfer_to_agent, are the runtime's own")
        if any(d["name"] == name for d in declarations):
            raise ClientToolsRefused(400, f"Client tool {name} is declared twice")
        description = tool.get("description") or ""
        parameters = tool.get("parameters") or {"type": "object", "properties": {}}
        if not isinstance(description, str) or not isinstance(parameters, dict):
            raise ClientToolsRefused(400, f"Client tool {name}: description must be text and "
                                          "parameters a JSON schema object")
        declaration = {"name": name, "description": description, "parameters": parameters}
        if _size(declaration) > MAX_TOOL_BYTES:
            raise ClientToolsRefused(400, f"Client tool {name} is larger than "
                                          f"{MAX_TOOL_BYTES // 1024} KB")
        declarations.append(declaration)
    return declarations


def _function_response(part: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(part, dict):
        return None
    response = part.get("function_response") or part.get("functionResponse")
    return response if isinstance(response, dict) else None


def _tool_results(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    The message's function responses other than an approval card's answer, after
    checking every one: it has only id, name and response (FunctionResponse's parts
    would reach the model past the guardrails). An approval card's answer is only
    {"confirmed": true or false}: the runtime resumes a paused call by its id, not its
    name, so anything more could be a tool's result under that name.
    """
    message = run_field(payload, "new_message")
    parts = message.get("parts") if isinstance(message, dict) else None
    results = []
    for response in map(_function_response, parts or []):
        if response is None:
            continue
        if not set(response) <= RESPONSE_FIELDS:
            raise ClientToolsRefused(400, "A function response has only id, name and response")
        if response.get("name") == CONFIRMATION:
            answer = response.get("response")
            if not (isinstance(answer, dict) and set(answer) == {"confirmed"}
                    and isinstance(answer["confirmed"], bool)):
                raise ClientToolsRefused(400, 'An approval\'s answer is {"confirmed": true or false}')
            continue
        results.append(response)
    return results


def a2a_carries_function_response(body: bytes) -> bool:
    """Whether an A2A request holds a data part the runtime would read as a function
    response (its metadata's adk_type): a client tool's result or an approval's answer
    that would get past prepare_run."""
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    stack = [payload]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            metadata = value.get("metadata")
            if isinstance(metadata, dict) and any(
                    isinstance(k, str) and k.endswith("type") and v in ("function_response", "functionResponse")
                    for k, v in metadata.items()):
                return True
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


def agent_allows(app_name: Any) -> bool:
    """Whether the agent takes client tools: a root agent, enabled, with
    "client_tools": true in its tool_config. Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import AgentConfig
    if not isinstance(app_name, str) or not app_name:
        return False
    session = get_database_client().get_session()
    try:
        row = session.query(AgentConfig.tool_config, AgentConfig.parent_agents).filter(
            AgentConfig.name == app_name, AgentConfig.disabled.is_(False)).first()
    finally:
        session.close()
    if row is None:
        return False
    tool_config, parents = row
    try:
        parents = json.loads(parents) if isinstance(parents, str) else parents
        config = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
    except ValueError:
        return False
    return not parents and isinstance(config, dict) and config.get(SETTING) is True


def _guardrail_engine(app_name: str) -> Any:
    from shared.utils.langgraph.hooks import _load_agent_config_row, build_guardrail_engines
    config = _load_agent_config_row(app_name)
    return build_guardrail_engines({app_name: config}).get(app_name) if config else None


def _guarded(engine: Any, app_name: str, response: Dict[str, Any],
             meta: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """The result as the agent gets it after its input guardrails, and the outcome."""
    from shared.utils.langgraph.hooks import check_input_guardrails
    result = response.get("response")
    outcome = "error" if isinstance(result, dict) and "error" in result else "returned"
    if engine is None:
        return response, outcome
    meta = dict(meta)
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    blocked = check_input_guardrails(engine, text, app_name, meta)
    if blocked:
        return {**response, "response": {"error": blocked}}, "blocked"
    if meta.get("redacted_text"):
        return {**response, "response": {"result": meta["redacted_text"]}}, "redacted"
    return response, outcome


def prepare_run(body: bytes, actor: str, request: Any = None) -> bytes:
    """
    The run request to forward to the agent server: without the caller's own
    mate_client_tools and mate_run_options, and with the declared client tools when the
    agent allows them.
    The bytes are returned as they came when there is nothing to change. Blocking: the
    agent's settings and guardrails are read from the database.
    """
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    if not isinstance(payload, dict):
        return body
    changed = False
    for key in ("custom_metadata", "customMetadata"):
        metadata = payload.get(key)
        for internal in (CLIENT_TOOL_METADATA_KEY, RUN_OPTIONS_KEY):
            if isinstance(metadata, dict) and internal in metadata:
                metadata.pop(internal)
                changed = True
    raw = payload.pop(REQUEST_FIELD, None)
    changed = changed or raw is not None
    results = _tool_results(payload)
    if raw is None and not results:
        return json.dumps(payload).encode("utf-8") if changed else body

    app_name = run_field(payload, "app_name")
    if not agent_allows(app_name):
        raise ClientToolsRefused(403, "The agent doesn't take client tools")
    declarations = checked_declarations(raw if raw is not None else [])
    declared = {d["name"] for d in declarations}
    for response in results:
        if response.get("name") not in declared:
            raise ClientToolsRefused(400, "A tool result must name a client tool the request declares")
        if _size(response) > MAX_RESULT_BYTES:
            raise ClientToolsRefused(413, f"A tool result is larger than {MAX_RESULT_BYTES // 1024} KB")

    if results:
        engine = _guardrail_engine(app_name)
        meta = {"session_id": run_field(payload, "session_id"), "user_id": run_field(payload, "user_id")}
        guarded = []
        for response in results:
            checked, outcome = _guarded(engine, app_name, response, meta)
            guarded.append(checked)
            audit_service.log(actor, ACTION_RESULT, audit_service.RESOURCE_AGENT, resource_id=app_name,
                              details={"tool": response.get("name"), "call_id": response.get("id"),
                                       "outcome": outcome, "session_id": meta["session_id"]},
                              request=request)
        _replace_results(payload, results, guarded)

    if declarations:
        keys = [k for k in ("custom_metadata", "customMetadata") if k in payload] or ["custom_metadata"]
        for key in keys:
            metadata = payload.get(key)
            payload[key] = {**(metadata if isinstance(metadata, dict) else {}),
                            CLIENT_TOOL_METADATA_KEY: declarations}
    return json.dumps(payload).encode("utf-8")


def _replace_results(payload: Dict[str, Any], results: List[Dict[str, Any]],
                     guarded: List[Dict[str, Any]]) -> None:
    """Puts the guarded results in the message in place of the client's. The message
    is left under one spelling, so neither runtime reads an unguarded copy."""
    replacement = {id(original): checked for original, checked in zip(results, guarded)}
    message = run_field(payload, "new_message")
    payload.pop("newMessage", None)
    payload["new_message"] = message
    for part in message.get("parts") or []:
        if not isinstance(part, dict):
            continue
        for key in ("function_response", "functionResponse"):
            if id(part.get(key)) in replacement:
                part[key] = replacement[id(part[key])]

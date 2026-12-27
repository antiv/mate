"""
Dynamic Subagent Delegation Tool for MATE agents.

Allows an agent (typically a root agent) to dynamically spawn, execute, and
aggregate ephemeral subagents in parallel in real time (Fan-out / Fan-in pattern).

Subagents:
- Are ephemeral (in-memory execution via ADK Runner; do not clutter DB).
- Can be equipped with specific tools from ToolFactory.
- Support any model in MATE (Gemini, LiteLLM, OpenRouter, Ollama, OpenAI, Anthropic).
- Have strict depth limits (depth=1: subagents cannot spawn more subagents).
- Have timeouts, error isolation, and token usage logging to token_usage_logs.
- Stop at a tool their parent may run only with a person's approval: a subtask has
  nobody to ask. The delegation then asks for the parent, once for every such call of
  it, as any of the parent's own calls is asked: in the chat, or in the approvals
  inbox. The parent's run waits; when approved, the delegation runs exactly those
  calls itself and gives their results as the subtasks' output (_ask_and_finish).
"""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

from google.adk.agents import Agent
from google.adk.artifacts.in_memory_artifact_service import InMemoryArtifactService
from google.adk.runners import Runner
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from pydantic import BaseModel, Field

from shared.callbacks.token_usage_callback import (
    capture_model_name_callback,
    log_token_usage_callback,
)
from shared.utils.approval_service import CONFIRMATION_CALL_NAME, parse_confirmation_call
from shared.utils.model_groups import group_of, leaves_own_servers
from shared.utils.utils import create_model, model_context_of, resolve_agent_endpoint
from ..context_values import context_values as _get_context_values

logger = logging.getLogger(__name__)

# Canonical map of tool aliases to ToolFactory keys
_CANONICAL_TOOL_MAP: Dict[str, str] = {
    "google_search": "google_search",
    "search": "google_search",
    "web_search": "google_search",
    "browser": "browser",
    "web_browser": "browser",
    "playwright": "browser",
    "code_executor": "code_executor",
    "python": "code_executor",
    "code": "code_executor",
    "bash": "code_executor",
    "terminal": "code_executor",
    "file_search": "file_search",
    "files": "file_search",
    "rag": "file_search",
    "memory_blocks": "memory_blocks",
    "memory": "memory_blocks",
    "image_tools": "image_tools",
    "image": "image_tools",
    "generate_image": "image_tools",
    "image_editing": "image_editing",
    "edit_image": "image_editing",
    "google_drive": "google_drive",
    "drive": "google_drive",
    "google_calendar": "google_calendar",
    "calendar": "google_calendar",
    "cv_tools": "cv_tools",
    "custom_functions": "custom_functions",
    "supabase_storage": "supabase_storage",
    "user_profile": "user_profile",
    "image_data_extraction": "image_data_extraction",
    "shop": "shop",
    "mcp": "mcp",
}

# Tools that subagents are strictly forbidden from having (prevent recursion / fork bomb)
_FORBIDDEN_SUBAGENT_TOOLS = frozenset({"subagent_delegation", "delegate_subtasks"})

DEFAULT_MAX_SUBAGENTS = 5
DEFAULT_TIMEOUT_SECONDS = 60.0

DELEGATION_TOOL_NAME = "delegate_subtasks"
# In the confirmation's payload: the calls the subtasks stopped at, which an approval runs
DELEGATED_KEY = "mateDelegated"
# The parent's session state keeps the finished subtasks' results while the run waits
_STATE_PREFIX = "mate_delegation:"


class SubtaskSpec(BaseModel):
    """Specification for a dynamic subagent task."""

    name: str = Field(
        ...,
        description="Short alphanumeric identifier for the subtask (e.g. 'research_competitor_a', 'pricing_analysis').",
    )
    instruction: str = Field(
        ...,
        description="Detailed prompt, instructions, and target deliverables for this subagent to execute.",
    )
    role: str = Field(
        default="",
        description="Role or persona of the subagent (e.g. 'Market Research Analyst', 'Python Data Specialist').",
    )
    tools: List[str] = Field(
        default_factory=list,
        description=(
            "Tool names to equip this subagent with, drawn from the tools you "
            "already have. Anything you do not hold yourself is ignored. "
            "Examples: ['google_search', 'browser', 'file_search', 'memory_blocks']."
        ),
    )
    model: Optional[str] = Field(
        default=None,
        description=(
            "Optional model override for this subtask (e.g. 'gemini-3.5-flash-lite', "
            "'openrouter/deepseek/deepseek-chat', 'ollama_chat/llama3.2', 'openai/gpt-4o-mini'). "
            "If omitted, uses configured default or parent model."
        ),
    )


def _parent_effective_tools(
    parent_tool_config: Dict[str, Any],
    parent_name: Optional[str],
) -> Set[str]:
    """
    The tool families the parent actually ends up holding.

    A subagent must never exceed its parent. It is not a row in `agents_config`,
    so it carries no RBAC of its own, has no widget key of its own, and nothing
    else downstream constrains what it is handed — the parent's set is the only
    boundary there is.

    This is the parent's *effective* set, not merely its configured one. The
    code_executor refusal for widget-exposed agents is applied here by calling
    the factory's own check rather than restating it, so the two cannot drift.
    The parent is the surface an anonymous visitor can actually reach, so its
    exposure is the child's exposure.
    """
    families = {name for name, value in parent_tool_config.items() if value is not None}

    if "code_executor" in families and parent_name:
        from .tool_factory import ToolFactory
        if ToolFactory._agent_has_widget_key(parent_name) or ToolFactory._agent_in_client_app(parent_name):
            families.discard("code_executor")

    return families


# On LangGraph, the parent's mcp_servers_config: its own servers aren't ToolFactory's there
SUBTASK_MCP_KEY = "subtask_mcp_servers_config"


def _mcp_servers_of(parent_config: Optional[Dict[str, Any]]) -> Any:
    parent = parent_config or {}
    return parent.get("mcp_servers_config") or parent.get(SUBTASK_MCP_KEY)


def _build_subagent_tools(
    requested_tool_names: List[str],
    parent_config: Dict[str, Any],
    tool_context: Optional[ToolContext] = None,
) -> Tuple[List[Any], List[str]]:
    """
    Construct tools for a subagent using ToolFactory.
    Strips forbidden delegation tools and inherits parent tool settings if present.
    """
    from .tool_factory import ToolFactory

    tool_factory = ToolFactory()

    # Parse parent tool_config
    parent_tool_config: Dict[str, Any] = {}
    if parent_config and parent_config.get("tool_config"):
        ptc = parent_config.get("tool_config")
        if isinstance(ptc, str):
            try:
                parent_tool_config = json.loads(ptc)
            except Exception:
                parent_tool_config = {}
        elif isinstance(ptc, dict):
            parent_tool_config = ptc

    parent_name = parent_config.get("name") if parent_config else None
    parent_effective = _parent_effective_tools(parent_tool_config, parent_name)

    sub_tool_config: Dict[str, Any] = {}
    has_mcp = False
    assigned_tool_names: List[str] = []

    for raw_name in requested_tool_names:
        if not raw_name or not isinstance(raw_name, str):
            continue
        canon = _CANONICAL_TOOL_MAP.get(raw_name.strip().lower(), raw_name.strip().lower())

        # Fork bomb prevention: subagents CANNOT delegate
        if canon in _FORBIDDEN_SUBAGENT_TOOLS:
            logger.warning(f"Subagent requested forbidden delegation tool '{canon}' — stripped.")
            continue

        if canon == "mcp":
            # Bound to the parent's servers, so a parent with none grants none.
            if not _mcp_servers_of(parent_config):
                logger.warning(
                    "Subagent requested MCP tools but parent '%s' has no MCP servers "
                    "configured — stripped.", parent_name)
                continue
            has_mcp = True
            assigned_tool_names.append("mcp")
            continue

        # A subagent may only be equipped with what its parent already holds.
        # Granting anything else would let an orchestrator's prompt — including
        # one an anonymous visitor injected — hand a child tools its parent was
        # never trusted with, code_executor above all.
        if canon not in parent_effective:
            logger.warning(
                "Subagent requested tool '%s', which parent '%s' does not hold — stripped.",
                canon, parent_name)
            continue

        # Inherit the parent's own settings for it (catalog, memory blocks, timeout).
        sub_tool_config[canon] = parent_tool_config[canon]
        assigned_tool_names.append(canon)

    # A tool the parent may only run with a person's approval needs it in the
    # child too; the list is not a tool family, so the loop above never copies it.
    if parent_tool_config.get("require_confirmation"):
        sub_tool_config["require_confirmation"] = parent_tool_config["require_confirmation"]

    subagent_config = {
        "name": f"subagent_{uuid.uuid4().hex[:6]}",
        "project_id": parent_config.get("project_id") if parent_config else None,
        "tool_config": json.dumps(sub_tool_config) if sub_tool_config else None,
        "mcp_servers_config": _mcp_servers_of(parent_config) if has_mcp else None,
    }

    raw_tools = tool_factory.create_tools(subagent_config)

    # Redundant safety filter
    safe_tools = []
    for t in raw_tools:
        t_name = getattr(t, "__name__", getattr(t, "name", str(t)))
        if t_name not in _FORBIDDEN_SUBAGENT_TOOLS:
            safe_tools.append(t)

    return safe_tools, assigned_tool_names


def _resolve_subagent_model(
    task_model: Optional[str],
    default_model: Optional[str],
    parent_config: Dict[str, Any],
) -> Tuple[Any, str]:
    """
    Resolve model instance and effective model name for a subagent.
    Supports Gemini, OpenRouter, Ollama, OpenAI, Anthropic, DeepSeek, etc.
    """
    model_name = (
        (task_model and task_model.strip())
        or (default_model and default_model.strip())
        or parent_config.get("model_name")
        or os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    )

    base_url = None
    api_key = None

    # The parent's group may keep its data on our own servers; the model a subtask is
    # given must not take it elsewhere
    refusal = leaves_own_servers((parent_config or {}).get("model_name"), model_name)
    if refusal:
        raise ValueError(refusal)

    # A subagent on the parent's model reaches it the way the parent does. Through
    # resolve_agent_endpoint, as the parent itself: it resolves ${VAR} and, with a
    # base URL but no key, sends a placeholder, so LiteLLM never falls back to the
    # provider's env key and sends it to the host base_url names.
    if parent_config and model_name == (parent_config.get("model_name") or "").strip():
        base_url, api_key = resolve_agent_endpoint(parent_config)

    # A subagent works for its parent, so its model is built in the parent's context
    model = create_model(model_name=model_name, api_key=api_key, base_url=base_url,
                         context=model_context_of(parent_config or {}))
    return model, model_name


class _ParentFiles(InMemoryArtifactService):
    """A subtask's files: those of the conversation it works for, through the parent's context."""

    def __init__(self, tool_context: Any) -> None:
        super().__init__()
        self._parent = tool_context

    async def save_artifact(self, *, filename: str, artifact: types.Part, **_: Any) -> int:
        return await self._parent.save_artifact(filename, artifact)

    async def load_artifact(self, *, filename: str, version: Optional[int] = None, **_: Any) -> Optional[types.Part]:
        return await self._parent.load_artifact(filename, version)

    async def list_artifact_keys(self, **_: Any) -> List[str]:
        return await self._parent.list_artifacts()


async def _run_single_subagent(
    task: SubtaskSpec,
    parent_app_name: str,
    parent_user_id: str,
    parent_session_id: str,
    parent_config: Dict[str, Any],
    default_model: Optional[str],
    timeout_seconds: float,
    tool_context: Optional[ToolContext],
) -> Dict[str, Any]:
    """Execute a single ephemeral subagent asynchronously with isolated memory and timeout."""
    subagent_id = uuid.uuid4().hex[:6]
    clean_task_name = task.name.strip() or "subtask"
    # The child's name has no row; the tools it holds act for its parent. Each
    # subtask runs in a task of its own (asyncio.gather), so this stays in it.
    from shared.utils.agent_config_identity import DELEGATING_AGENT
    DELEGATING_AGENT.set((parent_config or {}).get("name") or parent_app_name)
    subagent_name = f"{parent_app_name}_{clean_task_name}_{subagent_id}"
    sub_session_id = f"{parent_session_id}_{clean_task_name}_{subagent_id}"

    # Build tools
    subagent_tools, assigned_tool_names = _build_subagent_tools(
        task.tools, parent_config, tool_context
    )

    # Resolve model
    try:
        model_instance, effective_model_name = _resolve_subagent_model(
            task.model, default_model, parent_config
        )
    except Exception as e:
        logger.error(f"Failed to create model for subagent '{clean_task_name}': {e}")
        return {
            "status": "error",
            "task_name": clean_task_name,
            "role": task.role,
            "model": task.model or default_model or "unknown",
            "tools_assigned": assigned_tool_names,
            "output": None,
            "error": f"Failed to initialize model: {str(e)}",
        }

    # Format instruction with strict anti-looping rules
    role_prefix = f"You are a specialized subagent with role: {task.role}.\n\n" if task.role else ""
    full_instruction = (
        f"{role_prefix}"
        f"Your goal is to solve the following task efficiently using your available tools:\n"
        f"{task.instruction}\n\n"
        "STRICT GUIDELINES:\n"
        "1. Perform at most 1 to 2 focused tool calls or searches to gather relevant data.\n"
        "2. Once you have initial results, immediately synthesize them into a concise, factual response.\n"
        "3. DO NOT loop endlessly, retry repeatedly, or invent nonexistent URLs.\n"
        "4. If a website or tool produces an error, do not retry more than once — proceed directly with your best summary.\n"
    )

    tool_steps = 0
    MAX_TOOL_CALL_STEPS = 3

    def _limit_subagent_tool_steps(tool, args, tool_context):
        nonlocal tool_steps
        tool_steps += 1
        if tool_steps > MAX_TOOL_CALL_STEPS:
            logger.info(
                f"Subagent '{clean_task_name}' reached tool call limit ({MAX_TOOL_CALL_STEPS}). Instructing model to synthesize final answer."
            )
            return {
                "status": "limit_reached",
                "message": (
                    "Tool call limit reached. You have gathered sufficient data. "
                    "Do not call any more tools. Please provide your final response and summary now based on what you have learned so far."
                ),
            }
        return None

    from shared.callbacks.model_fallback_callback import group_fallback_callback
    # The child has no agents_config row, and guardrails are looked up by agent
    # name, so it would run with none. It is bound to its parent's instead.
    from shared.callbacks.guardrail_callback import (
        guardrail_after_model_callback, guardrail_before_model_callback)
    guardrail_owner = parent_config.get("name") if parent_config else None

    def _before_model(callback_context, llm_request):
        capture_model_name_callback(callback_context, llm_request)
        return guardrail_before_model_callback(callback_context, llm_request,
                                               guardrail_agent=guardrail_owner)

    def _after_model(callback_context, llm_response):
        guarded = guardrail_after_model_callback(callback_context, llm_response,
                                                 guardrail_agent=guardrail_owner)
        if guarded is not None:
            log_token_usage_callback(callback_context, guarded)
            return guarded
        return log_token_usage_callback(callback_context, llm_response)

    subagent = Agent(
        name=subagent_name,
        model=model_instance,
        description=task.role or clean_task_name,
        instruction=full_instruction,
        tools=subagent_tools,
        before_model_callback=_before_model,
        after_model_callback=_after_model,
        before_tool_callback=_limit_subagent_tool_steps,
        # The next models of its group, as for any agent on one
        on_model_error_callback=group_fallback_callback if group_of(effective_model_name) is not None else None,
    )

    session_service = InMemorySessionService()
    await session_service.create_session(
        app_name=subagent.name,
        user_id=parent_user_id,
        session_id=sub_session_id,
    )

    runner = Runner(
        app_name=subagent.name,
        agent=subagent,
        session_service=session_service,
        artifact_service=_ParentFiles(tool_context) if tool_context else InMemoryArtifactService(),
    )

    new_message = types.Content(
        role="user",
        parts=[types.Part.from_text(text=task.instruction)],
    )

    asked: List[Dict[str, Any]] = []

    async def _execute_loop() -> str:
        final_text = ""
        fallback_text = ""

        async for event in runner.run_async(
            user_id=parent_user_id,
            session_id=sub_session_id,
            new_message=new_message,
        ):
            if event.content and event.content.parts:
                # A tool it holds only with a person's approval: the run stops there, and
                # nobody can answer it (approval_needed below)
                for call in event.get_function_calls() or []:
                    if call.name == CONFIRMATION_CALL_NAME:
                        found = parse_confirmation_call(call.id, call.args)
                        if found:
                            asked.append(found)
                has_tool = bool(event.get_function_calls() or event.get_function_responses())
                if has_tool:
                    continue

                text_parts = [
                    p.text for p in event.content.parts if hasattr(p, "text") and p.text
                ]
                if text_parts:
                    chunk = "".join(text_parts).strip()
                    if event.is_final_response():
                        final_text = chunk
                    elif not fallback_text:
                        fallback_text = chunk

        return final_text or fallback_text

    try:
        response_text = await asyncio.wait_for(_execute_loop(), timeout=timeout_seconds)
        if asked:
            return _approval_needed(clean_task_name, task.role, effective_model_name, assigned_tool_names, asked)
        return {
            "status": "success",
            "task_name": clean_task_name,
            "role": task.role,
            "model": effective_model_name,
            "tools_assigned": assigned_tool_names,
            "output": response_text,
            "error": None,
        }
    except asyncio.TimeoutError:
        logger.warning(
            f"Subagent '{clean_task_name}' timed out after {timeout_seconds} seconds."
        )
        return {
            "status": "timeout",
            "task_name": clean_task_name,
            "role": task.role,
            "model": effective_model_name,
            "tools_assigned": assigned_tool_names,
            "output": None,
            "error": f"Subagent execution timed out after {timeout_seconds}s.",
        }
    except Exception as exc:
        logger.error(f"Error in subagent '{clean_task_name}': {exc}", exc_info=True)
        return {
            "status": "error",
            "task_name": clean_task_name,
            "role": task.role,
            "model": effective_model_name,
            "tools_assigned": assigned_tool_names,
            "output": None,
            "error": str(exc),
        }


def _approval_needed(task_name: str, role: Optional[str], model: str, tools: List[str],
                     asked: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The result of a subtask that stopped at a tool needing a person's approval. A
    subtask has nobody to ask: the delegation asks for the parent (_pending_calls), and
    replaces this with the outcome. It reaches the parent as is only when there is no
    tool context to ask through."""
    names = ", ".join(dict.fromkeys(a["tool_name"] for a in asked))
    return {
        "status": "approval_needed",
        "task_name": task_name,
        "role": role,
        "model": model,
        "tools_assigned": tools,
        "output": None,
        "error": (f"The subtask stopped before running {names}: it needs a person's approval, "
                  "which could not be asked for, so nothing was run."),
        "needs_approval": [{"tool": a["tool_name"], "arguments": a["tool_args"]} for a in asked],
    }


def _is_adk_context(tool_context: Any) -> bool:
    """ADK's ToolContext, which can ask for a confirmation; the LangGraph runtime's
    stand-in pauses through hitl.wait_for_decision instead."""
    from google.adk.tools.tool_context import ToolContext as AdkToolContext
    return isinstance(tool_context, AdkToolContext)


def _state_key(tool_context: Any, tasks: Any) -> str:
    """Where this delegation's results wait: the model's id of the call (both runtimes
    give it to the tool), with what it was asked to do, since some models give two
    calls one id."""
    call_id = getattr(tool_context, "function_call_id", None) or ""
    asked = json.dumps([call_id, tasks], sort_keys=True, default=str)
    return f"{_STATE_PREFIX}{hashlib.sha256(asked.encode('utf-8')).hexdigest()[:32]}"


_SEAL_KEY: Optional[bytes] = None


def _seal_key() -> bytes:
    """MATE_SECRET_KEY's, so a sealed entry outlives a restart; without one, this
    process's own, and a restart drops what was waiting (it is then asked again)."""
    global _SEAL_KEY
    if _SEAL_KEY is None:
        secret = os.getenv("MATE_SECRET_KEY", "").strip()
        _SEAL_KEY = (hashlib.sha256(f"mate-delegation:{secret}".encode("utf-8")).digest()
                     if secret else secrets.token_bytes(32))
    return _SEAL_KEY


def _seal(key: str, entry: Dict[str, Any]) -> str:
    body = json.dumps([key, entry], sort_keys=True, default=str)
    return hmac.new(_seal_key(), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _keep(tool_context: Any, key: str, entry: Dict[str, Any]) -> None:
    """Keep the entry in the session state, sealed: the session's user can write the
    state (PATCH, or state_delta on a run), and an entry they wrote is not read."""
    tool_context.state[key] = {**entry, "seal": _seal(key, entry)}


def _cached(tool_context: Any, key: str) -> Dict[str, Any]:
    """The entry _keep sealed under key, or {} when there is none or its seal is not ours."""
    state = getattr(tool_context, "state", None)
    value = state.get(key) if state is not None else None
    if not isinstance(value, dict):
        return {}
    entry = {k: v for k, v in value.items() if k != "seal"}
    if not hmac.compare_digest(str(value.get("seal") or ""), _seal(key, entry)):
        logger.warning("Delegation state %s is not one this server kept; it is not read", key)
        return {}
    return entry


def _pending_calls(results: List[Dict[str, Any]], tasks: List[SubtaskSpec]) -> List[Dict[str, Any]]:
    """The calls the subtasks stopped at, each with the tools its subtask asked for."""
    asked_for = {task.name.strip() or "subtask": list(task.tools) for task in tasks}
    return [{"task": r["task_name"], "tools": asked_for.get(r["task_name"], []),
             "tool": call["tool"], "arguments": call["arguments"]}
            for r in results if r.get("status") == "approval_needed"
            for call in r.get("needs_approval") or []]


def _hint(calls: List[Dict[str, Any]], parent_config: Optional[Dict[str, Any]] = None) -> str:
    """Which subtasks ask, and the reason of any rule of the parent's require_confirmation
    that made a call ask (the subtasks have the parent's); the card and the inbox show
    the calls themselves. The reasons are worked out here, not read from the subtask's
    events."""
    tasks = ", ".join(f"'{task}'" for task in dict.fromkeys(c["task"] for c in calls))
    if len(calls) == 1:
        text = f"Subtask {tasks} wants to run this. It runs only if you approve."
    else:
        text = f"Subtasks {tasks} want to run these {len(calls)} calls. They run only if you approve, all or none."
    from ..approval_config import parse
    from ..approval_rules import ask_hint, decide
    approvals = parse((parent_config or {}).get("tool_config"))
    reasons = []
    for call in calls:
        rules = approvals.rules.get(call.get("tool"))
        if rules and isinstance(call.get("arguments"), dict):
            decision = decide(rules, call["arguments"], listed=call.get("tool") in approvals.tools)
            if decision.rule is not None:
                reasons.append(ask_hint(call["tool"], decision))
    return " ".join([text, *dict.fromkeys(reasons)])[:2000]


def _asked_calls(tool_context: Any) -> Optional[List[Dict[str, Any]]]:
    """The calls the delegation's own confirmation named, read from the request the
    agent made, not from the session state, which the session's user can write. None
    when the confirmation answered is not the delegation's: ADK's own, when
    delegate_subtasks is itself in require_confirmation."""
    for event in reversed(tool_context.session.events or []):
        if event.author == "user":
            continue
        for call in event.get_function_calls() or []:
            args = call.args if isinstance(call.args, dict) else {}
            original = args.get("originalFunctionCall") or {}
            if call.name != CONFIRMATION_CALL_NAME or original.get("id") != tool_context.function_call_id:
                continue
            payload = (args.get("toolConfirmation") or {}).get("payload") or {}
            calls = payload.get(DELEGATED_KEY) if isinstance(payload, dict) else None
            return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else None
    return None


def _call_context(tool_context: Any) -> Tuple[Any, Optional[Any]]:
    """The context an approved call runs with, and its actions when they are its own.
    On ADK a context of its own, with a call id of its own: what the call asks for
    (a confirmation, a credential) must not attach to the delegation's call."""
    if not _is_adk_context(tool_context):
        return tool_context, None
    from google.adk.events.event_actions import EventActions
    actions = EventActions()
    return ToolContext(tool_context._invocation_context, event_actions=actions,
                       function_call_id=f"mate-delegated-{uuid.uuid4().hex}"), actions


async def _run_call(found: Any, call: Dict[str, Any], tool_context: Any) -> Any:
    """Run one approved call, told not to ask again; what it writes reaches the parent's
    context, a call that asks for more is refused."""
    from .confirmation import UNASKED_RUN
    context, actions = _call_context(tool_context)
    found._require_confirmation = False
    # A tool its rules decide (confirmation._ruled) is run as it was before them
    run = getattr(found, UNASKED_RUN, None) or found.run_async
    try:
        result = await run(args=dict(call.get("arguments") or {}), tool_context=context)
    except Exception as e:
        logger.warning("Approved call %s of a subtask failed: %s", call.get("tool"), e)
        return {"error": f"{call.get('tool')} failed: {e}"}
    if actions is None:
        return result
    if actions.requested_tool_confirmations or actions.requested_auth_configs:
        return {"error": f"{call.get('tool')} asked for another confirmation or a credential, which "
                         "a delegated call can't ask for, so its outcome is unknown. Run it yourself."}
    tool_context.actions.state_delta.update(actions.state_delta)
    tool_context.actions.artifact_delta.update(actions.artifact_delta)
    return result


async def _run_approved(calls: List[Dict[str, Any]], parent_config: Dict[str, Any],
                        tool_context: Any) -> List[Any]:
    """Run one subtask's approved calls with the tools it held: built as the subtask's
    were, from what the parent holds, and closed afterwards."""
    from google.adk.tools.base_tool import BaseTool
    from google.adk.tools.base_toolset import BaseToolset
    from shared.utils.agent_config_identity import DELEGATING_AGENT
    from .account_toolset import AccountToolset

    tools, _ = _build_subagent_tools(calls[0].get("tools") or [], parent_config, tool_context)
    token = DELEGATING_AGENT.set((parent_config or {}).get("name"))
    try:
        listed: List[Any] = []
        for tool in tools:
            # The context says whose accounts a toolset of them opens (account_toolset)
            listed += await tool.get_tools(tool_context) if isinstance(tool, AccountToolset) else (
                await tool.get_tools() if isinstance(tool, BaseToolset) else [tool])
        results = []
        for call in calls:
            found = next((t for t in listed if isinstance(t, BaseTool) and t.name == call.get("tool")), None)
            results.append(await _run_call(found, call, tool_context) if found else
                           {"error": f"{call.get('tool')} is not among the tools the subtask held, so it was not run."})
        return results
    finally:
        DELEGATING_AGENT.reset(token)
        for tool in tools:
            if isinstance(tool, BaseToolset):
                try:
                    await tool.close()
                except Exception as e:
                    logger.warning("Closing a toolset of a delegated call failed: %s", e)


def _summary(results: Dict[str, Dict[str, Any]], total: Optional[int] = None) -> Dict[str, Any]:
    """total: how many subtasks ran, when two of them had one name."""
    total = total or len(results)
    completed = sum(1 for r in results.values() if r.get("status") == "success")
    rejected = sum(1 for r in results.values() if r.get("status") == "rejected")
    logger.info("Delegation completed %s subtasks: %s succeeded, %s rejected, %s failed",
                total, completed, rejected, total - completed - rejected)
    summary = {
        "status": "success",
        "total_tasks": total,
        "completed_tasks": completed,
        "failed_tasks": total - completed - rejected,
        "results": results,
    }
    if rejected:
        summary["rejected_tasks"] = rejected
    return summary


class SubagentDelegator:
    """Manages subtask delegation and concurrency controls."""

    def __init__(self, parent_config: Dict[str, Any], options: Dict[str, Any]):
        self.parent_config = parent_config or {}
        self.options = options or {}
        self.max_subagents = int(self.options.get("max_subagents", DEFAULT_MAX_SUBAGENTS))
        self.timeout_seconds = min(
            float(self.options.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)), 90.0
        )
        self.default_model = self.options.get("default_model")

    async def delegate_subtasks(
        self,
        tasks: List[SubtaskSpec],
        tool_context: ToolContext = None,
    ) -> Dict[str, Any]:
        """
        Delegate complex, parallel, or specialized subtasks to ephemeral runtime subagents.

        ALWAYS invoke this tool whenever the user asks to research multiple topics or sources in parallel,
        explicitly requests the use of multiple subagents or assistants, or when a complex query can be
        divided into specialized subtasks (e.g. researching different locations, price categories, or sources).
        Each subagent runs concurrently in an isolated context with only the specific tools it requires, and
        returns its distilled findings for you to synthesize.

        Args:
            tasks: List of subtasks to execute concurrently. Each subtask specifies:
                - name: Unique identifier for the subtask (e.g. 'research_competitor_a', 'pricing_analysis')
                - role: Role or persona of the subagent (e.g. 'Market Research Analyst', 'Python Data Specialist')
                - instruction: Clear, specific, detailed instruction and prompt for the subagent to execute
                - tools: List of tool names the subagent needs (e.g. ['google_search', 'browser', 'code_executor', 'file_search', 'memory_blocks', 'image_tools'])
                - model: Optional model override (e.g. 'gemini-3.5-flash-lite', 'openrouter/deepseek/deepseek-chat', 'ollama_chat/llama3.2'). If omitted, uses default/parent model.

        Returns:
            Dictionary containing the execution status and the aggregated results from all subagents.
        """
        # Parse / normalize tasks argument if passed as string or dicts
        raw_tasks = tasks
        if isinstance(raw_tasks, str):
            try:
                raw_tasks = json.loads(raw_tasks)
            except Exception as e:
                return {
                    "status": "error",
                    "error_message": f"Failed to parse tasks argument: {e}",
                    "results": {},
                }

        if isinstance(raw_tasks, dict):
            raw_tasks = [raw_tasks]

        if not raw_tasks or not isinstance(raw_tasks, list):
            return {
                "status": "error",
                "error_message": "No valid subtasks provided. Expected a non-empty list of task objects.",
                "results": {},
            }

        # Convert elements to SubtaskSpec if needed
        validated_tasks: List[SubtaskSpec] = []
        for item in raw_tasks:
            try:
                if isinstance(item, SubtaskSpec):
                    validated_tasks.append(item)
                elif isinstance(item, dict):
                    validated_tasks.append(SubtaskSpec(**item))
                else:
                    logger.warning(f"Unsupported task item type: {type(item)}")
            except Exception as val_err:
                logger.warning(f"Invalid subtask item {item}: {val_err}")

        if not validated_tasks:
            return {
                "status": "error",
                "error_message": "All provided task specifications were invalid.",
                "results": {},
            }

        # Enforce max subagents cap
        if len(validated_tasks) > self.max_subagents:
            logger.warning(
                f"Requested {len(validated_tasks)} subtasks, capping to max_subagents={self.max_subagents}"
            )
            validated_tasks = validated_tasks[: self.max_subagents]

        app_name, user_id, session_id = _get_context_values(tool_context)

        logger.info(
            f"Agent '{app_name}' delegating {len(validated_tasks)} subtasks in parallel (user={user_id}, session={session_id})"
        )
        print(f"\n🚀 [SUBAGENT DELEGATION] Agent '{app_name}' delegating {len(validated_tasks)} subtasks:")
        for t in validated_tasks:
            print(f"   ↳ Subagent '{t.name}' | Role: '{t.role or 'General'}' | Tools: {t.tools} | Model: {t.model or self.default_model or 'inherited'}")

        key = _state_key(tool_context, raw_tasks)
        cached = _cached(tool_context, key)
        asked = (_asked_calls(tool_context) if _is_adk_context(tool_context)
                 and tool_context.tool_confirmation is not None else None)
        if asked is not None:
            # Resumed with the decision: only the calls the person was shown can run
            return await self._finish(cached, asked, tool_context.tool_confirmation.confirmed, tool_context, key)
        if not _is_adk_context(tool_context) and cached.get("pending"):
            # The LangGraph runtime re-runs a paused tool from its start: the subtasks ran already
            return await self._ask_and_finish(cached, tool_context, key)

        # Run all subtasks concurrently
        subtask_futures = [
            _run_single_subagent(
                task=task,
                parent_app_name=app_name,
                parent_user_id=user_id,
                parent_session_id=session_id,
                parent_config=self.parent_config,
                default_model=self.default_model,
                timeout_seconds=self.timeout_seconds,
                tool_context=tool_context,
            )
            for task in validated_tasks
        ]

        results = await asyncio.gather(*subtask_futures, return_exceptions=False)
        results_map = {r["task_name"]: r for r in results}
        pending = _pending_calls(results, validated_tasks)
        if not pending or tool_context is None:
            return _summary(results_map, len(validated_tasks))
        # Kept while the run waits. On ADK what may run is taken from the request itself;
        # the nonce tells this wait from an earlier one of the same call (LangGraph)
        entry = {"results": results_map, "pending": pending, "total": len(validated_tasks),
                 "nonce": uuid.uuid4().hex}
        _keep(tool_context, key, entry)
        return await self._ask_and_finish(entry, tool_context, key)

    async def _ask_and_finish(self, entry: Dict[str, Any], tool_context: Any, key: str) -> Dict[str, Any]:
        """Ask for the parent, once for every call the subtasks stopped at; finish with the decision."""
        pending = entry["pending"]
        hint = _hint(pending, self.parent_config)
        if _is_adk_context(tool_context):
            # The run waits; ADK calls the delegation again with the decision
            tool_context.request_confirmation(hint=hint, payload={DELEGATED_KEY: pending})
            return {"status": "awaiting_approval",
                    "message": "Some subtasks stopped at a tool that needs a person's approval; "
                               "the decision is awaited."}
        from shared.utils.langgraph.hitl import confirmation_call_id, wait_for_decision
        args = {"calls": pending}
        # From this wait and its calls: an answer given for others is not this one's
        confirmed = wait_for_decision(confirmation_call_id(f"{key}:{entry['nonce']}", DELEGATION_TOOL_NAME, args),
                                      key, DELEGATION_TOOL_NAME, args, hint=hint, payload={DELEGATED_KEY: pending})
        return await self._finish(entry, pending, confirmed, tool_context, key)

    async def _finish(self, kept: Dict[str, Any], calls: List[Dict[str, Any]], confirmed: bool,
                      tool_context: Any, key: str) -> Dict[str, Any]:
        """The delegation's result once the decision is made: the approved calls run, as
        the subtasks would have run them, and their results are those subtasks' output.
        kept: what _keep kept, {} when it is gone (a restart without MATE_SECRET_KEY)."""
        by_task: Dict[str, List[Dict[str, Any]]] = {}
        for call in calls:
            by_task.setdefault(call["task"], []).append(call)
        results = dict(kept.get("results") or {})
        for task_name, task_calls in by_task.items():
            entry = dict(results.get(task_name) or {"task_name": task_name})
            entry.pop("needs_approval", None)
            if confirmed:
                outcomes = await _run_approved(task_calls, self.parent_config, tool_context)
                ran = [{"tool": c["tool"], "arguments": c["arguments"], "result": outcome}
                       for c, outcome in zip(task_calls, outcomes)]
                entry.update(status="success", output=ran, error=None)
            else:
                names = ", ".join(dict.fromkeys(c["tool"] for c in task_calls))
                entry.update(status="rejected", output=None,
                             error=f"A person rejected running {names}, so it was not run. Do not retry unless asked.")
            results[task_name] = entry
        tool_context.state[key] = None
        return _summary(results, kept.get("total"))


def create_subagent_delegation_tools_from_config(config: Dict[str, Any]) -> List[Any]:
    """
    Create subagent delegation tool from agent config.

    tool_config example:
        {"subagent_delegation": true}
    or with custom options:
        {"subagent_delegation": {
            "max_subagents": 4,
            "timeout_seconds": 90,
            "default_model": "gemini-3.5-flash-lite"
        }}
    """
    tool_config = config.get("tool_config")
    options: Dict[str, Any] = {}

    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config)
        except Exception:
            tool_config = {}

    if isinstance(tool_config, dict):
        cfg_val = tool_config.get("subagent_delegation")
        if isinstance(cfg_val, dict):
            options = cfg_val
        elif cfg_val is True:
            options = {}
        else:
            return []
    else:
        return []

    delegator = SubagentDelegator(parent_config=config, options=options)
    return [delegator.delegate_subtasks]


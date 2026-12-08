"""
Approvals for the ADK runtime.

Registered on every App, like MetricsPlugin, because it is the one place that sees
every surface: A2A and MCP calls never reach the auth server
(shared/utils/approval_service.py):

- on_event_callback: each adk_request_confirmation call an agent emits becomes a
  pending row. When the chat may not answer it, the call's args get
  "mateApprover": "inbox" ("either" when both may), which the chat clients read
  to show no buttons.
- on_user_message_callback: each answer to one passes approval_service.gate_answer.
  An answer the chat may give decides its row; the inbox's resume carries its
  decision; any other answer (to a request the inbox answers, or a second one) is
  taken out of the message, and a message left empty says so in text. Every
  answer that goes on is rewritten as a plain {"confirmed": ...}, so ADK reads
  exactly what the gate allowed; when the check fails, no answer goes on.

Client tools with rules (#555, 3.2; tools/client_toolset.py):

- on_event_callback: a model event keeps a client tool's call in longRunningToolIds
  only when the rules let it run, so the client doesn't run a call that asks or is
  refused. When that can't be decided, the calls of client tools with rules are left
  out. A request for a client tool is answered in the chat, whatever the agent's
  approver: only the client can run it, and only on a run that declares it.
- before_model_callback: once a call is approved, the next model step is the call
  itself, long-running, so the client runs it; the model is not called.
- on_user_message_callback: a client tool's result goes on only for a call the client
  was handed (in a stored event's longRunningToolIds) and has sent no result for yet. A result for a call that asks, was refused or was never made is taken
  out, as on LangGraph, so a client can't answer for a call it wasn't handed.
- after_run_callback: drops what an invocation left of that.
"""

import asyncio
import logging
from typing import Dict, Iterable, Optional, Set

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from ..utils import approval_service
from ..utils.tools import client_toolset

logger = logging.getLogger(__name__)

APPROVER_ARG = "mateApprover"
DROPPED_TEXT = ("(An answer to an approval request was not passed on: the request is decided "
                "in the approvals inbox, or was answered already.)")
RESULT_DROPPED_TEXT = ("(A tool result was not passed on: the call was not handed to the app to run, "
                       "or has its result already.)")


def _is_answer(part: types.Part) -> bool:
    response = part.function_response
    return bool(response and response.name == approval_service.CONFIRMATION_CALL_NAME)


def _is_result(part: types.Part) -> bool:
    response = part.function_response
    return bool(response and response.name != approval_service.CONFIRMATION_CALL_NAME)


def _open_client_calls(events: Iterable[Event]) -> Set[str]:
    """The ids of the calls handed to the client and not answered yet. Handed is in a
    stored event's longRunningToolIds, which on_event_callback leaves only to calls the
    client may run; an approval card is no call to answer with a result."""
    open_calls: Set[str] = set()
    for event in events:
        marked = set(event.long_running_tool_ids or ())
        for call in event.get_function_calls():
            if call.id in marked and call.name != approval_service.CONFIRMATION_CALL_NAME:
                open_calls.add(call.id)
        if event.author == "user":
            for response in event.get_function_responses():
                open_calls.discard(response.id)
    return open_calls


def _handed_results_only(message: types.Content, events: Iterable[Event]) -> types.Content:
    """The message without the tool results for calls the client wasn't handed, or has
    answered already."""
    open_calls = _open_client_calls(events)
    parts = []
    for part in message.parts or ():
        if _is_result(part):
            response = part.function_response
            if response.id not in open_calls:
                continue
            open_calls.discard(response.id)
        parts.append(part)
    if len(parts) == len(message.parts or ()):
        return message
    return types.Content(role=message.role or "user", parts=parts or [types.Part(text=RESULT_DROPPED_TEXT)])


def _decisions(content: Optional[types.Content]) -> Dict[str, bool]:
    """The approve/reject answers in a user message, by confirmation call id, read as ADK reads them."""
    decisions: Dict[str, bool] = {}
    for part in (content.parts if content and content.parts else ()):
        if _is_answer(part) and part.function_response.id:
            decisions[part.function_response.id] = approval_service.answer_confirmed(
                part.function_response.response or {})
    return decisions


def _rewritten(message: types.Content, allowed: Dict[str, Optional[bool]]) -> types.Content:
    """The message with each confirmation answer as allowed: its decision, or taken out."""
    parts = []
    for part in message.parts or ():
        if not _is_answer(part):
            parts.append(part)
            continue
        response = part.function_response
        confirmed = allowed.get(response.id)
        if confirmed is None:
            continue
        # Only what the gate allowed: no wrapper or second field for ADK to read otherwise
        parts.append(types.Part(function_response=types.FunctionResponse(
            id=response.id, name=response.name, response={"confirmed": confirmed})))
    if not parts:
        parts = [types.Part(text=DROPPED_TEXT)]
    return types.Content(role=message.role or "user", parts=parts)


def _client_toolset(invocation_context: InvocationContext) -> Optional[client_toolset.ClientToolset]:
    """The ClientToolset of the agent the invocation runs, if it has one."""
    for tool in getattr(getattr(invocation_context, "agent", None), "tools", None) or ():
        if isinstance(tool, client_toolset.ClientToolset):
            return tool
    return None


def _client_long_running(invocation_context: InvocationContext, event: Event) -> Optional[Event]:
    """The model event with only the client calls its rules let run left long-running;
    None when it has nothing to change."""
    marked = set(event.long_running_tool_ids or ())
    toolset = _client_toolset(invocation_context) if marked else None
    if toolset is None:
        return None
    calls = event.get_function_calls()
    try:
        kept = toolset.long_running_ids(invocation_context, calls, marked)
    except Exception as e:
        # Fail closed: no call of a client tool with rules is handed out
        logger.warning("Client tool calls could not be decided; those with rules are not handed out: %s", e)
        kept = {i for i in marked if not any(c.id == i and toolset.has_rules(c.name) for c in calls)}
    if kept == marked:
        return None
    return event.model_copy(update={"long_running_tool_ids": kept})


class ApprovalCapturePlugin(BasePlugin):
    """Records approval requests, and lets each one be answered once, by whoever may."""

    def __init__(self, name: str = "mate_approvals"):
        super().__init__(name)

    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> Optional[types.Content]:
        original = user_message
        if _client_toolset(invocation_context) and any(_is_result(p) for p in (original.parts or ())):
            session = getattr(invocation_context, "session", None)
            user_message = _handed_results_only(original, getattr(session, "events", None) or ())
            if user_message is not original:
                logger.warning("A client tool result for a call the client wasn't handed was dropped")
        if not any(_is_answer(p) for p in (user_message.parts if user_message and user_message.parts else ())):
            return None if user_message is original else user_message
        allowed: Dict[str, Optional[bool]] = {}
        try:
            session_id = invocation_context.session.id
            for call_id, confirmed in _decisions(user_message).items():
                allowed[call_id] = await asyncio.to_thread(
                    approval_service.gate_answer, app_name=invocation_context.app_name,
                    user_id=invocation_context.user_id, session_id=session_id,
                    confirmation_call_id=call_id, confirmed=confirmed)
        except Exception as e:
            # Fail closed: an answer that couldn't be checked doesn't reach the agent
            logger.warning("Approval answer check failed; the answers are dropped: %s", e)
            allowed = {}
        return _rewritten(user_message, allowed)

    async def on_event_callback(
        self, *, invocation_context: InvocationContext, event: Event
    ) -> Optional[Event]:
        modified = _client_long_running(invocation_context, event)
        try:
            calls = [fc for fc in event.get_function_calls()
                     if fc.name == approval_service.CONFIRMATION_CALL_NAME]
            if calls:
                from ..utils import run_surface
                session = invocation_context.session
                trigger_id = (session.state or {}).get(approval_service.TRIGGER_STATE_KEY)
                surface = run_surface.current()
                toolset = _client_toolset(invocation_context)
                for call in calls:
                    original = (call.args or {}).get("originalFunctionCall") or {}
                    request_id = await asyncio.to_thread(
                        approval_service.record_request, confirmation_call_id=call.id, args=call.args,
                        agent_name=event.author, app_name=invocation_context.app_name,
                        user_id=invocation_context.user_id, session_id=session.id,
                        invocation_id=invocation_context.invocation_id,
                        trigger_id=trigger_id, source=surface,
                        a2a_task_id=run_surface.current_task(),
                        chat_only=bool(toolset) and await toolset.is_client_tool(
                            invocation_context, original.get("name")))
                    answered_in = await asyncio.to_thread(approval_service.answering, request_id)
                    if answered_in != "chat" and isinstance(call.args, dict):
                        # In place: the runner appends and streams this same event
                        call.args[APPROVER_ARG] = answered_in
        except Exception as e:
            logger.debug("Approval request capture skipped: %s", e)
        return modified

    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> Optional[LlmResponse]:
        calls = client_toolset.take_approved(callback_context.invocation_id)
        if not calls:
            return None
        return LlmResponse(content=types.Content(
            role="model", parts=[types.Part(function_call=call) for call in calls]))

    async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
        client_toolset.forget_invocation(invocation_context.invocation_id)

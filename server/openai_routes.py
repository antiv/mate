"""
OpenAI-compatible bridge: MATE agents as chat-completions models.

Beyond plain chat this speaks the tool-calling half of the protocol, so an
external coding agent can hand the model its own tools. The model's call is
emitted as `tool_calls`, the caller runs it locally, and the result comes back
as a `role: "tool"` message that resumes the paused agent turn. The caller's
tools are added to the agent's own — they do not replace them.
"""

import asyncio
import hashlib
import json
import logging
import os
import secrets
import time
from typing import (Any, AsyncGenerator, Dict, List, NamedTuple, Optional, Set,
                    Tuple, Union)

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from server import response_format as formats
from server.openai_translate import (build_runtime_turns, consumed_index,
                                     conversation_key, event_parts, final_chunk,
                                     iter_sse_payloads, normalize_client_tools,
                                     part_function_call, system_text, text_chunk,
                                     tool_call_chunk, transcript_text,
                                     TextDeltaTracker, CLIENT_TOOL_METADATA_KEY,
                                     CONVERSATION_ID_HEADER, END_USER_HEADER,
                                     end_user_of, has_file_parts, has_image_parts,
                                     pdf_as_inline, FileRefused)
from server.end_users import end_user_tag
from server.run_origin import origin_of
from server.pat_auth import ApiCaller, get_api_caller
from server.widget_routes import model_reads_pdf, model_supports_vision
from shared.utils import client_apps, pdf_text, run_options, unstored_conversations
from shared.utils.database_client import get_database_client
from shared.utils.end_users import stamp
from shared.utils.response_metrics import stamp as stamp_origin
from shared.utils.model_groups import answering_model
from shared.utils.models import AgentConfig, Project
from shared.utils.rate_limit_service import get_rate_limit_service
from shared.utils.utils import ModelContext, get_adk_config
from shared.utils.workspaces import workspace_of_project

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["OpenAI Compatibility"])

adk_config = get_adk_config()
ADK_HOST = adk_config.get("adk_host", "localhost")
ADK_PORT = adk_config.get("adk_port", 8001)

# agents_config carries no timestamps, so there is no real creation date to
# report. A constant is at least honest about that, where the row id was not.
_MODELS_CREATED = int(time.time())

_RUN_TIMEOUT_SECONDS = 900.0


class ChatMessage(BaseModel):
    role: str
    # Optional because an assistant message that only makes tool calls carries a
    # null content, and clients replay their own history verbatim.
    content: Optional[Union[str, List[Any]]] = None
    name: Optional[str] = None
    tool_calls: Optional[List[Any]] = None
    tool_call_id: Optional[str] = None


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[ChatMessage]
    stream: Optional[bool] = False
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    # OpenAI's newer name for max_tokens
    max_completion_tokens: Optional[int] = None
    response_format: Optional[Any] = None
    tools: Optional[List[Any]] = None
    tool_choice: Optional[Union[str, Dict[str, Any]]] = None
    # OpenAI's id for the caller's own end user
    user: Optional[str] = None
    # False: the conversation is deleted once it is answered (shared/utils/unstored_conversations.py)
    store: Optional[bool] = None


@router.get("/models")
def list_models(caller: ApiCaller = Depends(get_api_caller)) -> Dict[str, Any]:
    """List the active root agents of the caller's workspace that have expose_as_model = True,
    and for an app's key only those the app may call."""
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable"
        )
    try:
        agents = session.query(AgentConfig).join(
            Project, Project.id == AgentConfig.project_id).filter(
            Project.workspace_id == caller.workspace_id,
            AgentConfig.disabled.is_(False),
            AgentConfig.expose_as_model.is_(True),
            (AgentConfig.parent_agents.is_(None) |
             (AgentConfig.parent_agents == "") |
             (AgentConfig.parent_agents == "[]"))
        ).all()

        return {
            "object": "list",
            "data": [
                {
                    "id": agent.name,
                    "object": "model",
                    "created": _MODELS_CREATED,
                    "owned_by": "mate",
                }
                for agent in agents
                if caller.app is None or agent.name in caller.app.agents
            ],
        }
    finally:
        session.close()


class _ExposedAgent(NamedTuple):
    project_id: Optional[int]
    model_name: str
    type: str
    output_schema: Any


def _load_exposed_agent(agent_name: str, caller: ApiCaller) -> _ExposedAgent:
    """
    Refuse anything that is not an agent of the workspace deliberately exposed as a model,
    and to an app's key anything but the agents the app may call.

    Returns the agent's project id, which the rate limiter needs, its model name, which
    says what the request may carry, and its type and output_schema, which say whether
    it can be asked for a format — all of which would otherwise cost a second query.
    """
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=503, detail="Database unavailable")
    try:
        agent = session.query(AgentConfig).filter_by(name=agent_name).first()
        if (not agent or agent.disabled or not agent.expose_as_model
                or workspace_of_project(session, agent.project_id) != caller.workspace_id
                or (caller.app and agent_name not in caller.app.agents)):
            raise HTTPException(
                status_code=404,
                detail=f"Model/Agent '{agent_name}' not found or not exposed as model"
            )
        if caller.app and not client_apps.lets_apps_in(agent.allowed_for_roles):
            # The runtime's RBAC check would refuse the run; say what to change instead
            raise HTTPException(status_code=403, detail=(
                f"Agent '{agent_name}' doesn't answer apps: add the role {client_apps.ROLE} to its allowed roles"))
        return _ExposedAgent(agent.project_id, agent.model_name or "", agent.type, agent.output_schema)
    finally:
        session.close()


def _rate_limiting_enabled() -> bool:
    return os.getenv("RATE_LIMIT_ENABLED", "false").lower() in ("true", "1", "yes")


async def _enforce_rate_limit(user_id: str, agent_name: str,
                              project_id: Optional[int], app_id: Optional[int] = None) -> None:
    """
    Apply the same per-user/agent/project limits the RateLimitMiddleware
    applies to /run_sse. The bridge talks to the runtime directly, so it never
    passes through that middleware and has to ask the service itself.

    One OpenAI request counts as one request against requests_per_minute, even
    when a tool-calling conversation fans out into several runtime turns; token
    budgets are charged from the usage the runtime logs, as everywhere else. A client
    app's own limit (app_id) counts all its users together.
    """
    if not _rate_limiting_enabled():
        return
    svc = get_rate_limit_service()
    result, _ = await svc.check_request_limit(
        user_id=user_id,
        agent_name=agent_name,
        project_id=project_id,
        auth_username=user_id,
        app_id=app_id,
        user_prefix=client_apps.user_prefix(app_id) if app_id is not None else None,
    )
    if not result.allowed:
        retry_after = int(result.retry_after_seconds or 60)
        raise HTTPException(
            status_code=429,
            detail=result.message,
            headers={"Retry-After": str(retry_after)},
        )
    await svc.record_request(user_id=user_id, agent_name=agent_name, app_id=app_id)


def _turn_usage(invocation_ids: List[str]) -> Dict[str, int]:
    """
    Token usage for THIS turn.

    Keyed on the runtime invocation ids seen on the stream, because one turn is
    one invocation and may span several model calls across sub-agents. Summing
    by session id — what this used to do — reports the whole conversation again
    on every request.
    """
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    if not invocation_ids:
        return usage
    db = get_database_client()
    db_session = db.get_session()
    if not db_session:
        return usage
    try:
        from sqlalchemy import func

        from shared.utils.models import TokenUsageLog
        row = db_session.query(
            func.sum(TokenUsageLog.prompt_tokens),
            func.sum(TokenUsageLog.response_tokens)
        ).filter(TokenUsageLog.request_id.in_(invocation_ids)).first()
        if row:
            usage["prompt_tokens"] = int(row[0] or 0)
            usage["completion_tokens"] = int(row[1] or 0)
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
    except Exception as exc:
        logger.warning("Failed to query token usage: %s", exc)
    finally:
        db_session.close()
    return usage


# Agents that run others in turn: each would answer in the format, and none for all
_WORKFLOW_TYPES = ("graph", "loop")


def _run_options(body: ChatCompletionRequest, agent: _ExposedAgent) -> Dict[str, Any]:
    """What the request asks of the run (shared/utils/run_options.py), or a 400 that says
    why it can't be had. Blocking."""
    options: Dict[str, Any] = {}
    try:
        response_format = formats.parse(body.response_format)
    except formats.ResponseFormatRefused as e:
        raise HTTPException(status_code=400, detail=f"response_format: {e}")
    if response_format:
        if agent.type in _WORKFLOW_TYPES:
            raise HTTPException(status_code=400, detail=(
                f"response_format: '{body.model}' is a workflow of several agents, which has no one answer to format"))
        own = formats.own_schema(agent.output_schema)
        if own and response_format["type"] == "json_schema" and own != body.response_format["json_schema"]["schema"]:
            raise HTTPException(status_code=400, detail=(
                f"response_format: '{body.model}' has an output schema of its own, and answers with it. "
                "Send the same schema, json_object, or no response_format"))
        options["response_format"] = response_format

    limit = body.max_completion_tokens if body.max_completion_tokens is not None else body.max_tokens
    if limit is not None:
        if limit < 1:
            raise HTTPException(status_code=400, detail="max_tokens must be at least 1")
        options["max_output_tokens"] = limit
    if body.temperature is not None:
        if not 0 <= body.temperature <= 2:
            raise HTTPException(status_code=400, detail="temperature must be between 0 and 2")
        model = answering_model(agent.model_name, ModelContext(body.model, agent.project_id))
        if not run_options.takes_temperature(model, body.temperature):
            raise HTTPException(status_code=400, detail=(
                f"temperature: the model of '{body.model}' doesn't take {body.temperature:g}. Leave it out"))
        options["temperature"] = body.temperature
    return options


def _pdf_as_text(name: str, raw: bytes) -> Dict[str, Any]:
    """The text of a PDF, for a model that can't read the file. Blocking."""
    try:
        text = pdf_text.pdf_text(raw)
    except pdf_text.PdfBusy as e:
        raise HTTPException(status_code=503, detail=f"File '{name}': {e}", headers={"Retry-After": "5"})
    except pdf_text.PdfError as e:
        raise FileRefused(f"File '{name}' could not be read: {e}")
    if not text:
        raise FileRefused(f"File '{name}' has no text in it, as a scan has none, and the agent's model "
                          "doesn't read PDF files. Send its pages as images")
    return {"text": f"[Attached PDF file '{name}']:\n{text}\n"}


class _SessionState(NamedTuple):
    has_events: bool
    call_ids: Set[str]


async def _session_state(client: httpx.AsyncClient, base: str, agent_name: str, user_id: str,
                         session_id: str, create: bool = True) -> Optional[_SessionState]:
    """
    What the runtime already holds for this session, creating it if missing, unless told not to.

    None when the lookup failed: /run_sse can still create the session, and the
    turns are then built as if the runtime held the whole transcript.
    """
    url = f"{base}/apps/{agent_name}/users/{user_id}/sessions/{session_id}"
    try:
        response = await client.get(url)
        if response.status_code == 404:
            if create:
                await client.post(url, json={})
            return _SessionState(False, set())
        response.raise_for_status()
        events = response.json().get("events") or []
    except Exception as exc:
        logger.warning("Failed to look up ADK session %s: %s", session_id, exc)
        return None
    call_ids = set()
    for event in events:
        for part in event_parts(event):
            function_call = part_function_call(part)
            if function_call and function_call.get("id"):
                call_ids.add(function_call["id"])
    return _SessionState(bool(events), call_ids)


async def _stream_turn(client: httpx.AsyncClient, payload: Dict[str, Any],
                       client_tool_names: set, tracker: TextDeltaTracker,
                       outcome: Dict[str, Any]) -> AsyncGenerator[Tuple[str, Any], None]:
    """
    Run one /run_sse turn, yielding ("text", delta) and ("tool_call", call) as
    the events arrive — the caller must see the answer being written, not a
    silence followed by all of it at once.

    `outcome` is filled in with the invocation id, whether a client tool was
    called, the text of the agent's last message and whether the token limit cut it
    off. A client tool call ends the turn, because the runtime has stopped
    and is waiting for the caller's result.
    """
    url = f"http://{ADK_HOST}:{ADK_PORT}/run_sse"
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    buffer = ""

    async with client.stream("POST", url, json=payload, headers=headers) as response:
        if response.status_code != 200:
            await response.aread()
            raise RuntimeError(f"Agent runtime returned HTTP {response.status_code}")
        async for chunk in response.aiter_bytes():
            buffer += chunk.decode("utf-8", errors="replace")
            payloads, buffer = iter_sse_payloads(buffer)
            for raw in payloads:
                if raw == "[DONE]":
                    continue
                try:
                    event = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                error_message = event.get("errorMessage") or event.get("error_message")
                if isinstance(event.get("error"), str):
                    raise RuntimeError(event["error"])
                cut_off = (event.get("finishReason") or event.get("finish_reason")) == "MAX_TOKENS"
                # An answer the token limit cut off is one still: ADK calls it an error
                if error_message and not (cut_off and event_parts(event)):
                    raise RuntimeError(error_message)

                outcome["invocation_id"] = (event.get("invocationId")
                                            or event.get("invocation_id")
                                            or outcome.get("invocation_id"))
                author = event.get("author") or ""
                # A call the caller runs is one the runtime paused on: long-running.
                # LangGraph also sends the model's call before it pauses on it.
                paused_on = set(event.get("longRunningToolIds") or event.get("long_running_tool_ids") or ())

                if event_parts(event) and not event.get("partial"):
                    # The final frame of a message has all of its text
                    outcome["cut_off"] = cut_off
                    outcome["answer"] = "" if any(map(part_function_call, event_parts(event))) else "".join(
                        part.get("text") or "" for part in event_parts(event) if not part.get("thought"))

                for part in event_parts(event):
                    function_call = part_function_call(part)
                    if function_call:
                        name = function_call.get("name")
                        if name in client_tool_names and function_call.get("id") in paused_on:
                            tracker.reset_segment()
                            # Once: a partial call has no arguments yet, and LangGraph repeats it
                            sent = outcome.setdefault("sent_calls", set())
                            if event.get("partial") or function_call.get("id") in sent:
                                continue
                            sent.add(function_call.get("id"))
                            outcome["called_client_tool"] = True
                            yield "tool_call", {
                                "id": function_call.get("id") or f"call_{name}",
                                "name": name,
                                "args": function_call.get("args") or {},
                            }
                        else:
                            # The agent's own tools run inside MATE; the caller
                            # cannot execute them and must not see them as work
                            # it owes.
                            tracker.reset_segment()
                        continue
                    if part.get("thought"):
                        continue
                    delta = tracker.feed(author, part.get("text") or "",
                                         bool(event.get("partial")))
                    if delta:
                        yield "text", delta


async def _run_completion(agent_name: str, user_id: str, session_id: str,
                          turns: List[Dict[str, Any]],
                          client_tools: List[Dict[str, Any]],
                          completion_id: str,
                          end_user: Optional[str] = None,
                          origin: str = "api",
                          options: Optional[Dict[str, Any]] = None) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Drive the runtime and yield OpenAI chunk dicts.

    With a response_format among the options, the text is the agent's last message only,
    sent whole once it is checked: a part of it can't be. AnswerMismatch when it isn't
    what was asked for.
    """
    base = f"http://{ADK_HOST}:{ADK_PORT}"
    client_tool_names = {tool["name"] for tool in client_tools}
    tracker = TextDeltaTracker()
    created = int(time.time())

    invocation_ids: List[str] = []
    tool_call_index = 0
    saw_tool_call = False
    response_format = (options or {}).get("response_format")
    outcome: Dict[str, Any] = {}

    async with httpx.AsyncClient(timeout=_RUN_TIMEOUT_SECONDS) as client:
        for turn in turns:
            payload: Dict[str, Any] = {
                "app_name": agent_name,
                "user_id": user_id,
                "session_id": session_id,
                "new_message": turn,
                "streaming": True,
            }
            if client_tools:
                payload["custom_metadata"] = {CLIENT_TOOL_METADATA_KEY: client_tools}
            if options:
                payload.setdefault("custom_metadata", {})[run_options.METADATA_KEY] = options
            stamp(payload, end_user)
            stamp_origin(payload, origin)

            outcome = {}
            async for kind, value in _stream_turn(client, payload, client_tool_names,
                                                  tracker, outcome):
                if kind == "text":
                    if response_format:
                        continue
                    yield text_chunk(completion_id, agent_name, created, value)
                else:
                    saw_tool_call = True
                    yield tool_call_chunk(completion_id, agent_name, created,
                                          tool_call_index, value["id"], value["name"],
                                          value["args"])
                    tool_call_index += 1

            if outcome.get("invocation_id"):
                invocation_ids.append(outcome["invocation_id"])
            if outcome.get("called_client_tool"):
                # The runtime is paused on the caller's tool; anything still
                # queued for this request has to wait for the result.
                break

    cut_off = bool(outcome.get("cut_off"))
    if response_format and not saw_tool_call:
        yield text_chunk(completion_id, agent_name, created, await run_in_threadpool(
            formats.checked, outcome.get("answer") or "", response_format, cut_off))
    yield final_chunk(completion_id, agent_name, created,
                      "tool_calls" if saw_tool_call else "length" if cut_off else "stop",
                      await run_in_threadpool(_turn_usage, invocation_ids))


async def _unstored_session(client: httpx.AsyncClient, base: str, agent_name: str, user_id: str,
                            messages: List[Any], consumed: int, key: str) -> Tuple[str, _SessionState]:
    """
    The session of a request with `store: false`: the one that waits for the tool results
    it brings, else a new one, which the client's history is replayed into. Written down
    before the runtime has it: a 503 when that fails, as nothing would delete it.
    """
    results = {m.tool_call_id for m in messages[consumed:] if m.role == "tool" and m.tool_call_id}
    try:
        waiting = await run_in_threadpool(unstored_conversations.waiting_for_tools, agent_name, user_id,
                                          key) if results else []
        for session_id in waiting:
            found = await _session_state(client, base, agent_name, user_id, session_id, create=False)
            if found and results & found.call_ids:
                await run_in_threadpool(unstored_conversations.begin, agent_name, user_id, session_id, key)
                return session_id, found
        session_id = unstored_conversations.new_session_id(user_id)
        await run_in_threadpool(unstored_conversations.begin, agent_name, user_id, session_id, key)
    except Exception as exc:
        logger.error("store: false could not be kept for %s: %s", agent_name, exc)
        raise HTTPException(status_code=503, detail="store: false can't be kept right now; try again")
    found = await _session_state(client, base, agent_name, user_id, session_id)
    return session_id, found or _SessionState(False, set())


# Kept here until they end: the event loop holds tasks weakly
_deletions: Set[asyncio.Task] = set()


def _end_unstored(agent_name: str, user_id: str, session_id: str, how: str) -> None:
    """Deletes the conversation in the background: the client has its answer, or is gone."""
    task = asyncio.create_task(asyncio.to_thread(unstored_conversations.end, agent_name, user_id, session_id, how))
    _deletions.add(task)
    task.add_done_callback(_deletions.discard)


async def _then_delete(chunks: AsyncGenerator[Dict[str, Any], None], agent_name: str, user_id: str,
                       session_id: str) -> AsyncGenerator[Dict[str, Any], None]:
    """The chunks of a run with `store: false`, and the end of its conversation."""
    how = unstored_conversations.ABANDONED
    try:
        async for chunk in chunks:
            reason = chunk["choices"][0].get("finish_reason")
            if reason:
                how = (unstored_conversations.CALLED_TOOLS if reason == "tool_calls"
                       else unstored_conversations.ANSWERED)
            yield chunk
    except Exception:
        how = unstored_conversations.ANSWERED
        raise
    finally:
        _end_unstored(agent_name, user_id, session_id, how)


@router.post("/chat/completions")
async def chat_completions(
    request: Request,
    body: ChatCompletionRequest,
    caller: ApiCaller = Depends(get_api_caller),
) -> Response:
    """Execute a MATE agent using the OpenAI completions schema."""
    agent_name = body.model
    messages = body.messages

    if not messages:
        raise HTTPException(status_code=400, detail="Messages list cannot be empty")

    # Database work runs in the thread pool: the event loop serves every other request
    agent = await run_in_threadpool(_load_exposed_agent, agent_name, caller)
    project_id, model_name = agent.project_id, agent.model_name
    options = await run_in_threadpool(_run_options, body, agent)
    end_user = end_user_of(body.user, request.headers.get(END_USER_HEADER))
    # A client that tracks its own conversations can say so and keep the agent
    # session across anything it does to the transcript.
    conversation_id = request.headers.get(CONVERSATION_ID_HEADER)
    user_id = caller.user_id
    if caller.app:
        named = await run_in_threadpool(client_apps.run_user, caller.app.app_id, end_user)
        user_id = named or user_id
        if not named and not conversation_id:
            # Nobody is named: a session of its own, or two users of the app who open
            # with the same words would share one. The history sent is replayed as text.
            conversation_id = secrets.token_hex(16)
    await _enforce_rate_limit(user_id, agent_name, project_id, caller.app.app_id if caller.app else None)

    client_tools = normalize_client_tools(body.tools, body.tool_choice)
    session_id = conversation_key(agent_name, user_id, messages, conversation_id, end_user)
    consumed = consumed_index(messages)
    unstored = body.store is False
    base = f"http://{ADK_HOST}:{ADK_PORT}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        if unstored:
            session_id, session = await _unstored_session(client, base, agent_name, user_id, messages,
                                                          consumed, session_id)
        else:
            session = await _session_state(client, base, agent_name, user_id, session_id)
    # The caller's system prompt is context for the conversation, not a
    # replacement for the agent's configured instruction, so it rides along with
    # the opening message rather than overriding anything.
    preamble = system_text(messages) if consumed == 0 else ""
    known_call_ids = session.call_ids if session else None
    if session and consumed and not session.has_events:
        # The runtime holds none of this conversation — the client switched
        # models mid-way, or the session is gone — so the history it never saw
        # is replayed as text with the opening turn.
        preamble = "\n\n".join(filter(None, [system_text(messages),
                                              transcript_text(messages[:consumed])]))
    # Only ask whether the model can see when there is something to see: a
    # plain chat turn should not pay for a capability lookup.
    vision, pdf_part = True, pdf_as_inline
    if has_file_parts(messages, consumed) or has_image_parts(messages, consumed):
        model = await asyncio.to_thread(answering_model, model_name, ModelContext(agent_name, project_id))
        vision = model_supports_vision(model)
        pdf_part = pdf_as_inline if model_reads_pdf(model) else _pdf_as_text
    try:
        # Reading a PDF takes time: off the event loop
        turns = await asyncio.to_thread(build_runtime_turns, messages, consumed, preamble, vision,
                                        known_call_ids, pdf_part)
    except FileRefused as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not turns:
        raise HTTPException(
            status_code=400,
            detail="No new user message or tool result to act on"
        )

    completion_id = f"chatcmpl-{hashlib.md5(f'{session_id}_{time.time()}'.encode()).hexdigest()[:12]}"
    # Who the run is for, on the usage log: the named user, else the token's, or for an
    # app, which is no one, the client's IP (shared/utils/end_users.py)
    tagged_by, known = (client_apps.app_owner(caller.app.app_id), None) if caller.app else (user_id, user_id)
    tag = await run_in_threadpool(end_user_tag, request, tagged_by, known, end_user)
    # Where it came from: a connected app's, else the API (shared/utils/response_metrics.py)
    origin = await run_in_threadpool(origin_of, request, "api")
    chunks = _run_completion(agent_name, user_id, session_id, turns,
                             client_tools, completion_id, tag, origin, options)
    if unstored:
        chunks = _then_delete(chunks, agent_name, user_id, session_id)

    if body.stream:
        async def sse() -> AsyncGenerator[bytes, None]:
            try:
                async for chunk in chunks:
                    yield f"data: {json.dumps(chunk)}\n\n".encode("utf-8")
            except formats.AnswerMismatch as mismatch:
                yield f"data: {json.dumps({'error': mismatch.error()})}\n\n".encode("utf-8")
            except Exception as exc:
                logger.error("Error in OpenAI streaming completions: %s", exc)
                error = {"error": {"message": str(exc), "type": "server_error"}}
                yield f"data: {json.dumps(error)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream")

    text = ""
    tool_calls: List[Dict[str, Any]] = []
    finish_reason = "stop"
    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    try:
        async for chunk in chunks:
            choice = chunk["choices"][0]
            delta = choice.get("delta") or {}
            if delta.get("content"):
                text += delta["content"]
            for call in delta.get("tool_calls") or []:
                tool_calls.append({
                    "id": call["id"],
                    "type": "function",
                    "function": call["function"],
                })
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
                usage = chunk.get("usage") or usage
    except formats.AnswerMismatch as mismatch:
        # OpenAI's libraries repeat a request that ends with a 5xx: here that would be
        # another message in the same conversation
        return JSONResponse({"detail": str(mismatch), "error": mismatch.error()}, status_code=502,
                            headers={"x-should-retry": "false"})
    except Exception as exc:
        logger.error("Error in OpenAI completions: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc))

    message: Dict[str, Any] = {"role": "assistant", "content": text or None}
    if tool_calls:
        message["tool_calls"] = tool_calls

    return JSONResponse({
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": agent_name,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": usage,
    })

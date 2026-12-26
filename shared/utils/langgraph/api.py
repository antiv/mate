"""
FastAPI app for the LangGraph runtime, emulating the ADK server's HTTP contract.

Endpoints mirror what the auth-server proxy, dashboard workroom, widget and
OpenAI-compat layer expect from adk_main.py: /list-apps, session CRUD under
/apps/{app}/users/{user}/sessions, /run_sse (SSE, ADK Event JSON frames),
artifact fetch, moving artifacts to another app name, and the agent cache reload
endpoints.
"""

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from shared.utils.langgraph.session_store import get_session_store
from server.request_body import raw_body

logger = logging.getLogger(__name__)

AGENTS_DIR = Path(__file__).parent.parent.parent.parent / "agents"


def list_apps() -> List[str]:
    """Enumerate available agent apps: agents/ subfolders + enabled top-level DB agents."""
    apps = set()
    if AGENTS_DIR.is_dir():
        for p in AGENTS_DIR.iterdir():
            if p.is_dir() and not p.name.startswith((".", "__")):
                apps.add(p.name)
    try:
        from shared.utils.database_client import get_database_client
        from shared.utils.models import AgentConfig
        db_client = get_database_client()
        session = db_client.get_session() if db_client else None
        if session:
            try:
                rows = session.query(AgentConfig.name).filter(
                    (AgentConfig.parent_agents == None) | (AgentConfig.parent_agents == '[]'),
                    AgentConfig.disabled == False
                ).all()
                apps.update(row.name for row in rows)
            finally:
                session.close()
    except Exception as e:
        logger.warning(f"Could not list DB agents: {e}")
    return sorted(apps)


async def _delete_checkpoint(session_id: str) -> None:
    """Delete the graph state checkpointed for a session (its thread)."""
    from shared.utils.langgraph.agent_builder import get_checkpointer
    checkpointer = await get_checkpointer()
    await checkpointer.adelete_thread(session_id)


def create_app(allow_origins: Optional[List[str]] = None) -> FastAPI:
    app = FastAPI(title="MATE LangGraph Runtime")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    store = get_session_store()

    @app.get("/list-apps")
    def get_list_apps():
        return list_apps()

    @app.post("/apps/{app_name}/users/{user_id}/sessions")
    def create_session(app_name: str, user_id: str, request: Request, request_raw: bytes = Depends(raw_body)):
        state = None
        try:
            body = json.loads(request_raw)
            if isinstance(body, dict):
                state = body.get("state")
        except Exception:
            pass
        session = store.create_session(app_name, user_id, state=state)
        return session

    @app.post("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    async def create_session_with_id(app_name: str, user_id: str, session_id: str, request: Request):
        state = None
        try:
            body = await request.json()
            if isinstance(body, dict):
                state = body.get("state")
        except Exception:
            pass
        session = store.create_session(app_name, user_id, session_id=session_id, state=state)
        if session is None:
            raise HTTPException(status_code=400, detail=f"Session already exists: {session_id}")
        # No session had this id, so a checkpoint under it is a leftover, from a
        # session deleted before checkpoints were deleted with it. Without this the
        # new session would resume that conversation.
        try:
            await _delete_checkpoint(session_id)
        except Exception:
            store.delete_session(app_name, user_id, session_id)
            raise HTTPException(status_code=500, detail="Could not prepare the session")
        return session

    @app.get("/apps/{app_name}/users/{user_id}/sessions")
    def list_sessions(app_name: str, user_id: str):
        return store.list_sessions(app_name, user_id)

    @app.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    def get_session(app_name: str, user_id: str, session_id: str):
        session = store.get_session(app_name, user_id, session_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        return session

    @app.patch("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    def update_session(app_name: str, user_id: str, session_id: str, request: Request, request_raw: bytes = Depends(raw_body)):
        """Merge stateDelta into the session's state without a run, as ADK does. The
        Work Room keeps a conversation's name there."""
        try:
            body = json.loads(request_raw)
        except Exception:
            body = None
        delta = (body.get("stateDelta") or body.get("state_delta")) if isinstance(body, dict) else None
        if not isinstance(delta, dict):
            raise HTTPException(status_code=422, detail="stateDelta must be an object")
        if not store.session_exists(app_name, user_id, session_id):
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        store.update_state(session_id, delta)
        return store.get_session(app_name, user_id, session_id)

    @app.delete("/apps/{app_name}/users/{user_id}/sessions/{session_id}")
    async def delete_session(app_name: str, user_id: str, session_id: str):
        if not store.session_exists(app_name, user_id, session_id):
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        # The checkpoint first: the graph resumes a thread from it, so a session
        # created later with this id would otherwise carry on the old conversation
        await _delete_checkpoint(session_id)
        from shared.utils.conversation_delete import delete_beside_session
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        await delete_beside_session(get_artifact_adapter()._service, app_name, user_id, session_id)
        if not store.delete_session(app_name, user_id, session_id):
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")
        return {}

    @app.post("/run_sse")
    def run_sse(request: Request, request_raw: bytes = Depends(raw_body)):
        payload = json.loads(request_raw)
        app_name = payload.get("app_name") or payload.get("appName")
        user_id = payload.get("user_id") or payload.get("userId")
        session_id = payload.get("session_id") or payload.get("sessionId")
        new_message = payload.get("new_message") or payload.get("newMessage")
        # Mirrors ADK's RunAgentRequest.custom_metadata, the channel the
        # OpenAI-compatible bridge uses to declare caller-executed tools.
        custom_metadata = payload.get("custom_metadata") or payload.get("customMetadata")
        if not all([app_name, user_id, session_id, new_message]):
            raise HTTPException(status_code=400, detail="app_name, user_id, session_id and new_message are required")
        if not store.session_exists(app_name, user_id, session_id):
            raise HTTPException(status_code=404, detail=f"Session not found: {session_id}")

        from shared.utils.langgraph.runner import run_sse_stream
        return StreamingResponse(
            run_sse_stream(app_name=app_name, user_id=user_id, session_id=session_id,
                           new_message=new_message, custom_metadata=custom_metadata),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    @app.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/artifacts")
    async def list_artifacts(app_name: str, user_id: str, session_id: str):
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        return await get_artifact_adapter().list_keys(
            app_name=app_name, user_id=user_id, session_id=session_id)

    @app.post("/apps/{app_name}/users/{user_id}/sessions/{session_id}/artifacts")
    async def save_artifact(app_name: str, user_id: str, session_id: str, body: Dict[str, Any] = Body(...)):
        from google.genai import types
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        try:
            filename, artifact = str(body["filename"]), types.Part.model_validate(body["artifact"])
        except (KeyError, ValueError):
            raise HTTPException(status_code=400, detail="An artifact needs a filename and a part")
        if artifact.inline_data is None or artifact.inline_data.data is None:
            raise HTTPException(status_code=400, detail="An artifact needs inline data")
        return {"version": await get_artifact_adapter().save(
            app_name=app_name, user_id=user_id, session_id=session_id, filename=filename, artifact=artifact)}

    @app.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/artifacts/{filename}/versions")
    async def list_artifact_versions(app_name: str, user_id: str, session_id: str, filename: str):
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        return await get_artifact_adapter().list_versions(
            app_name=app_name, user_id=user_id, session_id=session_id, filename=filename)

    @app.get("/apps/{app_name}/users/{user_id}/sessions/{session_id}/artifacts/{filename}/versions/{version_id}")
    async def get_artifact_version(app_name: str, user_id: str, session_id: str,
                                   filename: str, version_id: str):
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter, part_to_wire
        try:
            version = int(version_id)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid version: {version_id}")
        part = await get_artifact_adapter().load(
            app_name=app_name, user_id=user_id, session_id=session_id,
            filename=filename, version=version)
        wire = part_to_wire(part) if part is not None else None
        if wire is None:
            raise HTTPException(status_code=404, detail=f"Artifact not found: {filename}/{version_id}")
        return wire

    @app.post("/api/reload-agent/{agent_name}")
    def reload_agent(agent_name: str):
        from shared.utils.langgraph.agent_builder import get_agent_builder
        get_agent_builder().invalidate(agent_name)
        logger.info(f"[LangGraph] Reloaded agent cache: {agent_name}")
        return {"success": True, "message": f"Agent '{agent_name}' cache cleared"}

    @app.post("/api/reload-all-agents")
    def reload_all_agents():
        from shared.utils.langgraph.agent_builder import get_agent_builder
        get_agent_builder().invalidate_all()
        logger.info("[LangGraph] Reloaded all agent caches")
        return {"success": True, "message": "All agent caches cleared. Agents will reload on next request."}

    @app.get("/api/agent-setup/{app_name}")
    async def agent_setup(app_name: str):
        """The estimated tokens of the root agent's tools, MCP tools and skills, for
        GET /api/client/context on the auth server (AgentBuilder.setup_of)."""
        from shared.utils.langgraph.agent_builder import AgentNotFoundError, get_agent_builder
        try:
            return await get_agent_builder().setup_of(app_name)
        except AgentNotFoundError:
            raise HTTPException(status_code=404, detail="Agent not found")

    @app.post("/api/operator-event/{app_name}/{user_id}/{session_id}")
    def operator_event(app_name: str, user_id: str, session_id: str,
                       event: Dict[str, Any] = Body(..., embed=True)):
        """Appends an operator's answer to a handed-over conversation, for the auth
        server's inbox (shared/utils/handoff.py), as on the ADK runtime."""
        store = get_session_store()
        if not store.session_exists(app_name, user_id, session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        store.append_event(session_id, event)
        return {"id": event.get("id")}

    @app.post("/api/rename-artifacts")
    def rename_artifacts(names: Dict[str, str] = Body(..., embed=True)):
        """Moves agents' artifacts to other app names: a moved agent's go to its archive
        name in the source workspace (shared/utils/artifacts/rename.py)."""
        from shared.utils.artifacts.rename import rename_app_artifacts
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        service = get_artifact_adapter()._service
        return {"success": True,
                "moved": {old: rename_app_artifacts(service, old, new) for old, new in names.items()}}

    return app

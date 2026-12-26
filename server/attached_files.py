"""The files a person attaches, kept as the conversation's files (artifacts) for an agent whose
code runs in the sandbox, so that the code can open them (docs/dev/code-executor.md)."""

import asyncio
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import HTTPException

from shared.utils import sandbox
from shared.utils.connected_accounts import _tree
from shared.utils.database_client import get_database_client
from shared.utils.models import AgentConfig
from shared.utils.tools.sandbox_files import artifact_name


def code_opens_files(app_name: str) -> bool:
    """Whether the agent, or one below it, runs code in the sandbox. Blocking."""
    from shared.utils.tools.tool_factory import ToolFactory
    session = get_database_client().get_session()
    try:
        agent = session.query(AgentConfig).filter_by(name=app_name).first()
        coders = [member.to_dict() for member in (_tree(session, agent) if agent is not None else [])
                  if sandbox.run_in(member.tool_config) == sandbox.SANDBOX]
    finally:
        session.close()
    return any(ToolFactory.code_executor_allowed(config) for config in coders)


async def keep_attached(parts: List[Any], agent_server: str, app_name: str, user_id: str,
                        session_id: str) -> Dict[int, str]:
    """Saves the message's files in the conversation, when code can open them. Answers with the
    name each part's file got, by the part's index."""
    files = {i: part for i, part in enumerate(parts)
             if isinstance(part, dict) and part.get("filename") and isinstance(part.get("inline_data"), dict)}
    if not files or not await asyncio.to_thread(code_opens_files, app_name):
        return {}
    kept: Dict[int, str] = {}
    url = (f"{agent_server}/apps/{quote(app_name, safe='')}/users/{quote(user_id, safe='')}"
           f"/sessions/{quote(session_id, safe='')}/artifacts")
    async with httpx.AsyncClient(timeout=60.0) as client:
        for i, part in files.items():
            name = artifact_name(str(part["filename"]), {taken: None for taken in kept.values()})
            try:
                answer = await client.post(url, json={"filename": name, "artifact": {"inlineData": {
                    "mimeType": part["inline_data"].get("mime_type") or "application/octet-stream",
                    "data": part["inline_data"].get("data", "")}}})
            except httpx.RequestError as error:
                raise HTTPException(status_code=503, detail=f"ADK server unavailable: {error}")
            if not answer.is_success:
                raise HTTPException(status_code=502, detail=f"The file {part['filename']} couldn't be saved.")
            kept[i] = name
    return kept

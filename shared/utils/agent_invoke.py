"""
Shared agent invocation helper for headless callers (chat-platform bridges, etc.).

Sends a single user message to an ADK agent under a caller-supplied, stable
conversation id and returns the final assistant text, and lets the caller pin the
session_id so multi-turn threads persist. ReplyCollector reads the reply out of
/run_sse for this and for trigger_runner.collect_reply.
"""

import json
import logging
from typing import List, Optional
from urllib.parse import quote

import httpx

from shared.utils.utils import get_adk_config

logger = logging.getLogger(__name__)


class ReplyCollector:
    """
    The reply of a run, read from /run_sse as its bytes arrive: the last text of
    the last author. Text that preceded a tool call is dropped, and a streamed
    delta that repeats or extends what came before is merged, not doubled.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._author = ""
        self._text = ""
        # Why the run failed, and the tools it waits to be allowed, if it does
        self.error = ""
        self.waiting_for: List[str] = []

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk.decode("utf-8", errors="replace")
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if not line.startswith("data: "):
                continue
            raw = line[6:].rstrip("\r")
            if raw == "[DONE]":
                break
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            self._event(event)

    def _event(self, event: dict) -> None:
        error = event.get("error") or event.get("errorMessage") or event.get("error_message")
        if error:
            self.error = str(error)
        author = event.get("author", "")
        if author != self._author:
            self._author = author
            self._text = ""
        parts = (event.get("content") or {}).get("parts") or []
        if any(p.get("functionCall") or p.get("functionResponse")
               or p.get("function_call") or p.get("function_response") for p in parts):
            self._text = ""
            for part in parts:
                call = part.get("functionCall") or part.get("function_call") or {}
                if call.get("name") == "adk_request_confirmation":
                    asked = (call.get("args") or {}).get("originalFunctionCall") or {}
                    if asked.get("name") and asked["name"] not in self.waiting_for:
                        self.waiting_for.append(asked["name"])
            return
        for part in parts:
            text = part.get("text")
            if not text:
                continue
            if self._text and text.startswith(self._text):
                self._text = text
            elif not (self._text and self._text.startswith(text)):
                self._text += text

    @property
    def reply(self) -> str:
        return self._text.strip()


async def _ensure_session(client: httpx.AsyncClient, base: str, agent_name: str,
                          user_id: str, session_id: str) -> None:
    """Create the ADK session at a specific id if it does not already exist."""
    session_url = f"{base}/apps/{agent_name}/users/{quote(user_id, safe='')}/sessions/{quote(session_id, safe='')}"
    try:
        check = await client.get(session_url)
        if check.status_code == 404:
            await client.post(session_url, json={})
    except Exception as exc:  # non-fatal: run_sse can still create it
        logger.warning("Failed to check/pre-create ADK session: %s", exc)


async def run_agent_message(agent_name: str, user_id: str, session_id: str,
                            text: str, timeout: float = 120.0,
                            end_user: Optional[str] = None) -> str:
    """
    Send `text` to `agent_name` under (user_id, session_id) and return the final
    assistant text.
    """
    return (await run_agent(agent_name, user_id, session_id, text, timeout, end_user)).reply


async def run_agent(agent_name: str, user_id: str, session_id: str,
                    text: str, timeout: float = 120.0,
                    end_user: Optional[str] = None) -> ReplyCollector:
    """
    Send `text` to `agent_name` under (user_id, session_id) and return what it answered,
    or why it didn't. Reuses the ADK /run_sse contract shared by the widget, OpenAI
    and trigger surfaces. end_user: the run's end-user tag (shared/utils/end_users.py),
    the person memory and the profile are kept for; None for a run without one.
    """
    cfg = get_adk_config()
    base = f"http://{cfg['adk_host']}:{cfg['adk_port']}"

    payload = {
        "app_name": agent_name,
        "user_id": user_id,
        "session_id": session_id,
        "new_message": {"role": "user", "parts": [{"text": text}]},
        "streaming": True,
    }
    if end_user:
        from shared.utils.end_users import stamp
        stamp(payload, end_user)

    collector = ReplyCollector()

    async with httpx.AsyncClient(timeout=timeout) as client:
        await _ensure_session(client, base, agent_name, user_id, session_id)

        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        async with client.stream("POST", f"{base}/run_sse", json=payload, headers=headers) as r:
            if r.status_code != 200:
                raise RuntimeError(f"run_sse returned HTTP {r.status_code}")
            async for chunk in r.aiter_bytes():
                collector.feed(chunk)

    return collector

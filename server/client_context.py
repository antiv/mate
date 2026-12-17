"""
The answer of GET /api/client/context (server/client_routes.py): what a root agent's
model calls hold before the conversation, and what the server does to their context,
for a client's context view. The client counts the conversation itself, from the
session's events (usageMetadata, actions.compaction).

- model and context_window: the model a call would go to now (a group's first usable
  one), and its input window from LiteLLM's price list; null when the list doesn't know it.
- compaction and cache: as create_app_with_context_caching() sets them on the agent's
  App, from the same environment (compaction_settings, context_cache_settings). The
  LangGraph runtime does neither.
- setup_breakdown: estimated tokens (shared/utils/agent_setup.py). The instruction and
  the caller's memories are read here; the tools are measured on the ADK agent server,
  which has them built (GET /api/agent-setup/{app_name}). Null where they couldn't be.
"""

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import quote

import httpx

from server.request_context import RequestContext

logger = logging.getLogger(__name__)

SETUP_TIMEOUT_SECONDS = 30.0
_TOOL_FIELDS = ("server_tool_catalog_tokens", "server_mcp_tokens", "skills_tokens")


class AgentNotFound(Exception):
    """The agent is not a root agent of the workspace the caller may chat with."""


def _on_adk() -> bool:
    return os.getenv("AGENT_FRAMEWORK", "adk").lower() != "langgraph"


def _context_window(model: str) -> Optional[int]:
    from shared.utils.model_groups import model_cost_entry
    entry = model_cost_entry(model) if model else None
    window = entry.get("max_input_tokens") if entry else None
    return window if isinstance(window, int) and window > 0 else None


def _compaction(agent: str, model: str) -> Dict[str, Any]:
    from shared.utils.model_groups import aside_refusal
    from shared.utils.utils import (CONTEXT_COMPACTION_AVAILABLE, ModelContext,
                                    check_compaction_availability_runtime, compaction_settings)
    settings = compaction_settings()
    available = CONTEXT_COMPACTION_AVAILABLE or check_compaction_availability_runtime()["available"]
    if not (_on_adk() and available and settings["enabled"]):
        return {"enabled": False, "mode": None, "interval": None, "overlap_size": None,
                "token_threshold": None, "summarizer_model": None}
    summarizer = settings["summarizer_model"]
    if summarizer and aside_refusal(summarizer, ModelContext(agent_name=agent)):
        summarizer = None
    # MATE sets only ADK's sliding window, counted in invocations; without a summarizer
    # model of its own ADK summarizes on the root agent's
    return {"enabled": True, "mode": "invocations", "interval": settings["interval"],
            "overlap_size": settings["overlap_size"], "token_threshold": None,
            "summarizer_model": summarizer or model or None}


def _cache() -> Dict[str, Any]:
    from shared.utils.utils import CONTEXT_CACHING_AVAILABLE, context_cache_settings
    if not (_on_adk() and CONTEXT_CACHING_AVAILABLE):
        return {"enabled": False, "min_tokens": None, "ttl_seconds": None, "cache_intervals": None}
    return {"enabled": True, **context_cache_settings()}


def _tool_tokens(agent: str) -> Dict[str, Optional[int]]:
    """The agent server's measure of the agent's tools; nulls on LangGraph or a failure."""
    if not _on_adk():
        return dict.fromkeys(_TOOL_FIELDS)
    from shared.utils.utils import get_adk_config
    config = get_adk_config()
    url = f"http://{config['adk_host']}:{config['adk_port']}/api/agent-setup/{quote(agent, safe='')}"
    try:
        response = httpx.get(url, timeout=SETUP_TIMEOUT_SECONDS)
        response.raise_for_status()
        found = response.json()
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("Setup of %s not measured on the agent server: %s", agent, e)
        return dict.fromkeys(_TOOL_FIELDS)
    return {field: found.get(field) if isinstance(found.get(field), int) else None for field in _TOOL_FIELDS}


def _memories_tokens(workspace_id: int, agent: str, tool_config: Any, person: str) -> int:
    """The memory block a model call would be given about the person: the most recently
    updated of their memories, as many as a call gets. 0 with memory off."""
    from shared.utils import person_memory
    from shared.utils.agent_setup import estimate_tokens
    from shared.utils.database_client import get_database_client
    if person_memory.parse_settings(tool_config) is None or not person_memory.is_person(person):
        return 0
    session = get_database_client().get_session()
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        memories = person_memory.memories_of(session, workspace_id, agent, person, now)
        block = person_memory.block_of(memories[:person_memory.RECALL_LIMIT])
    finally:
        session.close()
    return estimate_tokens(block or "")


def context(dashboard: Any, ctx: RequestContext, agent: str, person: str) -> Dict[str, Any]:
    """The answer of GET /api/client/context for one of the root agents the caller may
    chat with, and the person their runs are for. Raises AgentNotFound. Blocking."""
    from shared.utils.agent_setup import estimate_tokens
    from shared.utils.model_groups import answering_model
    from shared.utils.utils import ModelContext

    configs = dashboard._get_all_agent_configs(workspace_id=ctx.workspace_id)
    config = next((c for c in dashboard._chat_agents(ctx, configs) if c["name"] == agent), None)
    if config is None:
        raise AgentNotFound(agent)
    model = answering_model(config.get("model_name") or os.getenv("MODEL_NAME", ""),
                            ModelContext(agent, config.get("project_id")))
    return {
        "agent": agent,
        "model": model or None,
        "context_window": _context_window(model),
        "compaction": _compaction(agent, model),
        "cache": _cache(),
        "setup_breakdown": {
            "system_prompt_tokens": estimate_tokens(config.get("instruction") or ""),
            **_tool_tokens(agent),
            "memories_tokens": _memories_tokens(ctx.workspace_id, agent, config.get("tool_config"), person),
        },
    }

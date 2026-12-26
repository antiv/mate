"""
What an agent's tools put in each of its model calls before the conversation: the
declarations of its own tools, of its MCP servers' tools and of its skills, with the
skill guidance and catalog ADK's SkillToolset adds to the system instruction.

Measured on the agent server, where the agent's tools are built and its MCP servers
are connected: GET /api/agent-setup/{app_name}, on ADK (adk_main.py, setup_of here) and
on LangGraph (shared/utils/langgraph/api.py, AgentBuilder.setup_of, with
langchain_tokens). The auth server asks it for GET /api/client/context
(server/client_routes.py). Tokens are estimated, at CHARS_PER_TOKEN characters a token,
from the JSON of each declaration. On LangGraph the skills are plain functions, with no
guidance added to the system instruction.

The toolsets are listed at once, each within TOOLSET_TIMEOUT_SECONDS, with no run's
context: a toolset that fails or doesn't answer makes its kind null (not known), not 0.
The tools of a server that people sign in to differ per person and aren't counted.
A measure with nothing null is kept until the agent is built anew (a reload), so the
MCP servers are listed once per build, not on each request.
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 4
# An MCP server that doesn't list its tools by then is left out
TOOLSET_TIMEOUT_SECONDS = 10.0

TOOLS, MCP, SKILLS = "server_tool_catalog_tokens", "server_mcp_tokens", "skills_tokens"


def estimate_tokens(text: str) -> int:
    """The tokens a text is estimated at: CHARS_PER_TOKEN characters a token, rounded up."""
    return -(-len(text or "") // CHARS_PER_TOKEN)


def langchain_tokens(tools: List[Any]) -> int:
    """The tokens of the declarations the LangGraph runtime binds for these tools
    (LangChain's OpenAI tool schema, as ChatLiteLLM.bind_tools sends it)."""
    import json
    from langchain_core.utils.function_calling import convert_to_openai_tool
    total = 0
    for tool in tools:
        try:
            total += estimate_tokens(json.dumps(convert_to_openai_tool(tool)))
        except Exception as e:
            logger.debug("No declaration for tool %s: %s", getattr(tool, "name", tool), e)
    return total


def _declaration_tokens(tool: Any) -> int:
    try:
        declaration = tool._get_declaration()
    except Exception as e:
        logger.debug("No declaration for tool %s: %s", getattr(tool, "name", tool), e)
        return 0
    if declaration is None:
        return 0
    return estimate_tokens(declaration.model_dump_json(exclude_none=True))


async def _skill_instruction_tokens(toolset: Any) -> int:
    """The guidance and catalog the SkillToolset adds to the system instruction."""
    from google.adk.models.llm_request import LlmRequest
    request = LlmRequest()
    try:
        await toolset.process_llm_request(tool_context=None, llm_request=request)
    except Exception as e:
        logger.debug("Skill instructions not measured: %s", e)
        return 0
    instruction = request.config.system_instruction if request.config else None
    return estimate_tokens(instruction if isinstance(instruction, str) else "")


async def _tools_of(union: Any) -> List[Any]:
    from google.adk.tools.base_tool import BaseTool
    from google.adk.tools.base_toolset import BaseToolset
    from google.adk.tools.function_tool import FunctionTool
    if isinstance(union, BaseToolset):
        return await asyncio.wait_for(union.get_tools_with_prefix(None), TOOLSET_TIMEOUT_SECONDS)
    if isinstance(union, BaseTool):
        return [union]
    if callable(union):
        return [FunctionTool(func=union)]
    return []


def _kind(union: Any) -> str:
    from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
    from google.adk.tools.skill_toolset import SkillToolset
    from .tools.account_toolset import AccountToolset
    return MCP if isinstance(union, (McpToolset, AccountToolset)) else SKILLS if isinstance(union, SkillToolset) else TOOLS


async def _measure_one(agent_name: str, union: Any) -> Tuple[str, Optional[int]]:
    """(its kind, its tokens), or (its kind, None) when its tools couldn't be listed."""
    from google.adk.tools.skill_toolset import SkillToolset
    kind = _kind(union)
    try:
        tools = await _tools_of(union)
    except Exception as e:
        logger.warning("Tools of %s not measured: %s", agent_name, str(e) or type(e).__name__)
        return kind, None
    tokens = sum(_declaration_tokens(t) for t in tools)
    if isinstance(union, SkillToolset):
        tokens += await _skill_instruction_tokens(union)
    return kind, tokens


async def measure(agent: Any) -> Dict[str, Optional[int]]:
    """{server_tool_catalog_tokens, server_mcp_tokens, skills_tokens} of the agent's own
    tools; a kind is None when one of its toolsets failed or timed out."""
    name = getattr(agent, "name", "agent")
    found = await asyncio.gather(*(_measure_one(name, u) for u in getattr(agent, "tools", None) or []))
    totals: Dict[str, Optional[int]] = {TOOLS: 0, MCP: 0, SKILLS: 0}
    for kind, tokens in found:
        totals[kind] = None if tokens is None or totals[kind] is None else totals[kind] + tokens
    return totals


# app name -> (the root agent measured, its measure)
_measured: Dict[str, Tuple[Any, Dict[str, Optional[int]]]] = {}


async def setup_of(loader: Any, app_name: str) -> Dict[str, Optional[int]]:
    """measure() of the root agent an ADK AgentLoader has under app_name, built off the
    event loop. Raises LookupError for a name it doesn't have."""
    if app_name not in await asyncio.to_thread(loader.list_agents):
        raise LookupError(app_name)
    loaded = await asyncio.to_thread(loader.load_agent, app_name)
    agent = getattr(loaded, "root_agent", loaded)
    kept = _measured.get(app_name)
    if kept is not None and kept[0] is agent:
        return dict(kept[1])
    found = await measure(agent)
    if None not in found.values():
        _measured[app_name] = (agent, found)
    return found

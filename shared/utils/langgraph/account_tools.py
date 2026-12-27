"""
MCP servers that people sign in to, on the LangGraph runtime (#672, 1.3): the LangChain
tools for what account_tools.find gave a person. A graph with them is that person's alone
(AgentBuilder.get).
"""

import json
from typing import Any, Dict, Iterable, List, Optional, Tuple

from langchain_core.tools import StructuredTool
from mcp import types

from shared.utils import account_tools
from shared.utils.account_tools import Found
from shared.utils.langgraph.hitl import ACCOUNT_KEY, ASKS_FIRST_KEY
from shared.utils.langgraph.mcp_client import langchain_tool, tool_output
from shared.utils.person_stamp import Person


def _answer(result: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]]]:
    """An answer of our own: its JSON for the model. The one that leads to connecting an
    account is also the tool's whole response (event_translator), as on ADK."""
    return json.dumps(result, ensure_ascii=False), result if account_tools.is_connect_answer(result) else None


def _account_tool(person: Person, found: Found, tool: types.Tool) -> StructuredTool:
    async def call(**arguments: Any) -> Tuple[Any, Optional[Dict[str, Any]]]:
        result = await account_tools.call(person, found.server, tool.name, arguments)
        return _answer(result) if isinstance(result, dict) else tool_output(result)

    made = langchain_tool(tool, call)
    # apply_confirmation_wrapping makes it ask
    made.metadata = {**(made.metadata or {}), ACCOUNT_KEY: found.server.account,
                     ASKS_FIRST_KEY: account_tools.asks_first(found.server, tool)}
    return made


def _connect_tool(found: Found) -> StructuredTool:
    async def call() -> Tuple[str, Optional[Dict[str, Any]]]:
        return _answer(found.connect or {})

    return StructuredTool(name=found.server.connect_tool,
                          description=account_tools.connect_description(found.server),
                          args_schema={"type": "object", "properties": {}}, coroutine=call,
                          response_format="content_and_artifact")


def langchain_tools(person: Person, found: Iterable[Found]) -> List[StructuredTool]:
    tools: List[StructuredTool] = []
    for one in found:
        tools.extend([_connect_tool(one)] if one.connect else
                     [_account_tool(person, one, tool) for tool in one.tools])
    return tools

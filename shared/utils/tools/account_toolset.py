"""
An MCP server that people sign in to, on ADK (#672, 1.3): its tools in the account of the
run's person. What it offers and why is in shared/utils/account_tools.py. Apart from ADK's
McpToolset, which keeps one session and hides why a server refused.
"""

import logging
from typing import Any, Dict, List, Optional

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.genai import types
from mcp import types as mcp_types

from .. import account_tools
from ..person_stamp import Person, current

logger = logging.getLogger(__name__)


class AccountTool(BaseTool):
    """A tool of the server, in one person's account."""

    def __init__(self, tool: mcp_types.Tool, server: account_tools.AccountServer, person: Person) -> None:
        super().__init__(name=tool.name, description=tool.description or "")
        self._tool = tool
        self._server = server
        self._person = person

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(name=self.name, description=self.description,
                                         parameters_json_schema=self._tool.input_schema)

    async def run_async(self, *, args: Dict[str, Any], tool_context: Any) -> Any:
        result = await account_tools.call(self._person, self._server, self._tool.name, args)
        return result if isinstance(result, dict) else result.model_dump(exclude_none=True, mode="json")


class ConnectTool(BaseTool):
    """Answers with the link to connect the person's account."""

    def __init__(self, found: account_tools.Found) -> None:
        super().__init__(name=found.server.connect_tool,
                         description=account_tools.connect_description(found.server))
        self._answer = found.connect

    def _get_declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(name=self.name, description=self.description)

    async def run_async(self, *, args: Dict[str, Any], tool_context: Any) -> Any:
        return self._answer


class AccountToolset(BaseToolset):

    def __init__(self, server: account_tools.AccountServer) -> None:
        # One toolset serves everybody's runs, and account_tools keeps the lists
        super().__init__(disable_invocation_cache=True)
        self.server = server

    def _person(self, context: Any) -> Optional[Person]:
        """The run's person, when the run is under their id: an evaluation started inside a
        run has a user of its own."""
        person = current()
        return person if person is not None and getattr(context, "user_id", None) == person.user_id else None

    async def get_tools(self, readonly_context: Any = None) -> List[BaseTool]:
        person = self._person(readonly_context)
        if person is None:
            return []
        found = await account_tools.find(person, self.server)
        if found.connect:
            return [ConnectTool(found)]
        return [AccountTool(tool, self.server, person) for tool in found.tools]

    async def process_llm_request(self, *, tool_context: Any, llm_request: Any) -> None:
        person = self._person(tool_context)
        line = account_tools.note([self.server], [await account_tools.find(person, self.server)] if person else None)
        if line:
            llm_request.append_instructions([line])

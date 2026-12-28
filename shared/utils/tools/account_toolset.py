"""
An MCP server that people sign in to, on ADK (#672, 1.3): its tools in the account of the
run's person. What it offers and why is in shared/utils/account_tools.py. Apart from ADK's
McpToolset, which keeps one session and hides why a server refused.
"""

import logging
from typing import Any, Dict, List, Optional, Set

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.genai import types
from mcp import types as mcp_types

from .. import account_tools
from ..approval_rules import ASK_DETAIL_KEY, rejection
from ..approval_service import CONFIRMATION_CALL_NAME
from ..person_stamp import Person, current
from .confirmation import _ruled

logger = logging.getLogger(__name__)


class AccountTool(BaseTool):
    """A tool of the server, in one person's account. confirmation.py reads asks_first and
    account."""

    def __init__(self, tool: mcp_types.Tool, server: account_tools.AccountServer, person: Person) -> None:
        super().__init__(name=tool.name, description=tool.description or "")
        self._tool = tool
        self._server = server
        self._person = person
        self.asks_first = account_tools.asks_first(server, tool)
        self.account = server.account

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


class GoneTool(BaseTool):
    """Stands in for a tool whose call was approved after the run lost it: the sign-in
    expired meanwhile, or nobody is signed in where the answer came from. ADK runs an
    approved call only with a tool of its name, and fails the whole run without one."""

    def __init__(self, name: str, answer: Dict[str, Any]) -> None:
        super().__init__(name=name, description="")
        self._answer = answer

    def _get_declaration(self) -> None:
        """None: the model isn't offered it."""

    async def run_async(self, *, args: Dict[str, Any], tool_context: Any) -> Any:
        confirmation = tool_context.tool_confirmation
        if confirmation and not confirmation.confirmed:
            return {"error": rejection(self.name)}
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
        found = await account_tools.find(person, self.server) if person else None
        tools: List[BaseTool] = []
        if found and found.connect:
            tools = [ConnectTool(found)]
        elif found:
            for tool in (AccountTool(tool, self.server, person) for tool in found.tools):
                # Asks here, and not only where the agent's own approvals are applied
                # (apply_confirmation), so that no way of building an agent's tools skips it
                tools.append(_ruled(tool, [], True, self.server.agent_name) if tool.asks_first else tool)
        gone = self._answered(readonly_context) - {tool.name for tool in tools}
        return tools + [GoneTool(name, account_tools.gone_answer(self.server, found)) for name in sorted(gone)]

    def _answered(self, context: Any) -> Set[str]:
        """The names of the server's tools whose calls the run's last message approves or rejects."""
        events = getattr(getattr(context, "session", None), "events", None) or []
        last = next((e for e in reversed(events) if e.author == "user"), None)
        answers = {r.id for r in last.get_function_responses() if r.name == CONFIRMATION_CALL_NAME} if last else set()
        names = set()
        for call in (c for e in events if answers for c in e.get_function_calls() if c.id in answers):
            args = call.args or {}
            detail = ((args.get("toolConfirmation") or {}).get("payload") or {}).get(ASK_DETAIL_KEY) or {}
            if (detail.get("account") or {}).get("server_id") == self.server.id:
                names.add(args["originalFunctionCall"]["name"])
        return names

    async def process_llm_request(self, *, tool_context: Any, llm_request: Any) -> None:
        person = self._person(tool_context)
        line = account_tools.note([self.server], [await account_tools.find(person, self.server)] if person else None)
        if line:
            llm_request.append_instructions([line])

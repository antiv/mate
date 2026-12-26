"""
Tools that ask before they run, on ADK: the ones named in an agent's require_confirmation.

A plain function becomes a FunctionTool that asks. A tool object, and each tool of a
toolset (an MCP server's, known only when it is listed), is told to ask. One that can't
be is left out: a tool an administrator said must ask never runs without asking.

A tool with rules on its arguments (require_confirmation.rules, approval_rules.py) is
decided per call instead (_ruled): its run_async decides from the arguments the model
sent, and refuses, asks the way ADK's own confirmation does, or runs. Any tool can be
decided so, an MCP server's included.

A tool that acts in an account the person connected (account_toolset.AccountTool) asks
without being named; rules on it can only refuse more, or say why it asks.
"""

import asyncio
import logging
from typing import Any, Dict, List, Optional

from google.adk.tools.base_tool import BaseTool
from google.adk.tools.base_toolset import BaseToolset
from google.adk.tools.function_tool import FunctionTool

from ..approval_rules import ASK, ASK_DETAIL_KEY, REFUSE, Rule, ask_detail, ask_hint, decide, refusal

logger = logging.getLogger(__name__)

# The tool's run_async before _ruled: what a call approved elsewhere runs
# (subagent_delegation_tool._run_call), so it is not decided again
UNASKED_RUN = "_mate_run_unasked"


def _ruled(tool: BaseTool, rules: List[Rule], listed: bool, agent_name: str) -> BaseTool:
    """The tool, deciding each call by its rules: refused, asked, or run. A tool already
    decided so (a toolset that lists the same objects each time, as ADK's SkillToolset
    does) is wrapped again around its own run_async, not around the earlier wrapper."""
    original = getattr(tool, UNASKED_RUN, None) or tool.run_async
    account = getattr(tool, "account", None)
    if hasattr(tool, "_require_confirmation"):
        tool._require_confirmation = False

    async def run_async(*, args: Dict[str, Any], tool_context: Any) -> Any:
        decision = decide(rules, args, listed)
        if decision.outcome == REFUSE:
            from ..approval_service import log_refusal
            invocation = getattr(tool_context, "_invocation_context", None)
            session = getattr(invocation, "session", None)
            await asyncio.to_thread(
                log_refusal, agent_name=agent_name, app_name=getattr(invocation, "app_name", None) or agent_name,
                user_id=getattr(invocation, "user_id", None), session_id=getattr(session, "id", None),
                tool_name=tool.name, args=args, rule=decision.rule)
            return {"error": refusal(tool.name, decision)}
        if decision.outcome == ASK:
            # As FunctionTool and McpTool ask, with the rule's hint
            confirmation = tool_context.tool_confirmation
            if not confirmation:
                tool_context.request_confirmation(hint=ask_hint(tool.name, decision, account),
                                                  payload={ASK_DETAIL_KEY: ask_detail(decision, account)})
                tool_context.actions.skip_summarization = True
                return {"error": "This tool call requires confirmation, please approve or reject."}
            if not confirmation.confirmed:
                return {"error": "This tool call is rejected."}
        return await original(args=args, tool_context=tool_context)

    tool.run_async = run_async
    setattr(tool, UNASKED_RUN, original)
    return tool


def _asking(tool: Any, agent_name: str, rules: Optional[List[Rule]] = None, listed: bool = True) -> Optional[Any]:
    """The tool, asking (or decided by its rules); None when it can't."""
    name = getattr(tool, "__name__", None) or getattr(tool, "name", None)
    if rules:
        tool = tool if isinstance(tool, BaseTool) else FunctionTool(tool) if callable(tool) else None
        if tool is not None:
            logger.info(f"Tool {name} is decided by {len(rules)} rule(s) (agent {agent_name})")
            return _ruled(tool, rules, listed, agent_name)
    elif not isinstance(tool, BaseTool) and callable(tool):
        logger.info(f"Tool {name} requires user confirmation (agent {agent_name})")
        return FunctionTool(tool, require_confirmation=True)
    # FunctionTool and McpTool: what their require_confirmation parameter sets
    elif hasattr(tool, "_require_confirmation"):
        tool._require_confirmation = True
        return tool
    # Another tool that runs here (run_skill_script): asked on every call, as a rule would
    elif isinstance(tool, BaseTool) and type(tool).run_async is not BaseTool.run_async:
        logger.info(f"Tool {name} requires user confirmation (agent {agent_name})")
        return _ruled(tool, [], True, agent_name)
    logger.error(f"Tool {name} of agent {agent_name} is left out: it is in require_confirmation, "
                 f"and a {type(tool).__name__} can't ask")
    return None


def _toolset_asking(toolset: BaseToolset, names: List[str], agent_name: str,
                    rules: Dict[str, List[Rule]]) -> BaseToolset:
    """The toolset, its tools of these names asking each time they are listed."""
    listed = toolset.get_tools

    async def get_tools(*args: Any, **kwargs: Any) -> List[BaseTool]:
        tools = [_asking(tool, agent_name, rules.get(tool.name),
                         tool.name in names or getattr(tool, "asks_first", False))
                 if tool.name in names or tool.name in rules else tool
                 for tool in await listed(*args, **kwargs)]
        return [tool for tool in tools if tool is not None]

    toolset.get_tools = get_tools
    return toolset


def apply_confirmation(tools: List[Any], names: List[str], agent_name: str = "unknown",
                       rules: Optional[Dict[str, List[Rule]]] = None) -> List[Any]:
    """The tools, those named asking for confirmation first, and those with rules
    decided by them (a tool in both asks when no rule matches)."""
    rules = rules or {}
    if not names and not rules:
        return tools
    result = []
    for tool in tools:
        if isinstance(tool, BaseToolset):
            result.append(_toolset_asking(tool, names, agent_name, rules))
            continue
        name = getattr(tool, "__name__", None) or getattr(tool, "name", None)
        if name in names or name in rules:
            tool = _asking(tool, agent_name, rules.get(name), name in names)
        if tool is not None:
            result.append(tool)
    return result

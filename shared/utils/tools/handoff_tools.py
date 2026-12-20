"""
handoff_to_human: the agent hands the conversation it is in to an operator of its
workspace (#587, 1.1; shared/utils/handoff.py). An agent has it with
`tool_config.handoff`; off by default.
"""

import logging
from typing import Any, List

from google.adk.tools.tool_context import ToolContext

from ..context_values import context_values, user_id_of

logger = logging.getLogger(__name__)


def _root_of(tool_context: Any) -> str:
    """The root agent of the run: the conversation is its."""
    invocation = getattr(tool_context, "_invocation_context", None)
    agent = getattr(invocation, "agent", None)
    if agent is not None:
        name = getattr(getattr(agent, "root_agent", None) or agent, "name", None)
        if name:
            return name
    return getattr(tool_context, "agent_name", None) or ""


def handoff_to_human(reason: str = "", tool_context: ToolContext = None) -> str:
    """
    Hand this conversation to a person of the team, when the person asks for a human,
    or you can't help them and someone of the team could. After the call, tell the
    person in one short sentence that someone from the team will answer here, and say
    nothing else: you won't answer in this conversation until the team hands it back.

    Args:
        reason: Why, in one sentence, for the team (the person doesn't see it)
        tool_context: Tool context (automatically provided by ADK)

    Returns:
        Whether the conversation was handed over
    """
    from .. import handoff
    from ..end_users import of_metadata
    from ..person_memory import person_of_run
    try:
        invocation = getattr(tool_context, "_invocation_context", None)
        run_config = getattr(invocation, "run_config", None)
        user_id = user_id_of(tool_context)
        person = person_of_run(of_metadata(getattr(run_config, "custom_metadata", None)), user_id)
        if person is None:
            return ("Not handed over: this conversation has no known person, so no one would see "
                    "the team's answer. Help them yourself, or tell them how to reach the team.")
        app_name, _, session_id = context_values(tool_context)
        root = _root_of(tool_context)
        settings = handoff.settings_of_agent(root)
        handoff_id, new = handoff.start(
            agent_name=root, app_name=app_name, user_id=user_id, session_id=session_id,
            person=person, reason=handoff.REASON_TOOL, started_by=getattr(tool_context, "agent_name", None),
            note=reason, settings=settings)
        team = (settings or handoff.Settings()).team_name
        return (f"Handed over to {team}" + ("" if new else " (it already was)") +
                ". Tell the person in one short sentence that someone from the team will answer here.")
    except Exception as e:
        logger.error("Hand-over failed: %s", e, exc_info=True)
        return f"Not handed over: {e}. Help the person yourself, or tell them how to reach the team."


def create_handoff_tools_from_config(config: Any) -> List[Any]:
    """handoff_to_human, when the agent's tool_config turns `handoff` on."""
    from ..handoff import parse_settings
    return [handoff_to_human] if parse_settings((config or {}).get("tool_config")) else []

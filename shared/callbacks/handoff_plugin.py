"""
The agent doesn't answer in a conversation that is with an operator (#587, 1.1;
shared/utils/handoff.py).

Registered whatever MATE_PLUGINS_ENABLED says, as the metrics and approval plugins
are: every surface that reaches the ADK Runner runs through it. before_run_callback
ends the run with the hand-over's notice, before any model call; the person's message
is already in the session, so the operator sees it. The notice's event is marked
(custom_metadata mate_handoff) so a channel can tell it from the agent's answer.
"""

import asyncio
import logging
from typing import Optional, Set

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

logger = logging.getLogger(__name__)

MARKER = "mate_handoff"
# Invocations ended by a notice, until their event is marked
_MAX_GATED = 1024


def _text_of(content: Optional[types.Content]) -> str:
    return " ".join(p.text for p in (getattr(content, "parts", None) or []) if getattr(p, "text", None))


def _has_tool(agent: object) -> bool:
    from ..utils.handoff import TOOL_NAME
    return any((getattr(t, "name", None) or getattr(t, "__name__", None)) == TOOL_NAME
               for t in getattr(agent, "tools", None) or ())


class HandoffPlugin(BasePlugin):

    def __init__(self, name: str = "mate_handoff"):
        super().__init__(name)
        self._gated: Set[str] = set()

    async def before_run_callback(self, *, invocation_context: InvocationContext) -> Optional[types.Content]:
        from ..utils import handoff
        from ..utils.end_users import of_metadata
        from ..utils.person_memory import person_of_run
        try:
            session = getattr(invocation_context, "session", None)
            agent = getattr(invocation_context, "agent", None)
            user_id = getattr(invocation_context, "user_id", None)
            run_config = getattr(invocation_context, "run_config", None)
            tag = of_metadata(getattr(run_config, "custom_metadata", None))
            person = await asyncio.to_thread(person_of_run, tag, user_id) if tag else None
            text = await asyncio.to_thread(
                handoff.gate, agent_name=getattr(agent, "name", None),
                app_name=getattr(invocation_context, "app_name", None) or getattr(agent, "name", ""),
                user_id=user_id, session_id=getattr(session, "id", None), person=person,
                text=_text_of(getattr(invocation_context, "user_content", None)), has_tool=_has_tool(agent))
        except Exception as e:
            logger.warning("Hand-over check skipped: %s", e)
            return None
        if text is None:
            return None
        if len(self._gated) >= _MAX_GATED:
            self._gated.clear()
        self._gated.add(invocation_context.invocation_id)
        return types.Content(role="model", parts=[types.Part.from_text(text=text)])

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Optional[Event]:
        if invocation_context.invocation_id not in self._gated:
            return None
        self._gated.discard(invocation_context.invocation_id)
        event.custom_metadata = {**(event.custom_metadata or {}), MARKER: True}
        return event

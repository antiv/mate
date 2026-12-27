"""
Reads the person stamp when a run starts on ADK (shared/utils/person_stamp.py): who the run
may act as, for the tools of the accounts people connected. On every app: a run without a
stamp has nobody.
"""

from typing import Optional

from google.adk.agents.invocation_context import InvocationContext
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from ..utils import person_stamp


class PersonPlugin(BasePlugin):

    def __init__(self, name: str = "mate_person") -> None:
        super().__init__(name)

    async def before_run_callback(self, *, invocation_context: InvocationContext) -> Optional[types.Content]:
        # First, so that nothing below can leave another run's person
        person_stamp.set_current(None)
        session = invocation_context.session
        person_stamp.set_current(person_stamp.of_run(
            getattr(invocation_context.run_config, "custom_metadata", None),
            session.user_id, session.app_name, session.id))
        return None

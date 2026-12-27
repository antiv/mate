"""
Reads the person stamp when a run starts on ADK (shared/utils/person_stamp.py): who the run
may act as, for the tools of the accounts people connected. On every app: a run without a
stamp has nobody.

ADK copies the run's metadata onto every event it saves, and whoever reads the conversation
would find the stamp there while it still holds. So it is taken out when it is read, before
the person's message is saved.
"""

from contextvars import ContextVar
from typing import Optional

from google.adk.agents.invocation_context import InvocationContext
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from ..utils import person_stamp

# The run whose stamp was read already
_READ: ContextVar[Optional[str]] = ContextVar("mate_person_read", default=None)


class PersonPlugin(BasePlugin):

    def __init__(self, name: str = "mate_person") -> None:
        super().__init__(name)

    async def on_user_message_callback(self, *, invocation_context: InvocationContext,
                                       user_message: types.Content) -> Optional[types.Content]:
        self._read(invocation_context)
        return None

    async def before_run_callback(self, *, invocation_context: InvocationContext) -> Optional[types.Content]:
        # A run resumed without a message
        if _READ.get() != invocation_context.invocation_id:
            self._read(invocation_context)
        return None

    @staticmethod
    def _read(invocation_context: InvocationContext) -> None:
        # First, so that nothing below can leave another run's person
        person_stamp.set_current(None)
        _READ.set(invocation_context.invocation_id)
        session = invocation_context.session
        metadata = getattr(invocation_context.run_config, "custom_metadata", None)
        person_stamp.set_current(person_stamp.of_run(metadata, session.user_id, session.app_name, session.id))
        if isinstance(metadata, dict):
            metadata.pop(person_stamp.METADATA_KEY, None)

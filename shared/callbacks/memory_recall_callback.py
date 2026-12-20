"""
Memory per person, recall on ADK (#555, step 1.2): before a model call, the root agent's
memories of the person the run is with go into the system instruction
(shared/utils/person_memory.py). Sub-agents get their root agent's.

It runs after the RBAC and input-guardrail callbacks, which end the chain when they
answer instead of the model. The memories are read once per invocation: a run's further
model calls, its tool rounds and sub-agents, reuse the block.
"""

import asyncio
import logging
from collections import OrderedDict
from typing import Any, Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse

logger = logging.getLogger(__name__)

# invocation id -> the block (None: nothing to add). Bounded: an entry is only needed
# while its invocation runs.
_recalled: "OrderedDict[str, Optional[str]]" = OrderedDict()
_MAX_RECALLED = 1024


def _query(callback_context: CallbackContext, llm_request: LlmRequest) -> str:
    """The person's latest message, as the model sees it (after an input guardrail's
    redaction), else as they sent it."""
    for content in reversed(llm_request.contents or []):
        if content.role == "user":
            text = " ".join(p.text for p in (content.parts or []) if getattr(p, "text", None))
            if text.strip():
                return text
    user_content = callback_context.user_content
    return " ".join(p.text for p in (user_content.parts or []) if getattr(p, "text", None)) \
        if user_content else ""


def _root_name(callback_context: CallbackContext) -> Optional[str]:
    agent: Any = callback_context._invocation_context.agent
    return getattr(getattr(agent, "root_agent", agent), "name", None)


async def memory_recall_callback(callback_context: CallbackContext,
                                 llm_request: LlmRequest) -> Optional[LlmResponse]:
    """Adds the person's profile (user_profile_callback), then the memories block, to
    the request's system instruction. Never answers instead of the model; a failure
    leaves the request as it was."""
    from ..utils import person_memory
    from ..utils.end_users import of_metadata
    from .user_profile_callback import user_profile_context_callback

    await user_profile_context_callback(callback_context, llm_request)
    try:
        person = of_metadata(getattr(callback_context.run_config, "custom_metadata", None))
        if not person_memory.is_person(person):
            return None
        invocation_id = callback_context.invocation_id
        if invocation_id in _recalled:
            block = _recalled[invocation_id]
        else:
            block = await asyncio.to_thread(person_memory.recall_block, _root_name(callback_context),
                                            person, _query(callback_context, llm_request),
                                            callback_context.user_id)
            _recalled[invocation_id] = block
            while len(_recalled) > _MAX_RECALLED:
                _recalled.popitem(last=False)
        if block:
            llm_request.append_instructions([block])
    except Exception as e:
        logger.warning(f"Memories not added to the model call: {e}")
    return None

"""
User profile callback for automatically injecting user profile data into agent context.

This callback runs before model execution to add the person's profile to the agent's
system instruction, so the agent has it without calling get_user_profile(). Only an
agent with the profile tools, or a sub-agent whose root agent has them, is given the
profile (tool_config.user_profile). The profile is facts per workspace
(documents/design/profile-facts.md).
"""

import logging
from collections import OrderedDict
from typing import Optional
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from ..utils.context_values import user_id_of as _get_user_id

logger = logging.getLogger(__name__)

# invocation id -> the profile block (None: nothing to add). Bounded: an entry is only
# needed while its invocation runs.
_given: "OrderedDict[str, Optional[str]]" = OrderedDict()
_MAX_GIVEN = 1024


def _given_profile(callback_context: CallbackContext) -> bool:
    """Whether the agent of this call, or its root agent, has the profile tools."""
    from ..utils.tools.user_profile_tools import has_profile_tools
    agent = callback_context._invocation_context.agent
    return has_profile_tools(agent) or has_profile_tools(getattr(agent, "root_agent", None))


def user_profile_context_callback(
    callback_context: CallbackContext,
    llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """
    Adds the person's profile to the system instruction of an agent with the profile
    tools, or of a sub-agent whose root has them: their profile facts in the agent's
    workspace, the best for their latest message first, then the text written before 2.5
    (person_memory.profile_block_of_run). Read once per invocation. Never answers instead
    of the model; a failure leaves the request as it was.
    """
    try:
        if not _given_profile(callback_context):
            return None
        invocation_id = callback_context.invocation_id
        if invocation_id in _given:
            block = _given[invocation_id]
        else:
            from ..utils import person_memory
            from ..utils.end_users import of_metadata
            from .memory_recall_callback import _query, _root_name
            person = of_metadata(getattr(callback_context.run_config, "custom_metadata", None))
            block = person_memory.profile_block_of_run(
                _root_name(callback_context), person, _query(callback_context, llm_request),
                _get_user_id(callback_context))
            _given[invocation_id] = block
            while len(_given) > _MAX_GIVEN:
                _given.popitem(last=False)
        if block:
            llm_request.append_instructions([block])
    except Exception as e:
        logger.error(f"Error adding the user profile to the model call: {e}", exc_info=True)
    return None


def combined_user_profile_and_rbac_callback(
    callback_context: CallbackContext, 
    llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """
    Combined callback that:
    1. Captures model name
    2. Injects user profile into context
    3. Performs RBAC check
    
    This ensures user profile is available and all necessary checks are performed.
    
    Args:
        callback_context: The callback context
        llm_request: The LLM request being processed
        
    Returns:
        LlmResponse if access denied, None to continue normally
    """
    # First capture model name (always needed for token tracking)
    try:
        from .token_usage_callback import capture_model_name_callback
        capture_model_name_callback(callback_context, llm_request)
    except Exception as e:
        logger.warning(f"Error in token usage callback: {e}")
    
    # Then inject user profile
    try:
        user_profile_context_callback(callback_context, llm_request)
    except Exception as e:
        logger.warning(f"Error in user profile callback: {e}")
    
    # Then perform RBAC check
    try:
        from .rbac_callback import rbac_before_model_callback
        rbac_response = rbac_before_model_callback(callback_context, llm_request)
        if rbac_response:
            return rbac_response  # Access denied
    except Exception as e:
        # A check that could not run has not granted access
        logger.error(f"Error in RBAC callback: {e}")
        from .rbac_callback import _create_access_denied_response
        return _create_access_denied_response(
            "Access could not be verified. Please try again.", "unknown",
            getattr(callback_context, "agent_name", None) or "unknown")

    # Finally run input guardrails (PII, prompt injection, content policy, etc.)
    try:
        from .guardrail_callback import guardrail_before_model_callback
        guardrail_response = guardrail_before_model_callback(callback_context, llm_request)
        if guardrail_response:
            return guardrail_response  # Blocked by guardrail
    except Exception as e:
        logger.warning(f"Error in guardrail before_model callback: {e}")

    return None


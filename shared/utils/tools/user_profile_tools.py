"""
User profile tools for agents to read and update user profile data.

This module provides tools for agents to:
- Read user profile data for personalization
- Update user profile data when learning new information about the user
"""

import json
import logging
from typing import Dict, Any, List, Optional, Tuple
from google.adk.tools.tool_context import ToolContext
from ..user_service import get_user_service
from ..context_values import user_id_of as _get_user_id_from_context

logger = logging.getLogger(__name__)


def get_user_profile(tool_context: ToolContext = None) -> str:
    """
    Get the current user's profile data.
    
    This tool allows the agent to retrieve the user's profile information
    for personalization purposes. The profile data is automatically retrieved
    for the current user based on the session context.
    
    Args:
        tool_context: Tool context (automatically provided by ADK)
    
    Returns:
        User profile data as text, or a message if no profile exists
    """
    try:
        user_id = _get_user_id_from_context(tool_context)
        if not user_id:
            return "Error: Unable to determine user ID from context"
        
        user_service = get_user_service()
        profile_data = user_service.get_user_profile(user_id)
        
        if profile_data:
            return f"User Profile:\n\n{profile_data}"
        else:
            return "No profile data available for this user."
    
    except Exception as e:
        logger.error(f"Error getting user profile: {e}", exc_info=True)
        return f"Error retrieving user profile: {str(e)}"


def update_user_profile(
    profile_data: str,
    tool_context: ToolContext = None
) -> str:
    """
    Save the current user's profile: facts the user stated about themselves.

    Use this only for what the user said about themselves in this conversation: their
    name, role, background, skills, preferences or goals. Do not infer facts from a
    question or a task. A question about a club, a job or a lesson does not mean the
    user belongs to it or holds a role in it. When you are not sure the user meant a
    fact about themselves, don't save it, or ask them first.

    Include everything already in the profile together with the new facts, as clear,
    structured text that can be read in later conversations.

    Args:
        profile_data: The complete profile data to save (as text). Should be well-formatted
                     and include ALL relevant information about the user, merging new information
                     with existing profile data.
        tool_context: Tool context (automatically provided by ADK)
    
    Returns:
        Success message or error description
    """
    try:
        user_id = _get_user_id_from_context(tool_context)
        if not user_id:
            return "Error: Unable to determine user ID from context"
        
        if not profile_data or not profile_data.strip():
            return "Error: Profile data cannot be empty"

        profile_data, refused = _checked(profile_data.strip(), tool_context)
        if refused:
            return f"Not saved: {refused}. The profile was kept as it was."

        user_service = get_user_service()
        success = user_service.update_user_profile(user_id, profile_data)
        
        if success:
            return f"Successfully updated user profile. The profile now contains:\n\n{profile_data}"
        else:
            return "Error: Failed to update user profile. Please try again."
    
    except Exception as e:
        logger.error(f"Error updating user profile: {e}", exc_info=True)
        return f"Error updating user profile: {str(e)}"


def _checked(profile_data: str, tool_context: Any) -> Tuple[str, Optional[str]]:
    """The profile as it may be stored and None, or why it may not be: the same checks as a
    fact long-term memory keeps (person_memory.looks_like_secret, then the agent's output
    guardrails, which may redact it)."""
    from ..person_memory import looks_like_secret
    if looks_like_secret(profile_data):
        return profile_data, ("it holds what looks like a password, a card number or a key, "
                              "which a profile never keeps")
    agent = _agent_config(getattr(tool_context, "agent_name", None))
    if agent is None or not agent.guardrail_config:
        return profile_data, None
    from ..context_values import context_values
    from ..memory_extraction import guarded_text
    try:
        guarded = guarded_text(agent, profile_data, context_values(tool_context)[2])
    except Exception as e:
        logger.warning("Profile not saved: the guardrails of %s did not load: %s", agent.name, e)
        return profile_data, "the agent's guardrails could not be checked"
    if guarded is None or looks_like_secret(guarded):
        return profile_data, "the agent's guardrails blocked it"
    return guarded, None


def _agent_config(agent_name: Optional[str]) -> Any:
    """The agent's row, or None (no name, no database, or an agent only in code)."""
    if not agent_name:
        return None
    from ..database_client import get_database_client
    from ..models import AgentConfig
    db_client = get_database_client()
    session = db_client.get_session() if db_client else None
    if session is None:
        return None
    try:
        agent = session.query(AgentConfig).filter(AgentConfig.name == agent_name).first()
        if agent is not None:
            session.expunge(agent)
        return agent
    finally:
        session.close()


PROFILE_TOOL_NAMES = frozenset({"get_user_profile", "update_user_profile"})


def profile_enabled(tool_config: Any) -> bool:
    """Whether a tool_config turns the profile tools on: "user_profile" true, or an
    object without "enabled": false."""
    config = _as_dict(tool_config)
    value = (config or {}).get("user_profile")
    if isinstance(value, dict):
        return value.get("enabled") is not False
    return value is True


def has_profile_tools(agent: Any) -> bool:
    """Whether an ADK agent was built with the profile tools."""
    for tool in getattr(agent, "tools", None) or ():
        if (getattr(tool, "name", None) or getattr(tool, "__name__", None)) in PROFILE_TOOL_NAMES:
            return True
    return False


def create_user_profile_tools_from_config(config: Dict[str, Any]) -> List[Any]:
    """
    Create user profile tools for agent.
    
    Args:
        config: Agent configuration dictionary containing tool_config with user_profile config
    
    Returns:
        List of user profile tools (get_user_profile and update_user_profile)
    """
    tools = []
    
    try:
        # Parse tool_config to get user_profile configuration
        tool_config = config.get('tool_config')
        if not tool_config:
            return []
        
        if isinstance(tool_config, str):
            import json
            tool_config_dict = json.loads(tool_config)
        else:
            tool_config_dict = tool_config
        
        if not profile_enabled(tool_config_dict):
            return []
        
        # Add both tools
        tools.append(get_user_profile)
        tools.append(update_user_profile)
        
        logger.info(f"Created user profile tools for agent {config.get('name', 'unknown')}")
        
    except Exception as e:
        logger.error(f"Error creating user profile tools: {e}", exc_info=True)
    
    return tools



# The migration that made the tools an option per agent: before it every agent had them
PROFILE_OPT_IN_MIGRATION = "071"


def _as_dict(tool_config: Any) -> Optional[Dict[str, Any]]:
    """A tool_config as a dict: {} when empty, None when it isn't a JSON object."""
    if not tool_config:
        return {}
    if isinstance(tool_config, dict):
        return tool_config
    if isinstance(tool_config, str):
        try:
            parsed = json.loads(tool_config)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def keep_agents_profile_choice(template_tool_config: Any, agent_tool_config: Any) -> Any:
    """
    A template's tool_config for an agent made from it, with the agent's user_profile
    value added when the template doesn't name one. Agents of a template that predates
    the option got "user_profile": true from V071; a template sync must neither list
    that as a change nor take it away. Returned in the form it came in.
    """
    if not template_tool_config:
        return template_tool_config  # a sync leaves the agent's tool_config as it is
    template = _as_dict(template_tool_config)
    agent = _as_dict(agent_tool_config)
    if template is None or not agent or "user_profile" not in agent or "user_profile" in template:
        return template_tool_config
    merged = {**template, "user_profile": agent["user_profile"]}
    return json.dumps(merged) if isinstance(template_tool_config, str) else merged


def snapshot_with_profile_tools(session: Any, snapshot: Dict[str, Any], saved_at: Any) -> Dict[str, Any]:
    """
    An agent version's snapshot to restore, with "user_profile": true added when the
    version was saved before V071, as V071 did to the agent: until then every agent had
    the tools, whatever its tool_config said.
    """
    tool_config = _as_dict(snapshot.get("tool_config"))
    if tool_config is None or "user_profile" in tool_config or saved_at is None:
        return snapshot
    from sqlalchemy import inspect, text
    if not inspect(session.get_bind()).has_table("schema_migrations"):
        return snapshot  # a database made from the models, not by the migrations
    applied_at = session.execute(text("SELECT applied_at FROM schema_migrations WHERE version = :v"),
                                 {"v": PROFILE_OPT_IN_MIGRATION}).scalar()
    if applied_at is None:
        return snapshot
    if isinstance(applied_at, str):
        from datetime import datetime
        applied_at = datetime.fromisoformat(applied_at)
    # Both are UTC; one may carry its zone and the other not
    if saved_at.replace(tzinfo=None) >= applied_at.replace(tzinfo=None):
        return snapshot
    return {**snapshot, "tool_config": json.dumps({**tool_config, "user_profile": True})}

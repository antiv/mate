"""
User profile tools for agents to read and update user profile data.

This module provides tools for agents to:
- Read user profile data for personalization
- Update user profile data when learning new information about the user
"""

import logging
from typing import Dict, Any, List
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
        
        user_service = get_user_service()
        success = user_service.update_user_profile(user_id, profile_data.strip())
        
        if success:
            return f"Successfully updated user profile. The profile now contains:\n\n{profile_data.strip()}"
        else:
            return "Error: Failed to update user profile. Please try again."
    
    except Exception as e:
        logger.error(f"Error updating user profile: {e}", exc_info=True)
        return f"Error updating user profile: {str(e)}"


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
        
        # true, or an object without "enabled": false
        user_profile_config = tool_config_dict.get('user_profile')
        if isinstance(user_profile_config, dict):
            if user_profile_config.get('enabled') is False:
                return []
        elif user_profile_config is not True:
            return []
        
        # Add both tools
        tools.append(get_user_profile)
        tools.append(update_user_profile)
        
        logger.info(f"Created user profile tools for agent {config.get('name', 'unknown')}")
        
    except Exception as e:
        logger.error(f"Error creating user profile tools: {e}", exc_info=True)
    
    return tools


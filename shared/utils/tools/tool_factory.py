"""
Tool Factory for creating and managing agent tools.

This factory provides centralized creation of various tool types including
MCP tools, Google services, and custom functions.
"""

import json
import logging
import os
from typing import Dict, List, Any, Optional

from .. import sandbox
from ..platform_only import FEATURE_CODE, FEATURE_SERVER_CREDENTIALS, SERVER_CREDENTIAL_TOOLS, may_use

logger = logging.getLogger(__name__)


class ToolFactory:
    """Factory class for creating agent tools based on configuration."""
    
    def __init__(self):
        """Initialize the tool factory."""
        self._tool_creators = {
            'mcp': self._create_mcp_tools,
            'google_search': self._create_google_search_tools,
            'google_drive': self._create_google_drive_tools,
            'cv_tools': self._create_cv_tools,
            'image_tools': self._create_image_tools,
            'supabase_storage': self._create_supabase_storage_tools,
            'custom_functions': self._create_custom_function_tools,
            'memory_blocks': self._create_memory_blocks_tools,
            'file_search': self._create_file_search_tools,
            'knowledge': self._create_knowledge_tools,
            'user_profile': self._create_user_profile_tools,
            'handoff': self._create_handoff_tools,
            'code_executor': self._create_code_executor_tools,
            'image_data_extraction': self._create_image_data_extraction_tools,
            'image_editing': self._create_image_editing_tools,
            'browser': self._create_browser_tools,
            'google_calendar': self._create_google_calendar_tools,
            'shop': self._create_shop_tools,
            'mystery_gm': self._create_mystery_gm_tools,
            'mystery_character': self._create_mystery_character_tools,
            'subagent_delegation': self._create_subagent_delegation_tools,
            'docs': self._create_docs_tools,
            'skills': self._create_skills_tools,
        }
    
    def create_tools(self, config: Dict[str, Any]) -> List[Any]:
        """
        Create tools based on agent configuration.
        
        Args:
            config: Agent configuration dictionary containing:
                - mcp_command: Command for MCP server (e.g., 'npx')
                - mcp_args: JSON array of command arguments
                - mcp_env: JSON object of environment variables
                - tool_config: JSON string with tool configuration
        
        Returns:
            List of created tools
        """
        tools = []
        
        # Create MCP tools if configured
        if config.get('mcp_servers_config'):
            mcp_tools = self._create_mcp_tools(config)
            tools.extend(mcp_tools)
        
        # Parse tool_config for additional tools
        tool_config = config.get('tool_config')
        if tool_config:
            try:
                tool_config_dict = json.loads(tool_config)
                
                for tool_type, tool_config_value in tool_config_dict.items():
                    if tool_type in self._tool_creators and tool_config_value is not None:
                        if (tool_type in SERVER_CREDENTIAL_TOOLS
                                and not may_use(FEATURE_SERVER_CREDENTIALS, config.get('name'),
                                                config.get('project_id'))):
                            # The installation's credentials, shared by every workspace
                            logger.error("Refusing %s to agent %s: its workspace may not use the "
                                         "server's credentials (shared/utils/platform_only.py)",
                                         tool_type, config.get('name'))
                            continue
                        creator = self._tool_creators[tool_type]
                        if tool_type == 'custom_functions':
                            # Custom functions expect a list and config
                            created_tools = creator(tool_config_value, config)
                        else:
                            # Other tools expect boolean config
                            created_tools = creator(config)
                        tools.extend(created_tools)
                    elif tool_type == 'create_agent' and tool_config_value is not None:
                        # Handle create_agent, delete_agent, update_agent, read_agent, and list_model_groups tools separately
                        try:
                            from .create_agent_tool import (
                                create_agent, delete_agent, list_model_groups, read_agent, update_agent,
                            )
                            # Check if already added to avoid duplicates
                            existing_tool_names = {getattr(t, "__name__", str(t)) for t in tools}
                            if "create_agent" not in existing_tool_names:
                                tools.append(create_agent)
                                logger.debug(f"Added create_agent tool to agent {config.get('name', 'unknown')}")
                            if "delete_agent" not in existing_tool_names:
                                tools.append(delete_agent)
                                logger.debug(f"Added delete_agent tool to agent {config.get('name', 'unknown')}")
                            if "update_agent" not in existing_tool_names:
                                tools.append(update_agent)
                                logger.debug(f"Added update_agent tool to agent {config.get('name', 'unknown')}")
                            if "read_agent" not in existing_tool_names:
                                tools.append(read_agent)
                                logger.debug(f"Added read_agent tool to agent {config.get('name', 'unknown')}")
                            if "list_model_groups" not in existing_tool_names:
                                tools.append(list_model_groups)
                                logger.debug(f"Added list_model_groups tool to agent {config.get('name', 'unknown')}")
                        except Exception as e:
                            logger.warning(f"Failed to add agent management tools: {e}")
                        
            except json.JSONDecodeError:
                logger.warning(f"Invalid JSON in tool_config for agent {config.get('name', 'unknown')}")
        
        # Wrap tools with tracing when enabled
        agent_name = config.get("name")
        try:
            from shared.utils.tracing.tool_wrapper import wrap_tool_with_tracing
            tools = [wrap_tool_with_tracing(t, agent_name) for t in tools]
        except Exception as e:
            logger.debug("Tool tracing wrap skipped: %s", e)

        # Offload sync tools to worker threads so they don't block the event loop
        try:
            from .async_tool_adapter import to_thread_tool
            tools = [to_thread_tool(t) for t in tools]
        except Exception as e:
            logger.warning("Sync-tool thread offload skipped: %s", e)

        # Wrap named tools with ADK confirmation (human-in-the-loop approval)
        tools = self._apply_confirmation_wrapping(tools, config)

        return tools

    def _apply_confirmation_wrapping(self, tools: List[Any], config: Dict[str, Any]) -> List[Any]:
        """
        Make the tools listed in tool_config['require_confirmation'] pause the
        invocation and wait for approval before they run, an MCP server's too.
        """
        tool_config = config.get('tool_config')
        if not tool_config:
            return tools
        try:
            tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
        except (json.JSONDecodeError, TypeError):
            return tools
        if not isinstance(tool_config_dict, dict):
            return tools

        from ..approval_config import parse
        from .confirmation import apply_confirmation
        approvals = parse(tool_config_dict)
        return apply_confirmation(tools, approvals.tools, config.get('name', 'unknown'), approvals.rules)

    def _create_mcp_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create MCP tools using the specialized MCP tools module."""
        from .mcp_tools import create_mcp_tools_from_config
        return create_mcp_tools_from_config(config)
    
    def _create_google_search_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create Google Search tools using the specialized Google tools module."""
        from .google_tools import create_google_search_tools_from_config
        return create_google_search_tools_from_config(config)
    
    def _create_google_drive_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create Google Drive tools using the specialized Google tools module."""
        from .google_tools import create_google_drive_tools_from_config
        return create_google_drive_tools_from_config(config)
    
    def _create_cv_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create CV tools using the specialized CV tools module."""
        from .cv_tools import create_cv_tools_from_config
        return create_cv_tools_from_config(config)

    def _create_supabase_storage_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create Supabase storage tools from configuration."""
        from .supabase_tools import create_supabase_storage_tools_from_config
        return create_supabase_storage_tools_from_config(config)

    def _create_image_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create image generation tools using the specialized image tools module."""
        from .image_tools import create_image_tools_from_config
        return create_image_tools_from_config(config)

    def _create_custom_function_tools(self, custom_functions: List[str], config: Dict[str, Any]) -> List[Any]:
        """Create custom function tools using the specialized custom tools module."""
        from .custom_tools import create_custom_function_tools
        agent_name = config.get('name', 'unknown')
        return create_custom_function_tools(custom_functions, agent_name)

    def _create_memory_blocks_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create local memory blocks tools (DB-backed, project-scoped)."""
        from .memory_blocks_tools import create_memory_blocks_tools_from_config
        return create_memory_blocks_tools_from_config(config)
    
    def _create_knowledge_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Search the project's knowledge sources; each result names its source, title and link."""
        from .knowledge_tools import create_knowledge_tools_from_config
        return create_knowledge_tools_from_config(config)

    def _create_skills_tools(self, config: Dict[str, Any]) -> List[Any]:
        """The workspace's skills the agent's tool_config names, as ADK's SkillToolset."""
        from .skill_tools import create_skill_tools_from_config
        return create_skill_tools_from_config(config)

    def _create_docs_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Search and read MATE's own documentation; non-admins see only the user guides."""
        from .docs_tools import create_docs_tools_from_config
        return create_docs_tools_from_config(config)

    def _create_file_search_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create File Search tools using the specialized file search tools module."""
        from .file_search_tools import create_file_search_tools_from_config
        return create_file_search_tools_from_config(config)
    
    def _create_user_profile_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create user profile tools using the specialized user profile tools module."""
        from .user_profile_tools import create_user_profile_tools_from_config
        return create_user_profile_tools_from_config(config)

    def _create_handoff_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create handoff_to_human when tool_config.handoff turns it on."""
        from .handoff_tools import create_handoff_tools_from_config
        return create_handoff_tools_from_config(config)

    def _create_code_executor_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create code executor tools (Python & shell execution).

        Refused to an agent outside the default workspace, which a platform
        administrator can't enable per workspace yet (shared/utils/platform_only.py).
        Refused when the agent is reachable through a widget key: on the server the
        executor is not a sandbox, so handing it to an agent anonymous site visitors can
        prompt grants them shell access to the host. A key counts whether or not it is
        active — deactivating one is a dashboard toggle that can be flipped back
        without touching the agent, so an inactive key is still exposure waiting to
        happen. Delete the key, or set MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET=true.
        """
        where = sandbox.run_in(config.get('tool_config'))
        if where is None or not self.code_executor_allowed(config):
            return []
        if where == sandbox.SERVER:
            logger.warning("Agent '%s' runs code on the server, where it can read the server's keys, and with "
                           "them people's connected accounts. Its page can move it to the sandbox.",
                           config.get('name'))
        from .code_executor_tools import create_code_executor_tools_from_config
        return create_code_executor_tools_from_config(config)

    @classmethod
    def code_executor_allowed(cls, config: Dict[str, Any]) -> bool:
        """Whether this agent may run code: its workspace has FEATURE_CODE, no widget key and
        no client app reaches it, and the installation has a sandbox when it runs there. The
        code executor and a skill's scripts
        (skill_tools.scripts_allowed) both ask."""
        agent_name = config.get('name')
        if not may_use(FEATURE_CODE, agent_name, config.get('project_id')):
            logger.error(
                "Refusing code_executor for agent '%s': a platform administrator hasn't "
                "enabled code for its workspace (shared/utils/platform_only.py).", agent_name)
            return False
        if agent_name and cls._agent_has_widget_key(agent_name):
            logger.error(
                "Refusing code_executor for agent '%s': it, or an agent above it, has a widget "
                "API key, which would give anonymous visitors shell access to the host. Delete the "
                "widget key or set MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET=true to override.",
                agent_name,
            )
            return False
        if agent_name and cls._agent_in_client_app(agent_name):
            logger.error(
                "Refusing code_executor for agent '%s': a client app calls it, or an agent "
                "above it, with a key anyone can take out of the app. Remove the agent from "
                "the app under App keys.", agent_name)
            return False
        if sandbox.run_in(config.get('tool_config')) == sandbox.SANDBOX and not sandbox.installed():
            logger.error(
                "Refusing code_executor for agent '%s': its code runs in the sandbox, and this "
                "installation has none (docs/dev/sandbox.md).", agent_name)
            return False
        return True

    @staticmethod
    def _agent_in_client_app(agent_name: str) -> bool:
        """True when a client app may call this agent or an agent above it (client_apps.py).
        Whether the app has a key doesn't matter: one is a click away. Fails closed, as
        _agent_has_widget_key does."""
        session = None
        try:
            from ..client_apps import reached_by_app
            from ..database_client import get_database_client
            session = get_database_client().get_session()
            return reached_by_app(session, agent_name)
        except Exception as e:
            logger.error("code_executor client-app check failed (%s); refusing the tool", e)
            return True
        finally:
            if session is not None:
                session.close()

    @staticmethod
    def _agent_has_widget_key(agent_name: str) -> bool:
        """True when a widget API key points at this agent or an agent above it (its
        parents, a graph it is a node of), and the override is off.

        Fails closed: if the check itself cannot run, the tool is refused rather
        than granted, since the whole point is to not hand out shell access by
        accident.
        """
        if os.getenv('MATE_ALLOW_CODE_EXECUTOR_ON_WIDGET', '').strip().lower() in ('1', 'true', 'yes'):
            return False
        try:
            from ..database_client import get_database_client
            from ..models import WidgetApiKey
            from ..workspaces import agents_above
            db_client = get_database_client()
            if not db_client:
                logger.error("code_executor widget-exposure check: no database client; refusing the tool")
                return True
            session = db_client.get_session()
            if not session:
                logger.error("code_executor widget-exposure check: no database session; refusing the tool")
                return True
            try:
                return session.query(WidgetApiKey.id).filter(
                    WidgetApiKey.agent_name.in_(agents_above(session, agent_name))
                ).first() is not None
            finally:
                session.close()
        except Exception as e:
            logger.error("code_executor widget-exposure check failed (%s); refusing the tool", e)
            return True

    def _create_image_editing_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create edit_image, which changes an existing image (LiteLLM image edit)."""
        from .image_tools import create_image_editing_tools_from_config
        return create_image_editing_tools_from_config(config)

    def _create_image_data_extraction_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create image data extraction (vision) tools."""
        from .image_tools import create_image_data_extraction_tools_from_config
        return create_image_data_extraction_tools_from_config(config)

    def _create_google_calendar_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create Google Calendar tools (check availability, list/create events)."""
        from .google_calendar_tools import create_google_calendar_tools_from_config
        return create_google_calendar_tools_from_config(config)

    def _create_browser_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create native browser automation tools."""
        from .browser_tools import create_browser_tools_from_config
        return create_browser_tools_from_config(config)

    def _create_shop_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create native e-commerce shop tools (multi-user, session-scoped cart)."""
        from .shop_tools import create_shop_tools_from_config
        return create_shop_tools_from_config(config)

    def _create_mystery_gm_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create mystery-game game-master tools (case brief, evidence, accusation, generation)."""
        from .mystery_game import create_mystery_gm_tools_from_config
        return create_mystery_gm_tools_from_config(config)

    def _create_mystery_character_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create the mystery-game suspect character-sheet tool."""
        from .mystery_game import create_mystery_character_tools_from_config
        return create_mystery_character_tools_from_config(config)

    def _create_subagent_delegation_tools(self, config: Dict[str, Any]) -> List[Any]:
        """Create dynamic runtime subagent delegation tools."""
        from .subagent_delegation_tool import create_subagent_delegation_tools_from_config
        return create_subagent_delegation_tools_from_config(config)
    
    
    def get_available_tool_types(self) -> List[str]:
        """
        Get list of available tool types.
        
        Returns:
            List of available tool type names
        """
        return list(self._tool_creators.keys())
    
    def register_tool_creator(self, tool_type: str, creator_func) -> None:
        """
        Register a new tool creator function.
        
        Args:
            tool_type: Name of the tool type
            creator_func: Function that creates tools of this type
        """
        self._tool_creators[tool_type] = creator_func
        logger.info(f"Registered tool creator for type: {tool_type}")


# Global instance for easy access
_tool_factory = None

def get_tool_factory() -> ToolFactory:
    """Get the global tool factory instance."""
    global _tool_factory
    if _tool_factory is None:
        _tool_factory = ToolFactory()
    return _tool_factory

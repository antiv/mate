"""
Agent Manager for initializing and managing agents from database configuration.

This module handles:
- Loading agent configurations from the database
- Initializing root agents and their subagents recursively
- Managing agent hierarchies
"""

import json
import logging
import os
from contextvars import ContextVar
from typing import Dict, List, Optional, Any, Tuple, Type
from google.adk.planners import BuiltInPlanner, PlanReActPlanner
from google.adk import Workflow
from google.adk.agents import LlmAgent
from google.adk.events.event import Event
from google.genai import types
from sqlalchemy.orm import Session
from pydantic import BaseModel, ValidationError, create_model
from .agent_cleanup import may_name_as_parent
from .database_client import get_database_client
from .model_groups import group_of
from .models import DEFAULT_WORKSPACE_ID, AgentConfig, Project
from .workspaces import agent_workspace

logger = logging.getLogger(__name__)


def _takes_client_tools(tool_config: Any) -> bool:
    """Whether a tool_config has "client_tools": true (server/client_tools.py)."""
    try:
        config = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
    except ValueError:
        return False
    return isinstance(config, dict) and config.get('client_tools') is True


def json_schema_to_pydantic_model(schema: dict, model_name: str) -> Type[BaseModel]:
    """
    Convert a JSON schema to a Pydantic model dynamically.
    
    Args:
        schema: JSON schema dictionary
        model_name: Name for the generated Pydantic model
        
    Returns:
        A Pydantic model class
    """
    if not isinstance(schema, dict) or schema.get('type') != 'object':
        raise ValueError(f"Schema must be an object type, got: {schema.get('type', 'unknown')}")
    
    fields = {}
    properties = schema.get('properties', {})
    required_fields = set(schema.get('required', []))
    
    for field_name, field_schema in properties.items():
        field_type = _get_pydantic_field_type(field_schema)
        is_required = field_name in required_fields
        
        if is_required:
            fields[field_name] = (field_type, ...)
        else:
            fields[field_name] = (Optional[field_type], None)
    
    return create_model(model_name, **fields)


def _get_pydantic_field_type(field_schema: dict) -> Type:
    """Convert JSON schema field type to Pydantic type."""
    field_type = field_schema.get('type', 'string')
    
    if field_type == 'string':
        return str
    elif field_type == 'integer':
        return int
    elif field_type == 'number':
        return float
    elif field_type == 'boolean':
        return bool
    elif field_type == 'array':
        items_schema = field_schema.get('items', {})
        item_type = _get_pydantic_field_type(items_schema)
        return List[item_type]
    elif field_type == 'object':
        # For nested objects, we could recursively create models, but for simplicity,
        # we'll use Dict[str, Any] for now
        return Dict[str, Any]
    else:
        # Default to Any for unknown types
        return Any


class SchemaAgent(LlmAgent):
    """An agent with an output_schema. ADK reads its final text as that schema to keep it
    in the state, and fails the run when it can't: a guardrail's notice is kept as text."""

    def _LlmAgent__maybe_save_output_to_state(self, event: Event) -> None:
        from ..callbacks.guardrail_callback import GUARDRAIL_MARKER
        try:
            super()._LlmAgent__maybe_save_output_to_state(event)
        except ValidationError:
            if not (event.custom_metadata or {}).get(GUARDRAIL_MARKER):
                raise
            event.actions.state_delta[self.output_key] = "".join(
                part.text or "" for part in event.content.parts if not part.thought)


# The graphs whose nodes are being built, the outermost first (AgentManager._build_node)
_graphs_being_built: ContextVar[Tuple[str, ...]] = ContextVar("graphs_being_built", default=())


class GraphWorkflow(Workflow):
    sub_agents: list = []
    max_iterations: Optional[int] = None


class AgentManager:
    """Manages agent initialization and configuration from database."""
    
    def __init__(self):
        self.db_client = get_database_client()
        self.initialized_agents: Dict[str, Any] = {}
        self.last_error: Optional[str] = None
    
    def get_session(self) -> Optional[Session]:
        """Get database session."""
        return self.db_client.get_session()
    
    def get_projects(self) -> List[Project]:
        """Return all projects."""
        session = self.get_session()
        if not session:
            logger.error("Failed to get database session")
            return []
        
        try:
            return session.query(Project).order_by(Project.name.asc()).all()
        except Exception as err:
            logger.error(f"Error fetching projects: {err}")
            return []
        finally:
            session.close()
    
    def get_agents_by_project(self, project_id: int, include_disabled: bool = False) -> List[AgentConfig]:
        """Return agents scoped to a project."""
        session = self.get_session()
        if not session:
            logger.error("Failed to get database session")
            return []
        
        try:
            query = session.query(AgentConfig).filter(AgentConfig.project_id == project_id)
            if not include_disabled:
                query = query.filter(AgentConfig.disabled.is_(False))
            return query.all()
        except Exception as err:
            logger.error(f"Error fetching agents for project {project_id}: {err}")
            return []
        finally:
            session.close()
    
    def get_root_agent_by_name(self, name: str, project_id: Optional[int] = None) -> Optional[AgentConfig]:
        """Get agent configuration by name (any type can be used as root)."""
        session = self.get_session()
        if not session:
            logger.error("Failed to get database session")
            return None
        
        try:
            query = session.query(AgentConfig).filter(
                AgentConfig.name == name,
                AgentConfig.disabled.is_(False)
            )
            if project_id is not None:
                query = query.filter(AgentConfig.project_id == project_id)
            return query.first()
        except Exception as e:
            logger.error(f"Error fetching agent {name}: {e}")
            return None
        finally:
            session.close()
    
    def get_subagents(self, parent_name: str) -> List[AgentConfig]:
        """Get all subagents for a given parent agent, in the parent's workspace (D1):
        a name can't link two workspaces. A parent with no config (a hardcoded agent)
        belongs to the default workspace."""
        session = self.get_session()
        if not session:
            logger.error("Failed to get database session")
            return []
        
        try:
            workspace_id = agent_workspace(session, parent_name) or DEFAULT_WORKSPACE_ID
            # Agents that may list parent_name in their parent_agents JSON array,
            # checked exactly below
            subagents = session.query(AgentConfig).join(
                Project, AgentConfig.project_id == Project.id).filter(
                may_name_as_parent(parent_name),
                AgentConfig.disabled.is_(False),
                Project.workspace_id == workspace_id,
            ).all()
            
            # Filter to ensure exact matches (in case of partial string matches)
            exact_matches = []
            for agent in subagents:
                if parent_name in agent.get_parent_agents():
                    exact_matches.append(agent)
            
            return exact_matches
        except Exception as e:
            logger.error(f"Error fetching subagents for {parent_name}: {e}")
            return []
        finally:
            session.close()
    
    def get_parent_agents(self, agent_name: str) -> List[str]:
        """Get all parent agents for a given agent."""
        session = self.get_session()
        if not session:
            logger.error("Failed to get database session")
            return []
        
        try:
            agent = session.query(AgentConfig).filter(
                AgentConfig.name == agent_name,
                AgentConfig.disabled.is_(False)
            ).first()
            
            if agent:
                return agent.get_parent_agents()
            return []
        except Exception as e:
            logger.error(f"Error fetching parent agents for {agent_name}: {e}")
            return []
        finally:
            session.close()
    
    
    def _same_workspace(self, agent_name: str, other_name: str) -> bool:
        """Whether the two agents are of one workspace. An agent with no config (hardcoded)
        is the installation's: of one with another such agent only. False without a database."""
        session = self.get_session()
        if not session:
            return False
        try:
            return agent_workspace(session, agent_name) == agent_workspace(session, other_name)
        finally:
            session.close()

    def _build_node(self, graph_name: str, node_config: AgentConfig) -> Any:
        """An agent that a graph names as a node without being its parent, built from its
        config. ValueError when it can't be, or when it leads back to the graph."""
        above = _graphs_being_built.get()
        if node_config.name == graph_name or node_config.name in above or graph_name in above:
            raise ValueError(f"Node '{node_config.name}' of graph agent {graph_name} leads back to the graph")
        token = _graphs_being_built.set(above + (graph_name,))
        try:
            node = self._initialize_agent_with_subagents(node_config)
        finally:
            _graphs_being_built.reset(token)
        if not node:
            raise ValueError(f"Node '{node_config.name}' of graph agent {graph_name} could not be built: "
                             f"{self.last_error}")
        return node

    def initialize_agent_from_config(self, config: AgentConfig, sub_agents: List[Any] = None) -> Any:
        """Initialize an agent from its configuration."""
        print(f"[AGENT_MANAGER] initialize_agent_from_config called for agent: {config.name}")
        logger.info(f"initialize_agent_from_config called for agent: {config.name}")
        try:
            # Parse allowed roles if present
            allowed_roles = []
            if config.allowed_for_roles:
                try:
                    allowed_roles = json.loads(config.allowed_for_roles)
                except json.JSONDecodeError:
                    logger.warning(f"Invalid JSON in allowed_for_roles for agent {config.name}")
            
            # Auto-configure File Search stores from database
            # Check if agent has any File Search stores assigned
            tool_config = config.tool_config
            from .tools.file_search_tools import add_assigned_stores
            try:
                tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
            except (json.JSONDecodeError, TypeError):
                tool_config_dict = None
            if not isinstance(tool_config_dict, dict):
                tool_config_dict = {}
            with_stores = add_assigned_stores(tool_config_dict, config.name, self.db_client)
            if with_stores is not tool_config_dict:
                tool_config = json.dumps(with_stores)
            
            # Create agent configuration dictionary
            agent_config = {
                'name': config.name,
                'type': config.type,
                'model_name': config.model_name,
                # The agent's own endpoint; without these, create_model_from_agent_config
                # falls back to the provider env vars and the endpoint is ignored
                'model_base_url': config.model_base_url,
                'model_api_key': config.model_api_key,
                'fallback_model': config.fallback_model,
                'description': config.description,
                'instruction': config.instruction,
                'mcp_servers_config': config.mcp_servers_config,
                'tool_config': tool_config,  # Use auto-configured tool_config
                'max_iterations': config.max_iterations,
                'parent_agents': config.get_parent_agents(),
                'expose_as_model': config.expose_as_model,
                'planner_config': config.planner_config,
                'generate_content_config': config.generate_content_config,
                'input_schema': config.input_schema,
                'output_schema': config.output_schema,
                'include_contents': config.include_contents,
                'guardrail_config': config.guardrail_config,
                'allowed_for_roles': allowed_roles,
                'project_id': config.project_id
            }
            
            # Initialize agent based on type
            if config.type in ["llm", "graph", "loop"]:
                agent = self._initialize_agent(agent_config, sub_agents)
            else:
                logger.error(f"Unknown agent type: {config.type}")
                return None
            
            if agent:
                self.initialized_agents[config.name] = agent
                logger.info(f"Successfully initialized agent: {config.name}")
                # Which config version answers, for the agent's spans (Trace Replay)
                from .agent_config_identity import record_for_row
                record_for_row(self.db_client, config, config.name)
            
            return agent
            
        except Exception as e:
            err_msg = f"Error initializing agent {config.name}: {e}"
            logger.error(err_msg)
            self.last_error = err_msg
            return None
    
    def _create_retry_config(self, retry_dict: Optional[dict]) -> Optional[Any]:
        """
        Create an ADK RetryConfig from a config dict, e.g.
        {"max_attempts": 3, "initial_delay": 1.0, "backoff_factor": 2.0}.
        """
        if not retry_dict or not isinstance(retry_dict, dict):
            return None
        try:
            from google.adk.workflow import RetryConfig
            return RetryConfig(**retry_dict)
        except Exception as e:
            logger.error(f"Invalid retry_config {retry_dict}: {e}")
            return None

    def _create_planner(self, planner_config: dict) -> Optional[Any]:
        """
        Create a planner instance based on configuration.
        
        Args:
            planner_config: Dictionary containing planner type and parameters
                Example for BuiltInPlanner:
                {
                    "type": "BuiltInPlanner",
                    "thinking_config": {
                        "include_thoughts": true,
                        "thinking_budget": 1024
                    }
                }
                Example for PlanReActPlanner:
                {
                    "type": "PlanReActPlanner"
                }
        
        Returns:
            Planner instance or None
        """
        if not planner_config:
            return None
        
        planner_type = planner_config.get('type')
        
        try:
            if planner_type == 'BuiltInPlanner':
                thinking_config_data = planner_config.get('thinking_config', {})
                thinking_config = types.ThinkingConfig(
                    include_thoughts=thinking_config_data.get('include_thoughts', True),
                    thinking_budget=thinking_config_data.get('thinking_budget', 1024)
                )
                return BuiltInPlanner(thinking_config=thinking_config)
            
            elif planner_type == 'PlanReActPlanner':
                return PlanReActPlanner()
            
            else:
                logger.warning(f"Unknown planner type: {planner_type}")
                return None
        except Exception as e:
            logger.error(f"Error creating planner: {e}")
            return None
    
    def _initialize_agent(self, config: Dict[str, Any], sub_agents: List[Any] = None) -> Any:
        """Initialize an agent of any type."""
        # Import here to avoid circular imports
        from google.adk.agents import Agent
        from .utils import create_model_from_agent_config
        from ..callbacks.token_usage_callback import log_token_usage_callback
        from ..callbacks.user_profile_callback import combined_user_profile_and_rbac_callback
        from ..callbacks.memory_recall_callback import memory_recall_callback
        from ..callbacks.guardrail_callback import guardrail_after_model_callback
        from ..callbacks.error_callback import record_model_error_callback

        try:
            agent_type = config.get('type', 'llm').lower()
            agent_name = config['name']
            description = config.get('description') or ''
            instruction = config.get('instruction') or ''
            sub_agents = sub_agents or []

            # ADK picks a sub-agent to delegate to by reading descriptions, so an
            # agent inside a tree with an empty one is reachable but never routed
            # to — silently, at delegation time. Surface it at build time instead.
            # A lone root agent delegates nowhere, so it is not worth a warning.
            if not description and (sub_agents or config.get('parent_agents')):
                logger.warning(
                    f"Agent '{agent_name}' has no description. ADK routes to sub-agents "
                    f"on their description, so a parent has nothing to delegate on here."
                )

            # Parse input_schema if present and convert to Pydantic model
            input_schema = None
            input_schema_config = config.get('input_schema')
            if input_schema_config:
                if isinstance(input_schema_config, str):
                    try:
                        schema_dict = json.loads(input_schema_config)
                    except json.JSONDecodeError:
                        logger.warning(f"Invalid JSON in input_schema for agent {agent_name}")
                        schema_dict = None
                else:
                    schema_dict = input_schema_config
                
                if schema_dict:
                    try:
                        # Convert JSON schema to Pydantic model
                        model_name = f"{agent_name.replace('_', '').title()}InputModel"
                        input_schema = json_schema_to_pydantic_model(schema_dict, model_name)
                        logger.debug(f"Converted input_schema to Pydantic model {model_name} for agent {agent_name}")
                    except Exception as e:
                        logger.warning(f"Failed to convert input_schema to Pydantic model for agent {agent_name}: {e}")
                        input_schema = None
            
            # Parse output_schema if present and convert to Pydantic model
            output_schema = None
            output_schema_config = config.get('output_schema')
            if output_schema_config:
                if isinstance(output_schema_config, str):
                    try:
                        schema_dict = json.loads(output_schema_config)
                    except json.JSONDecodeError:
                        logger.warning(f"Invalid JSON in output_schema for agent {agent_name}")
                        schema_dict = None
                else:
                    schema_dict = output_schema_config
                
                if schema_dict:
                    try:
                        # Convert JSON schema to Pydantic model
                        model_name = f"{agent_name.replace('_', '').title()}OutputModel"
                        output_schema = json_schema_to_pydantic_model(schema_dict, model_name)
                        logger.debug(f"Converted output_schema to Pydantic model {model_name} for agent {agent_name}")
                    except Exception as e:
                        logger.warning(f"Failed to convert output_schema to Pydantic model for agent {agent_name}: {e}")
                        output_schema = None
            
            print(f"[AGENT_MANAGER] Initializing agent {agent_name} (type: {agent_type})")
            logger.info(f"Initializing agent {agent_name} (type: {agent_type})")
            logger.debug(f"Original instruction length: {len(instruction)}")
            
            # Initialize tools using the tools module
            from .tools import ToolFactory
            tool_factory = ToolFactory()
            tools = tool_factory.create_tools(config)
            logger.info(f"Created {len(tools)} tools for agent {agent_name}")

            # A root agent exposed as an OpenAI model, or one whose tool_config has
            # "client_tools": true (/run_sse, server/client_tools.py), may additionally
            # be handed tools by whoever is calling it, declared per request. Only the
            # root gets them: a sub-agent must never hold more than its parent.
            if ((config.get('expose_as_model') or _takes_client_tools(config.get('tool_config')))
                    and not config.get('parent_agents')):
                try:
                    from google.adk.tools.base_toolset import BaseToolset

                    from .approval_config import parse as parse_approvals
                    from .tools.client_toolset import ClientToolset
                    reserved = {getattr(t, 'name', None) or getattr(t, '__name__', None)
                                for t in tools}
                    # The agent's require_confirmation applies to them too, by the declared name
                    tools = tools + [ClientToolset(reserved_names={r for r in reserved if r},
                                                   approvals=parse_approvals(config.get('tool_config')),
                                                   agent_name=agent_name,
                                                   own_toolsets=[t for t in tools if isinstance(t, BaseToolset)])]
                    logger.info(f"Agent {agent_name} accepts client-declared tools")
                except Exception as e:
                    logger.warning(f"Could not attach the client toolset to {agent_name}: {e}")
            
            # Create agent based on type
            if agent_type in ['graph']:
                from google.adk.workflow import START, Edge, FunctionNode, Workflow

                # Resolve edges from planner_config
                edges_config = None
                router_nodes_config = []
                planner_config = config.get('planner_config', {})
                if planner_config:
                    if isinstance(planner_config, str):
                        try:
                            planner_config = json.loads(planner_config)
                        except json.JSONDecodeError:
                            logger.error(f"Failed to parse planner_config JSON for graph agent {agent_name}: {planner_config}")
                            planner_config = {}

                    if isinstance(planner_config, dict):
                        edges_config = planner_config.get('edges')
                        router_nodes_config = planner_config.get('router_nodes', [])

                # Map subagents by name to their instances
                subagent_map = {}
                for sa in sub_agents or []:
                    if hasattr(sa, 'name'):
                        subagent_map[sa.name] = sa
                        parts = sa.name.rsplit('_', 1)
                        if len(parts) > 1:
                            subagent_map[parts[0]] = sa

                # Build declarative router nodes: read a session state key and emit a route
                def make_router(router_name: str, state_key: str, routes: list, default_route):
                    def router(ctx):
                        value = ctx.state.get(state_key)
                        if value is None:
                            # LLM subagent outputs land in state under "<agent_name>_output"
                            value = ctx.state.get(f"{state_key}_output")
                        text = str(value).strip().lower() if value is not None else ""
                        chosen = next(
                            (r for r in routes if text == str(r).strip().lower()),
                            None
                        )
                        if chosen is None:
                            chosen = next(
                                (r for r in routes if str(r).strip().lower() in text),
                                None
                            )
                        if chosen is None:
                            chosen = default_route
                        logger.info(f"Router {router_name}: state[{state_key}]={text!r} -> route {chosen!r}")
                        if chosen is not None:
                            ctx.route = chosen
                    router.__name__ = router_name
                    return router

                router_map = {}
                for rn in router_nodes_config:
                    rn_name = rn.get('name')
                    rn_state_key = rn.get('state_key')
                    if not rn_name or not rn_state_key:
                        raise ValueError(f"router_nodes entries require 'name' and 'state_key' (graph agent {agent_name})")
                    router_map[rn_name] = FunctionNode(
                        func=make_router(rn_name, rn_state_key, rn.get('routes', []), rn.get('default_route')),
                        name=rn_name
                    )

                named_nodes = {}

                def resolve_node(node_name: str):
                    if node_name == "START":
                        return START
                    if node_name in router_map:
                        return router_map[node_name]
                    if node_name in subagent_map:
                        return subagent_map[node_name]
                    if node_name in named_nodes:
                        return named_nodes[node_name]
                    node_config = self.get_root_agent_by_name(node_name)
                    if node_config and self._same_workspace(agent_name, node_name):
                        # Built with the graph, as its sub-agents are: one loaded earlier has the
                        # tools it was given before it was a node here
                        named_nodes[node_name] = self._build_node(agent_name, node_config)
                        return named_nodes[node_name]
                    if node_name in self.initialized_agents:
                        # Loaded agents are every workspace's: only one of the graph's own may be a node
                        if not self._same_workspace(agent_name, node_name):
                            raise ValueError(f"Node '{node_name}' of graph agent {agent_name} is an agent "
                                             f"of another workspace")
                        return self.initialized_agents[node_name]

                    is_join = False
                    if isinstance(planner_config, dict):
                        join_nodes = planner_config.get('join_nodes', [])
                        if node_name in join_nodes:
                            is_join = True
                    if "join" in node_name.lower():
                        is_join = True

                    if is_join:
                        from google.adk.workflow import JoinNode
                        return JoinNode(name=node_name)

                    raise ValueError(f"Could not resolve node '{node_name}' in subagents or initialized agents")

                # Per-node retry: {"node_retry": {"node_name": {"max_attempts": 3, ...}}}
                if isinstance(planner_config, dict):
                    node_retry = planner_config.get('node_retry', {})
                    for node_name, retry_dict in (node_retry or {}).items():
                        retry_config = self._create_retry_config(retry_dict)
                        if retry_config is None:
                            continue
                        try:
                            target = resolve_node(node_name)
                            if isinstance(target, Workflow):
                                # A workflow's retry_config is frozen: the graph takes a copy carrying it
                                target_copy = target.model_copy(update={'retry_config': retry_config})
                                for key in [k for k, v in subagent_map.items() if v is target] or [node_name]:
                                    subagent_map[key] = target_copy
                                sub_agents = [target_copy if a is target else a for a in sub_agents or []]
                            else:
                                target.retry_config = retry_config
                            logger.info(f"Applied retry_config to node {node_name} (graph agent {agent_name})")
                        except ValueError as e:
                            logger.warning(f"Cannot apply retry_config: {e}")

                resolved_edges = []
                if edges_config:
                    for edge in edges_config:
                        if isinstance(edge, dict):
                            # Conditional edge: {"from": ..., "to": ... | [...], "route": ...}
                            if 'from' not in edge or 'to' not in edge:
                                raise ValueError(f"Edge dict requires 'from' and 'to' keys (graph agent {agent_name}): {edge}")
                            from_node = resolve_node(edge['from'])
                            targets = edge['to'] if isinstance(edge['to'], list) else [edge['to']]
                            for target in targets:
                                resolved_edges.append(Edge(
                                    from_node=from_node,
                                    to_node=resolve_node(target),
                                    route=edge.get('route')
                                ))
                        elif isinstance(edge, (list, tuple)):
                            resolved_edge = tuple(resolve_node(n) for n in edge)
                            resolved_edges.append(resolved_edge)
                        else:
                            resolved_edges.append(resolve_node(edge))
                else:
                    if sub_agents:
                        resolved_edges = [(START, *sub_agents)]
                        logger.info(f"No edges configured for graph agent {agent_name}. Defaulting to sequential chain.")
                    else:
                        raise ValueError(f"No edges or subagents configured for graph agent {agent_name}")

                graph_kwargs = {
                    'name': agent_name,
                    'edges': resolved_edges,
                    'description': description,
                    'sub_agents': (sub_agents or []) + list(router_map.values()),
                    'input_schema': input_schema,
                    'output_schema': output_schema,
                }
                if isinstance(planner_config, dict):
                    workflow_retry = self._create_retry_config(planner_config.get('retry_config'))
                    if workflow_retry is not None:
                        graph_kwargs['retry_config'] = workflow_retry
                        logger.info(f"Applied retry_config to graph agent {agent_name}")
                agent = GraphWorkflow(**graph_kwargs)
            elif agent_type in ['loop']:
                max_iterations = config.get('max_iterations')  # Use None as default
                if not sub_agents:
                    raise ValueError(f"No subagents configured for loop agent {agent_name}")
                
                from google.adk.workflow import START, FunctionNode, Edge
                
                # Create a loop condition function node
                def make_loop_checker(max_iterations_val: int | None, loop_node_name: str):
                    def loop_condition(ctx):
                        count = ctx.state.get("loop_count", 0)
                        count += 1
                        ctx.state["loop_count"] = count
                        logger.info(f"Loop {loop_node_name} iteration: {count} / {max_iterations_val}")
                        if max_iterations_val is not None and count >= max_iterations_val:
                            ctx.route = "stop"
                        else:
                            ctx.route = "continue"
                    loop_condition.__name__ = loop_node_name
                    return loop_condition

                loop_checker_fn = make_loop_checker(max_iterations, f"{agent_name}_loop_condition")
                loop_checker_node = FunctionNode(
                    func=loop_checker_fn,
                    name=f"{agent_name}_loop_condition"
                )
                
                # Build loop edges
                resolved_edges = []
                # 1. START -> sub_agents[0]
                resolved_edges.append(Edge(from_node=START, to_node=sub_agents[0]))
                
                # 2. Sequential links between subagents
                for i in range(len(sub_agents) - 1):
                    resolved_edges.append(Edge(from_node=sub_agents[i], to_node=sub_agents[i+1]))
                
                # 3. Last subagent -> loop_checker_node
                resolved_edges.append(Edge(from_node=sub_agents[-1], to_node=loop_checker_node))
                
                # 4. loop_checker_node -> sub_agents[0] on route "continue"
                resolved_edges.append(Edge(from_node=loop_checker_node, to_node=sub_agents[0], route="continue"))
                
                agent = GraphWorkflow(
                    name=agent_name,
                    edges=resolved_edges,
                    description=description,
                    sub_agents=sub_agents + [loop_checker_node],
                    input_schema=input_schema,
                    output_schema=output_schema,
                    max_iterations=max_iterations
                )
            else:
                # Default to standard Agent for llm type
                # When the app-wide MATE plugin is enabled, model callbacks run at the
                # App level (shared/callbacks/mate_plugin.py) — skip per-agent wiring
                # to avoid double execution
                plugins_enabled = os.getenv("MATE_PLUGINS_ENABLED", "false").lower() == "true"
                if plugins_enabled:
                    try:
                        from ..callbacks.mate_plugin import MatePlugin  # noqa: F401
                    except Exception as e:
                        logger.error(f"MATE plugin unavailable ({e}); keeping per-agent callbacks")
                        plugins_enabled = False

                # ADK runs plugin error callbacks first and only short-circuits on a
                # non-None return; ours returns None, so wiring the per-agent callback
                # while the plugin is on would record every model error twice.
                error_callback = None if plugins_enabled else record_model_error_callback

                if plugins_enabled:
                    before_callback = None
                    after_callback = None
                else:
                    # Full callbacks: RBAC + guardrails, then the person's profile and
                    # memories (before), and guardrails + token logging (after). ADK stops
                    # at the first callback that answers instead of the model.
                    before_callback = [combined_user_profile_and_rbac_callback, memory_recall_callback]

                    def _combined_after_with_guardrails(callback_context, llm_response):
                        guardrail_result = guardrail_after_model_callback(callback_context, llm_response)
                        if guardrail_result is not None:
                            log_token_usage_callback(callback_context, guardrail_result)
                            return guardrail_result
                        return log_token_usage_callback(callback_context, llm_response)

                    after_callback = _combined_after_with_guardrails
                
                # Initialize planner from configuration if present
                planner = None
                planner_config = config.get('planner_config', {})
                if planner_config:
                    if isinstance(planner_config, str):
                        # If planner_config is a JSON string, parse it
                        try:
                            planner_config = json.loads(planner_config)
                        except json.JSONDecodeError:
                            logger.error(f"Failed to parse planner_config JSON for {agent_name}: {planner_config}")
                            planner_config = {}
                    if planner_config:  # Check again after parsing
                        planner = self._create_planner(planner_config)
                        logger.info(f"Applied planner to agent {agent_name}: {planner_config.get('type', 'unknown')}")
                
                # Parse generate_content_config if present
                generate_config = None
                generate_content_config = config.get('generate_content_config')
                if generate_content_config:
                    if isinstance(generate_content_config, str):
                        try:
                            generate_config = json.loads(generate_content_config)
                        except json.JSONDecodeError:
                            logger.warning(f"Invalid JSON in generate_content_config for agent {agent_name}")
                    else:
                        generate_config = generate_content_config
                
                # Remove any tools from generate_config to comply with ADK requirements
                # ADK requires all tools to be set via Agent.tools, not generate_content_config.tools
                if generate_config and 'tools' in generate_config:
                    tools_in_config = generate_config.get('tools', [])
                    if tools_in_config:
                        logger.warning(f"Removing {len(tools_in_config) if isinstance(tools_in_config, list) else 1} tool(s) from generate_content_config for agent {agent_name} (ADK requires tools via Agent.tools)")
                        generate_config.pop('tools')
                
                # Generate output_key from agent name
                output_key = f"{agent_name}_output"
                
                # Get include_contents if present (simple string: 'default' or 'none')
                include_contents = config.get('include_contents')
                if include_contents and not include_contents.strip():
                    include_contents = None  # Treat empty string as None
                
                # Build agent parameters
                agent_params = {
                    'name': agent_name,
                    'model': create_model_from_agent_config(config),
                    'description': description,
                    'instruction': instruction,
                    'tools': tools,
                    'sub_agents': sub_agents or [],
                    'output_key': output_key,
                }
                if before_callback is not None:
                    agent_params['before_model_callback'] = before_callback
                if after_callback is not None:
                    agent_params['after_model_callback'] = after_callback
                # Guarded so a future ADK version dropping the hook cannot break
                # agent construction — error recording is not worth that.
                error_callbacks = [error_callback] if error_callback is not None else []
                # After the recorder, which returns None: ADK stops at the first
                # callback that returns a response.
                fallback_model = (config.get('fallback_model') or '').strip()
                if group_of(config.get('model_name')) is not None:
                    from ..callbacks.model_fallback_callback import group_fallback_callback
                    error_callbacks.append(group_fallback_callback)
                elif fallback_model and fallback_model != (config.get('model_name') or '').strip():
                    from ..callbacks.model_fallback_callback import make_model_fallback_callback
                    error_callbacks.append(make_model_fallback_callback(
                        agent_name, config.get('model_name'), fallback_model,
                        project_id=config.get('project_id')))
                    logger.info(f"Applied fallback model {fallback_model} to agent {agent_name}")
                if error_callbacks and 'on_model_error_callback' in Agent.model_fields:
                    agent_params['on_model_error_callback'] = error_callbacks

                # Framework-level retry for this agent node (ADK 2.x BaseNode.retry_config)
                if isinstance(planner_config, dict):
                    retry_config = self._create_retry_config(planner_config.get('retry_config'))
                    if retry_config is not None:
                        agent_params['retry_config'] = retry_config
                        logger.info(f"Applied retry_config to agent {agent_name}")

                # Add optional parameters if present
                if planner:
                    agent_params['planner'] = planner
                if generate_config:
                    # Tools were already removed from generate_config above
                    # Convert dict to Pydantic model if possible
                    generate_config_for_agent = generate_config.copy()
                    try:
                        from google.genai import types
                        # Only convert if there's something left after removing tools
                        if generate_config_for_agent:
                            generate_content_config_model = types.GenerateContentConfig(**generate_config_for_agent)
                            agent_params['generate_content_config'] = generate_content_config_model
                        # If empty after removing tools, don't pass generate_content_config
                    except ImportError:
                        logger.warning(f"google.genai.types not available, passing generate_config as dict")
                        if generate_config_for_agent:
                            agent_params['generate_content_config'] = generate_config_for_agent
                    except Exception as e:
                        logger.error(f"Failed to convert generate_content_config to Pydantic model: {e}", exc_info=True)
                        # Fallback: pass as dict if not empty
                        if generate_config_for_agent:
                            agent_params['generate_content_config'] = generate_config_for_agent
                if input_schema:
                    agent_params['input_schema'] = input_schema
                if output_schema:
                    agent_params['output_schema'] = output_schema
                if include_contents:
                    agent_params['include_contents'] = include_contents
                
                agent = (SchemaAgent if output_schema else Agent)(**agent_params)
            
            logger.info(f"{agent_type.title()} agent {agent_name} initialized")
            return agent
        except Exception as e:
            err_msg = f"Error creating {config.get('type', 'unknown')} agent {config.get('name', 'unknown')}: {e}"
            logger.error(err_msg)
            self.last_error = err_msg
            return None
    
    def initialize_agent_hierarchy(self, root_agent_name: str, hardcoded_agents: List[Any] = None) -> Optional[Any]:
        """
        Initialize a complete agent hierarchy starting from a root agent.
        
        Args:
            root_agent_name: Name of the root agent to initialize
            hardcoded_agents: Optional list of hardcoded agent instances to include as subagents
            
        Returns:
            Initialized root agent with all subagents (DB + hardcoded)
        """
        logger.info(f"Initializing agent hierarchy for root agent: {root_agent_name}")
        
        # Get root agent configuration
        root_config = self.get_root_agent_by_name(root_agent_name)
        if not root_config:
            logger.error(f"Root agent {root_agent_name} not found")
            return None
        
        self.last_error = None
        
        # Initialize root agent with its database subagents
        root_agent = self._initialize_agent_with_subagents(root_config)
        if not root_agent:
            err_msg = self.last_error or f"Failed to initialize root agent {root_agent_name}"
            logger.error(err_msg)
            raise ValueError(err_msg)
        
        # Add hardcoded agents as additional subagents
        if hardcoded_agents:
            self._add_hardcoded_subagents(root_agent, hardcoded_agents)
        
        return root_agent
    
    def _add_hardcoded_subagents(self, parent_agent: Any, hardcoded_agents: List[Any]) -> None:
        """
        Add hardcoded agents as subagents to the parent agent.
        
        Args:
            parent_agent: The parent agent to add subagents to
            hardcoded_agents: List of hardcoded agent instances to add
        """
        if not hasattr(parent_agent, 'sub_agents'):
            logger.warning(f"Agent {parent_agent.name} does not have sub_agents attribute")
            return
        
        # Get current subagents list
        current_subagents = list(parent_agent.sub_agents) if parent_agent.sub_agents else []
        
        # Add hardcoded agents
        for hardcoded_agent in hardcoded_agents:
            if hardcoded_agent is not None:
                current_subagents.append(hardcoded_agent)
                logger.info(f"Added hardcoded subagent: {hardcoded_agent.name} to {parent_agent.name}")
        
        # Update the parent agent's subagents
        parent_agent.sub_agents = current_subagents
        logger.info(f"Total subagents for {parent_agent.name}: {len(current_subagents)}")
    
    def _initialize_agent_with_subagents(self, config: AgentConfig) -> Optional[Any]:
        """Initialize an agent with all its subagents recursively."""
        # Get all subagents for this agent
        subagent_configs = self.get_subagents(config.name)
        
        # Initialize all subagents recursively
        initialized_subagents = []
        for subagent_config in subagent_configs:
            logger.info(f"Initializing subagent: {subagent_config.name} under parent: {config.name}")
            
            # Recursively initialize the subagent with its own subagents
            subagent = self._initialize_agent_with_subagents(subagent_config)
            if subagent:
                initialized_subagents.append(subagent)
                # Only store in initialized_agents if not already there
                if subagent_config.name not in self.initialized_agents:
                    self.initialized_agents[subagent_config.name] = subagent
            else:
                logger.error(f"Failed to initialize subagent {subagent_config.name}")
        
        # Initialize the current agent with its subagents
        agent = self.initialize_agent_from_config(config, initialized_subagents)
        if agent:
            self.initialized_agents[config.name] = agent
            logger.info(f"Successfully initialized agent: {config.name} with {len(initialized_subagents)} subagents")
        
        return agent
    
    def build_tree_for_config(self, config: AgentConfig) -> Optional[Any]:
        """
        Build an agent from a config that need not be the stored one, such as a
        past version's snapshot, with its sub-agents as they are configured now.
        Use a fresh AgentManager: this fills initialized_agents like any build.
        """
        sub_agents = []
        for subagent_config in self.get_subagents(config.name):
            subagent = self._build_agent_tree_recursive(subagent_config, config.name)
            if subagent:
                sub_agents.append(subagent)
            else:
                logger.error(f"Failed to build subagent {subagent_config.name}")
        return self.initialize_agent_from_config(config, sub_agents)

    def _build_agent_tree_recursive(self, config: AgentConfig, parent_name: str = None) -> Optional[Any]:
        """
        Recursively build agent tree, handling multiple parent relationships.
        
        This method allows the same agent instance to be a subagent of multiple parents,
        similar to how hardcoded agents work in the system.
        """
        # Check if this agent is already initialized
        if config.name in self.initialized_agents:
            logger.info(f"Agent {config.name} already initialized, returning existing instance")
            return self.initialized_agents[config.name]
        
        # Get all subagents for this agent
        subagent_configs = self.get_subagents(config.name)
        
        # Initialize all subagents recursively
        initialized_subagents = []
        for subagent_config in subagent_configs:
            logger.info(f"Building subagent: {subagent_config.name} under parent: {config.name}")
            
            # Recursively build the subagent
            subagent = self._build_agent_tree_recursive(subagent_config, config.name)
            if subagent:
                initialized_subagents.append(subagent)
            else:
                logger.error(f"Failed to build subagent {subagent_config.name}")
        
        # Initialize the current agent with its subagents
        agent = self.initialize_agent_from_config(config, initialized_subagents)
        if agent:
            self.initialized_agents[config.name] = agent
            logger.info(f"Successfully built agent: {config.name} with {len(initialized_subagents)} subagents")
        
        return agent
    
    def _build_relationships_recursive(self, config: AgentConfig):
        """Recursively build relationships for an agent and its subagents."""
        agent = self.initialized_agents.get(config.name)
        if not agent:
            return
        
        # Get subagents for this agent
        subagent_configs = self.get_subagents(config.name)
        
        # Add subagents to this agent
        for subagent_config in subagent_configs:
            subagent = self._get_or_create_subagent_instance(subagent_config, config.name)
            if subagent and hasattr(agent, 'sub_agents'):
                # Add the subagent to this parent
                if not agent.sub_agents:
                    agent.sub_agents = []
                if subagent not in agent.sub_agents:
                    agent.sub_agents.append(subagent)
                    logger.info(f"Added {subagent.name} as subagent to {agent.name}")
                
                # Recursively build relationships for the subagent
                self._build_relationships_recursive(subagent_config)
    
    def _get_or_create_subagent_instance(self, subagent_config: AgentConfig, parent_name: str):
        """Get existing subagent or create new instance for multi-parent agents."""
        # Check if the subagent is already initialized
        existing_agent = self.initialized_agents.get(subagent_config.name)
        
        if existing_agent:
            # Check if this agent has multiple parents
            parent_agents = subagent_config.get_parent_agents()
            has_multiple_parents = len(parent_agents) > 1
            
            if has_multiple_parents:
                # For multi-parent agents, create a new instance with a unique name
                instance_name = f"{subagent_config.name}_{parent_name}"
                if instance_name not in self.initialized_agents:
                    logger.info(f"Creating new instance {instance_name} for multi-parent agent {subagent_config.name}")
                    
                    # Create new agent instance with modified name
                    agent_config_dict = {
                        'name': instance_name,
                        'type': subagent_config.type,
                        'model_name': subagent_config.model_name,
                        'description': subagent_config.description,
                        'instruction': subagent_config.instruction,
                        'mcp_servers_config': subagent_config.mcp_servers_config,
                        'tool_config': subagent_config.tool_config,
                        'max_iterations': subagent_config.max_iterations,
                        'parent_agents': subagent_config.get_parent_agents(),
                        'planner_config': subagent_config.planner_config,
                        'generate_content_config': subagent_config.generate_content_config,
                        'input_schema': subagent_config.input_schema,
                        'output_schema': subagent_config.output_schema,
                        'include_contents': subagent_config.include_contents,
                        'guardrail_config': subagent_config.guardrail_config,
                        'allowed_for_roles': subagent_config.allowed_for_roles,
                        # The instance's name has no row: tools are judged by the
                        # project (may_use, File Search stores)
                        'project_id': subagent_config.project_id,
                    }
                    
                    new_agent = self._initialize_agent(agent_config_dict, [])
                    if new_agent:
                        self.initialized_agents[instance_name] = new_agent
                        from .agent_config_identity import record_for_row
                        record_for_row(self.db_client, subagent_config, instance_name)
                        logger.info(f"Successfully created new instance: {instance_name}")
                        return new_agent
                    else:
                        logger.error(f"Failed to create new instance: {instance_name}")
                        return None
                else:
                    # Return existing instance
                    return self.initialized_agents[instance_name]
            else:
                # Single-parent agent, use the existing instance
                logger.info(f"Using existing instance for single-parent agent {subagent_config.name}")
                return existing_agent
        else:
            # Agent not initialized yet, this shouldn't happen in our two-phase approach
            logger.error(f"Agent {subagent_config.name} not found in initialized agents")
            return None
    
    
    
    def get_initialized_agent(self, name: str) -> Optional[Any]:
        """Get an already initialized agent by name."""
        return self.initialized_agents.get(name)
    
    def get_all_initialized_agents(self) -> Dict[str, Any]:
        """Get all initialized agents."""
        return self.initialized_agents.copy()
    
    def clear_initialized_agents(self):
        """Clear all initialized agents."""
        self.initialized_agents.clear()


# Global instance
_agent_manager = None

def get_agent_manager() -> AgentManager:
    """Get the global agent manager instance."""
    global _agent_manager
    if _agent_manager is None:
        _agent_manager = AgentManager()
    return _agent_manager

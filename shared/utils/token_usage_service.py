"""
Token usage service for database operations using SQLAlchemy.

This module provides business logic methods for token usage operations,
separated from the database connection logic.
"""

import logging
import uuid
from typing import Optional, Dict, Any, List, Tuple
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from sqlalchemy import case, func
from sqlalchemy.exc import SQLAlchemyError
from .database_client import get_database_client
from .models import DEFAULT_WORKSPACE_ID, TokenUsageLog
from .workspaces import rows_of

logger = logging.getLogger(__name__)


def _agent_tree(session: Session, agent_name: str) -> List[str]:
    """The agent and every agent below it, following agents_config.parent_agents
    within the agent's workspace, as the runtime builds the tree (D1). An agent with
    no config, or with no project, counts as the default workspace's."""
    from sqlalchemy import or_
    from .models import DEFAULT_WORKSPACE_ID, AgentConfig, Project
    from .workspaces import agent_workspace
    workspace_id = agent_workspace(session, agent_name) or DEFAULT_WORKSPACE_ID
    in_workspace = Project.workspace_id == workspace_id
    if workspace_id == DEFAULT_WORKSPACE_ID:
        in_workspace = or_(in_workspace, Project.id.is_(None))
    children: Dict[str, List[str]] = {}
    for config in session.query(AgentConfig).outerjoin(
            Project, AgentConfig.project_id == Project.id).filter(
            AgentConfig.parent_agents.isnot(None), in_workspace).all():
        for parent in config.get_parent_agents():
            children.setdefault(parent, []).append(config.name)
    tree, todo = [agent_name], [agent_name]
    while todo:
        for child in children.get(todo.pop(), []):
            if child not in tree:
                tree.append(child)
                todo.append(child)
    return tree


def _spent_in(session: Session, agent_name: Optional[str] = None,
              project_id: Optional[int] = None) -> tuple:
    """Filters keeping the log rows written in the agent's or project's workspace. An
    agent's or project's spend is counted by agent name, and a name another workspace
    used before is not this one's spend. With no config or project, the default
    workspace's, as rows_of counts a row with none."""
    from .workspaces import agent_workspace, workspace_of_project
    workspace_id = (agent_workspace(session, agent_name) if agent_name is not None
                    else workspace_of_project(session, project_id))
    return rows_of(TokenUsageLog, workspace_id or DEFAULT_WORKSPACE_ID)


class TokenUsageService:
    """Service class for token usage operations using SQLAlchemy."""
    
    def __init__(self):
        self.db_client = get_database_client()
    
    def is_connected(self) -> bool:
        """Check if the database client is connected."""
        return self.db_client.is_connected()
    
    def _get_session(self) -> Optional[Session]:
        """Get a database session."""
        if not self.db_client.is_connected():
            logger.error("Database client not connected")
            return None
        return self.db_client.get_session()
    
    def insert_token_usage(self, token_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Insert token usage data into the database.
        
        Args:
            token_data: Dictionary containing token usage information
            
        Returns:
            Inserted record or None if failed
        """
        session = self._get_session()
        if not session:
            return None
        
        try:
            # Generate request_id if not provided
            request_id = token_data.get('request_id') or str(uuid.uuid4())
            status = token_data.get('status', 'SUCCESS')
            cost = None
            if status == 'SUCCESS':
                # Priced now, at the price of the day; None when the model has none
                from .model_pricing import cost_usd
                try:
                    cost = cost_usd(token_data.get('model_name'), token_data.get('prompt_tokens'),
                                    token_data.get('response_tokens'), token_data.get('thoughts_tokens'),
                                    token_data.get('tool_use_tokens'))
                except Exception as e:
                    logger.warning(f"Could not price the call: {e}")
            
            from .log_projects import scope_of_agent
            from .response_metrics import current_run_origin, resolve_origin

            # Create TokenUsageLog instance
            token_log = TokenUsageLog(
                request_id=request_id,
                session_id=token_data.get('session_id'),
                user_id=token_data.get('user_id'),
                agent_name=token_data.get('agent_name'),
                model_name=token_data.get('model_name'),
                prompt_tokens=token_data.get('prompt_tokens'),
                response_tokens=token_data.get('response_tokens'),
                thoughts_tokens=token_data.get('thoughts_tokens'),
                tool_use_tokens=token_data.get('tool_use_tokens'),
                status=status,
                error_description=token_data.get('error_description'),
                cost_usd=cost,
                is_fallback=bool(token_data.get('is_fallback')),
                model_group=token_data.get('model_group'),
                end_user=token_data.get('end_user'),
                # The run being served set it; a call outside a run is classified by its ids
                origin=token_data.get('origin') or current_run_origin()
                or resolve_origin(token_data.get('user_id'), token_data.get('session_id')),
                **scope_of_agent(session, token_data.get('agent_name')),
            )
            
            session.add(token_log)
            session.commit()
            
            result = token_log.to_dict()
            logger.info(f"Successfully inserted token usage record: {result.get('id')}")
            return result
            
        except SQLAlchemyError as e:
            logger.error(f"Failed to insert token usage record: {e}")
            session.rollback()
            return None
        finally:
            session.close()
    
    def log_token_usage(self, request_id: str, session_id: Optional[str] = None, 
                       user_id: Optional[str] = None, agent_name: Optional[str] = None,
                       model_name: Optional[str] = None, prompt_tokens: Optional[int] = None,
                       response_tokens: Optional[int] = None, thoughts_tokens: Optional[int] = None,
                       tool_use_tokens: Optional[int] = None, status: str = 'SUCCESS',
                       error_description: Optional[str] = None, 
                       timestamp: Optional[datetime] = None,
                       is_fallback: bool = False,
                       model_group: Optional[str] = None,
                       end_user: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Convenience method to log token usage with all parameters.
        
        Args:
            request_id: Unique request identifier
            session_id: Session identifier (optional)
            user_id: User identifier (optional)
            agent_name: Name of the agent
            model_name: Name of the model used
            prompt_tokens: Number of prompt tokens
            response_tokens: Number of response tokens
            thoughts_tokens: Number of thoughts tokens
            tool_use_tokens: Number of tool use tokens
            status: Request status (SUCCESS, ERROR, ACCESS_DENIED, etc.)
            error_description: Description of error if status is not SUCCESS
            timestamp: Timestamp of the request (optional, defaults to now)
            is_fallback: Whether the agent's fallback model answered
            model_group: The agent's model group, when it names one
            end_user: The run's end-user tag (shared/utils/end_users.py)
            
        Returns:
            Inserted record or None if failed
        """
        token_data = {
            'request_id': request_id,
            'session_id': session_id,
            'user_id': user_id,
            'agent_name': agent_name,
            'model_name': model_name,
            'prompt_tokens': prompt_tokens,
            'response_tokens': response_tokens,
            'thoughts_tokens': thoughts_tokens,
            'tool_use_tokens': tool_use_tokens,
            'status': status,
            'error_description': error_description,
            'is_fallback': is_fallback,
            'model_group': model_group,
            'end_user': end_user,
        }
        
        if timestamp:
            token_data['timestamp'] = timestamp
            
        return self.insert_token_usage(token_data)

    def get_user_tokens_since(self, user_id: str, since: datetime,
                              workspace_id: Optional[int] = None) -> int:
        """Total tokens (prompt+response) for user since given datetime, only in
        `workspace_id` when it is given."""
        session = self._get_session()
        if not session:
            return 0
        try:
            row = session.query(
                func.coalesce(func.sum(
                    func.coalesce(TokenUsageLog.prompt_tokens, 0) +
                    func.coalesce(TokenUsageLog.response_tokens, 0)
                ), 0)
            ).filter(
                TokenUsageLog.user_id == user_id,
                TokenUsageLog.timestamp >= since,
                *rows_of(TokenUsageLog, workspace_id),
            ).scalar()
            return int(row or 0)
        except SQLAlchemyError as e:
            logger.error("Failed to get user tokens since: %s", e)
            return 0
        finally:
            session.close()

    def get_agent_tokens_since(self, agent_name: str, since: datetime,
                               include_sub_agents: bool = False) -> int:
        """Total tokens for agent (and, if asked, its sub-agents) since given datetime."""
        session = self._get_session()
        if not session:
            return 0
        try:
            names = _agent_tree(session, agent_name) if include_sub_agents else [agent_name]
            row = session.query(
                func.coalesce(func.sum(
                    func.coalesce(TokenUsageLog.prompt_tokens, 0) +
                    func.coalesce(TokenUsageLog.response_tokens, 0)
                ), 0)
            ).filter(
                TokenUsageLog.agent_name.in_(names),
                TokenUsageLog.timestamp >= since,
                *_spent_in(session, agent_name=agent_name)
            ).scalar()
            return int(row or 0)
        except SQLAlchemyError as e:
            logger.error("Failed to get agent tokens since: %s", e)
            return 0
        finally:
            session.close()

    def get_project_tokens_since(self, project_id: int, since: datetime) -> int:
        """Total tokens for project (via agents) since given datetime."""
        session = self._get_session()
        if not session:
            return 0
        try:
            from .models import AgentConfig
            agent_names = [
                r[0] for r in session.query(AgentConfig.name).filter(
                    AgentConfig.project_id == project_id
                ).all()
            ]
            if not agent_names:
                return 0
            row = session.query(
                func.coalesce(func.sum(
                    func.coalesce(TokenUsageLog.prompt_tokens, 0) +
                    func.coalesce(TokenUsageLog.response_tokens, 0)
                ), 0)
            ).filter(
                TokenUsageLog.agent_name.in_(agent_names),
                TokenUsageLog.timestamp >= since,
                *_spent_in(session, project_id=project_id)
            ).scalar()
            return int(row or 0)
        except SQLAlchemyError as e:
            logger.error("Failed to get project tokens since: %s", e)
            return 0
        finally:
            session.close()

    def get_workspace_tokens_since(self, workspace_id: int, since: datetime) -> int:
        """Total tokens every agent of the workspace used since the given datetime."""
        session = self._get_session()
        if not session:
            return 0
        try:
            row = session.query(
                func.coalesce(func.sum(
                    func.coalesce(TokenUsageLog.prompt_tokens, 0) +
                    func.coalesce(TokenUsageLog.response_tokens, 0)
                ), 0)
            ).filter(
                TokenUsageLog.timestamp >= since,
                *rows_of(TokenUsageLog, workspace_id),
            ).scalar()
            return int(row or 0)
        except SQLAlchemyError as e:
            logger.error("Failed to get workspace tokens since: %s", e)
            return 0
        finally:
            session.close()

    def get_workspace_tokens_windows(self, workspace_id: int, now: datetime) -> Tuple[int, int, int]:
        """The workspace's tokens over the last hour, day and 30 days, in one scan."""
        session = self._get_session()
        if not session:
            return (0, 0, 0)
        tokens = (func.coalesce(TokenUsageLog.prompt_tokens, 0)
                  + func.coalesce(TokenUsageLog.response_tokens, 0))
        hour_ago, day_ago = now - timedelta(hours=1), now - timedelta(days=1)
        try:
            row = session.query(
                func.coalesce(func.sum(case((TokenUsageLog.timestamp >= hour_ago, tokens), else_=0)), 0),
                func.coalesce(func.sum(case((TokenUsageLog.timestamp >= day_ago, tokens), else_=0)), 0),
                func.coalesce(func.sum(tokens), 0),
            ).filter(
                TokenUsageLog.timestamp >= now - timedelta(days=30),
                *rows_of(TokenUsageLog, workspace_id),
            ).one()
            return tuple(int(value or 0) for value in row)
        except SQLAlchemyError as e:
            logger.error("Failed to get workspace tokens: %s", e)
            return (0, 0, 0)
        finally:
            session.close()

    def get_user_prefix_tokens_windows(self, user_prefix: str, workspace_id: int,
                                       now: datetime) -> Tuple[int, int, int]:
        """The tokens over the last hour, day and 30 days of the users whose id starts
        with the prefix, in the workspace: what a channel integration's people used."""
        session = self._get_session()
        if not session or not user_prefix:
            if session:
                session.close()
            return (0, 0, 0)
        tokens = (func.coalesce(TokenUsageLog.prompt_tokens, 0)
                  + func.coalesce(TokenUsageLog.response_tokens, 0))
        hour_ago, day_ago = now - timedelta(hours=1), now - timedelta(days=1)
        # _ and % are wildcards in LIKE, and _ is in every channel user id
        pattern = user_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        try:
            row = session.query(
                func.coalesce(func.sum(case((TokenUsageLog.timestamp >= hour_ago, tokens), else_=0)), 0),
                func.coalesce(func.sum(case((TokenUsageLog.timestamp >= day_ago, tokens), else_=0)), 0),
                func.coalesce(func.sum(tokens), 0),
            ).filter(
                TokenUsageLog.user_id.like(pattern, escape="\\"),
                TokenUsageLog.timestamp >= now - timedelta(days=30),
                *rows_of(TokenUsageLog, workspace_id),
            ).one()
            return tuple(int(value or 0) for value in row)
        except SQLAlchemyError as e:
            logger.error("Failed to get an integration's tokens: %s", e)
            return (0, 0, 0)
        finally:
            session.close()

    def get_spend_since(self, scope: str, scope_id: str, since: datetime,
                        include_sub_agents: bool = False,
                        workspace_id: Optional[int] = None) -> Optional[Tuple[float, int]]:
        """(US dollars spent, calls without a price) for a scope since the given datetime.

        None when the database could not be read, so a caller can tell an error
        from no spend. include_sub_agents widens an agent scope to its sub-agents.
        workspace_id narrows a user scope to what the user spent in that workspace;
        an agent or project scope counts what was spent in its own workspace. A
        workspace scope (scope_id the workspace's id) counts all of it.
        """
        session = self._get_session()
        if not session:
            return None
        try:
            query = session.query(
                func.coalesce(func.sum(TokenUsageLog.cost_usd), 0.0),
                func.coalesce(func.sum(case(
                    ((TokenUsageLog.status == 'SUCCESS') & TokenUsageLog.cost_usd.is_(None), 1),
                    else_=0)), 0),
            ).filter(TokenUsageLog.timestamp >= since)
            if scope == "user":
                query = query.filter(TokenUsageLog.user_id == scope_id,
                                     *rows_of(TokenUsageLog, workspace_id))
            elif scope == "agent":
                names = _agent_tree(session, scope_id) if include_sub_agents else [scope_id]
                query = query.filter(TokenUsageLog.agent_name.in_(names),
                                     *_spent_in(session, agent_name=scope_id))
            elif scope == "project":
                from .models import AgentConfig
                try:
                    project_id = int(scope_id)
                except (TypeError, ValueError):
                    return (0.0, 0)
                agent_names = [r[0] for r in session.query(AgentConfig.name).filter(
                    AgentConfig.project_id == project_id).all()]
                if not agent_names:
                    return (0.0, 0)
                query = query.filter(TokenUsageLog.agent_name.in_(agent_names),
                                     *_spent_in(session, project_id=project_id))
            elif scope == "workspace":
                try:
                    query = query.filter(*rows_of(TokenUsageLog, int(scope_id)))
                except (TypeError, ValueError):
                    return (0.0, 0)
            else:
                return (0.0, 0)
            cost, unpriced = query.one()
            return (float(cost or 0.0), int(unpriced or 0))
        except SQLAlchemyError as e:
            logger.error("Failed to get spend since: %s", e)
            return None
        finally:
            session.close()

    def get_error_count_since(self, since: datetime, agent_name: Optional[str] = None,
                              user_id: Optional[str] = None,
                              project_id: Optional[int] = None,
                              workspace_id: Optional[int] = None) -> int:
        """Count failed agent calls since given datetime, only in `workspace_id` when
        it is given.

        Filters status == 'ERROR' only, so RBAC denials (ACCESS_DENIED) never read
        as model failures. Exactly one scope argument is expected; passing none
        counts errors across all agents.
        """
        session = self._get_session()
        if not session:
            return 0
        try:
            query = session.query(func.count(TokenUsageLog.id)).filter(
                TokenUsageLog.status == 'ERROR',
                TokenUsageLog.timestamp >= since,
                *rows_of(TokenUsageLog, workspace_id),
            )
            if agent_name:
                query = query.filter(TokenUsageLog.agent_name == agent_name)
            if user_id:
                query = query.filter(TokenUsageLog.user_id == user_id)
            if project_id is not None:
                # Neither log table carries project_id — resolve through the agents
                from .models import AgentConfig
                agent_names = [
                    r[0] for r in session.query(AgentConfig.name).filter(
                        AgentConfig.project_id == project_id
                    ).all()
                ]
                if not agent_names:
                    return 0
                query = query.filter(TokenUsageLog.agent_name.in_(agent_names))
            return int(query.scalar() or 0)
        except SQLAlchemyError as e:
            logger.error("Failed to get error count since: %s", e)
            return 0
        finally:
            session.close()


# Global instance
_token_usage_service = None

def get_token_usage_service() -> TokenUsageService:
    """Get the global token usage service instance."""
    global _token_usage_service
    if _token_usage_service is None:
        _token_usage_service = TokenUsageService()
    return _token_usage_service

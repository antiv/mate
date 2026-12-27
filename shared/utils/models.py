"""
SQLAlchemy models for the application.
"""

from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, Boolean, JSON, Float, Index, LargeBinary, UniqueConstraint, event, text, Table
from sqlalchemy.engine import Connection
from sqlalchemy.orm import relationship, declarative_base
from datetime import datetime, timezone
from typing import Any, Optional
import json

from .config_secrets import mask
from .secret_box import EncryptedSecrets, EncryptedText, decrypt_snapshot, encrypt_snapshot

Base = declarative_base()

def parse_roles(raw: Optional[str]) -> list:
    """users.roles as a list: ["user"] when it is empty or not JSON."""
    try:
        return json.loads(raw) if raw else ["user"]
    except json.JSONDecodeError:
        return ["user"]


# The workspace every 1.x row belongs to (V046). Code that does not know the
# caller's workspace yet writes this one; phase 2 of the 2.0 plan replaces it.
DEFAULT_WORKSPACE_ID = 1
# Platform-only features a platform administrator enables per workspace (V048):
# the code executor, stdio MCP servers and hardcoded agents; the tools that use the
# installation's credentials; email through the server's SMTP account. The default
# workspace has them all, as 1.x does.
PLATFORM_FEATURES = ("code", "server_credentials", "email")


class User(Base):
    """Model for user management and role-based access control."""
    
    __tablename__ = 'users'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(255), nullable=False, unique=True)  # Primary user identifier
    email = Column(String(255), nullable=True)  # Email address (populated for OAuth users)
    display_name = Column(String(255), nullable=True)  # Human-readable name from OAuth provider
    oauth_provider = Column(String(50), nullable=True)  # 'google', 'github', or None for basic auth
    roles = Column(Text, nullable=False, default='["user"]')  # JSON array of roles
    profile_data = Column(Text, nullable=True)  # User profile data for agent personalization (text format)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    def get_roles(self) -> list:
        """Get user roles as a list."""
        return parse_roles(self.roles)
    
    def set_roles(self, roles: list):
        """Set user roles from a list."""
        self.roles = json.dumps(roles)
    
    def has_role(self, role: str) -> bool:
        """Check if user has a specific role."""
        return role in self.get_roles()
    
    def add_role(self, role: str):
        """Add a role to the user."""
        current_roles = self.get_roles()
        if role not in current_roles:
            current_roles.append(role)
            self.set_roles(current_roles)
    
    
    def get_profile_data(self) -> Optional[str]:
        """Get user profile data as text."""
        return self.profile_data if self.profile_data else None
    
    def set_profile_data(self, profile_data: Optional[str]):
        """Set user profile data from text."""
        self.profile_data = profile_data
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'user_id': self.user_id,
            'email': self.email,
            'display_name': self.display_name,
            'oauth_provider': self.oauth_provider,
            'roles': self.get_roles(),
            'profile_data': self.get_profile_data(),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class TokenUsageLog(Base):
    """Model for token usage logs."""
    
    __tablename__ = 'token_usage_logs'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(String(255), nullable=False)  # Required field based on error
    session_id = Column(String(255), nullable=True)
    user_id = Column(String(255), nullable=True)
    agent_name = Column(String(255), nullable=True)
    model_name = Column(String(255), nullable=True)
    prompt_tokens = Column(Integer, nullable=True)
    response_tokens = Column(Integer, nullable=True)
    thoughts_tokens = Column(Integer, nullable=True)
    tool_use_tokens = Column(Integer, nullable=True)
    status = Column(String(50), nullable=True, default='SUCCESS')  # SUCCESS, ERROR, ACCESS_DENIED, etc.
    error_description = Column(Text, nullable=True)  # Description of error if status is not SUCCESS
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    # The call's cost in US dollars, priced when logged; NULL when the model has no
    # known price, which is not the same as free (see shared/utils/model_pricing.py)
    cost_usd = Column(Float, nullable=True)
    # Answered by the agent's fallback model after its own model failed
    is_fallback = Column(Boolean, nullable=False, default=False)
    # The agent's model group when it names one; model_name is the model that answered (V054)
    model_group = Column(String(40), nullable=True)
    # The agent's project when the row was written; kept when the agent is renamed,
    # moved or deleted (V044, shared/utils/log_projects.py)
    project_id = Column(Integer, nullable=True)
    # That project's workspace, copied the same way (V046)
    workspace_id = Column(Integer, nullable=True)
    # Who the run was for, as an HMAC tag: "id:..." or "ip:..." (V065, shared/utils/end_users.py)
    end_user = Column(String(40), nullable=True)
    # Where the run came from: chat, api, widget, app:<client id>, trigger, ... (V067,
    # shared/utils/response_metrics.run_origin)
    origin = Column(String(80), nullable=True)
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'request_id': self.request_id,
            'session_id': self.session_id,
            'user_id': self.user_id,
            'agent_name': self.agent_name,
            'model_name': self.model_name,
            'prompt_tokens': self.prompt_tokens,
            'response_tokens': self.response_tokens,
            'thoughts_tokens': self.thoughts_tokens,
            'tool_use_tokens': self.tool_use_tokens,
            'status': self.status,
            'error_description': self.error_description,
            'timestamp': self.timestamp.isoformat() if self.timestamp else None,
            'cost_usd': self.cost_usd,
            'is_fallback': bool(self.is_fallback),
            'model_group': self.model_group,
            'origin': self.origin,
        }


class ModelPrice(Base):
    """A model's price an admin set, in US dollars per million tokens.

    For models the published price lists do not cover (a self-hosted model, a
    provider LiteLLM has not mapped). It wins over them. See shared/utils/model_pricing.py.
    """

    __tablename__ = 'model_prices'

    model_name = Column(String(255), primary_key=True)
    input_usd_per_mtok = Column(Float, nullable=False)
    output_usd_per_mtok = Column(Float, nullable=False)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class GuardrailLog(Base):
    """Model for guardrail trigger logs."""

    __tablename__ = 'guardrail_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=True)
    user_id = Column(String(255), nullable=True)
    agent_name = Column(String(255), nullable=True)
    guardrail_type = Column(String(100), nullable=False)
    phase = Column(String(20), nullable=False, default='input')  # input | output
    action_taken = Column(String(50), nullable=False)  # block | warn | log | redact
    matched_content = Column(Text, nullable=True)
    details = Column(Text, nullable=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    # The agent's project when the row was written; kept when the agent is renamed,
    # moved or deleted (V044, shared/utils/log_projects.py)
    project_id = Column(Integer, nullable=True)
    # That project's workspace, copied the same way (V046)
    workspace_id = Column(Integer, nullable=True)

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'request_id': self.request_id,
            'session_id': self.session_id,
            'user_id': self.user_id,
            'agent_name': self.agent_name,
            'guardrail_type': self.guardrail_type,
            'phase': self.phase,
            'action_taken': self.action_taken,
            'matched_content': self.matched_content,
            'details': self.details,
            'timestamp': self.timestamp.isoformat() if self.timestamp else None
        }


class Project(Base):
    """Model for grouping agents under projects."""
    
    __tablename__ = 'projects'
    # A name is unique within its workspace (V048)
    __table_args__ = (UniqueConstraint('workspace_id', 'name', name='uq_projects_workspace_name'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    template_id = Column(String(255), nullable=True)  # Source template ID (e.g., "jira-worklog-assistant")
    template_version = Column(String(50), nullable=True)  # Template version at import/sync (e.g., "3.0")
    template_prefix = Column(String(255), nullable=True)  # Template agent_prefix for name mapping
    workspace_id = Column(Integer, ForeignKey('workspaces.id'), nullable=False, default=DEFAULT_WORKSPACE_ID,
                          server_default=str(DEFAULT_WORKSPACE_ID))
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    agents = relationship("AgentConfig", back_populates="project", cascade="all, delete-orphan")
    
    def to_dict(self) -> dict:
        """Convert project instance to dictionary."""
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'template_id': self.template_id,
            'template_version': self.template_version,
            'template_prefix': self.template_prefix,
            'workspace_id': self.workspace_id,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class Workspace(Base):
    """An organisation sharing the installation: its projects, members and logs (V046).

    Workspace 1, "Default", holds everything a 1.x installation had.
    """

    __tablename__ = 'workspaces'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False, unique=True)
    slug = Column(String(40), nullable=False, unique=True)
    # Whether the workspace may call models on the installation's provider keys
    allow_platform_keys = Column(Boolean, nullable=False, default=True)
    # JSON list of the PLATFORM_FEATURES enabled for the workspace (V048)
    platform_features = Column(Text, nullable=False, default='[]')
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    deleted_at = Column(DateTime, nullable=True)  # closed
    suspended_at = Column(DateTime, nullable=True)  # stopped until resumed (V048)


@event.listens_for(Workspace.__table__, "after_create")
def _create_default_workspace(table: Table, connection: Connection, **kw: Any) -> None:
    """A schema built by create_all gets the default workspace, as V046 gives a migrated one."""
    connection.execute(table.insert().values(id=DEFAULT_WORKSPACE_ID, name="Default", slug="default",
                                             platform_features=json.dumps(list(PLATFORM_FEATURES))))
    if connection.dialect.name == "postgresql":
        # The explicit id leaves the sequence at 1; the next workspace must get 2
        connection.execute(text("SELECT setval(pg_get_serial_sequence('workspaces', 'id'), "
                                "(SELECT MAX(id) FROM workspaces))"))


class WorkspaceMember(Base):
    """A user's membership of a workspace (V046).

    role is owner, admin or member. agent_roles is the JSON list matched against an
    agent's allowed_for_roles; it takes over from users.roles in a later phase. Until
    then both are derived from users.roles (shared/utils/workspaces.py).
    """

    __tablename__ = 'workspace_members'
    __table_args__ = (UniqueConstraint('workspace_id', 'user_id'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False)
    user_id = Column(String(255), ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False,
                     index=True)
    role = Column(String(20), nullable=False, default='member')
    agent_roles = Column(Text, nullable=False, default='["user"]')
    invited_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class WorkspaceInvitation(Base):
    """An invitation for one email to join one workspace with a role (V048).

    Only the hash of the link's token is stored. accepted_at and accepted_by are set
    when it is used, which it can be once, before expires_at.
    """

    __tablename__ = 'workspace_invitations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False,
                          index=True)
    email = Column(String(255), nullable=False)
    role = Column(String(20), nullable=False, default='member')
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    accepted_at = Column(DateTime, nullable=True)
    accepted_by = Column(String(255), nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class WorkspaceProviderKey(Base):
    """A workspace's own key for one model provider, with an optional base URL (V049).

    provider is one of the names the model code knows (google, openai, openrouter,
    ...). api_key is encrypted with MATE_SECRET_KEY and reads as plain text.
    """

    __tablename__ = 'workspace_provider_keys'
    __table_args__ = (UniqueConstraint('workspace_id', 'provider', name='uq_workspace_provider_keys'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, ForeignKey('workspaces.id', ondelete='CASCADE'), nullable=False)
    provider = Column(String(50), nullable=False)
    api_key = Column(EncryptedText, nullable=False)
    base_url = Column(String(1024), nullable=True)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class WorkspaceSetting(Base):
    """A workspace's own value for a setting the installation keeps in system_settings,
    such as the image model (V049). No row means the installation's value applies."""

    __tablename__ = 'workspace_settings'

    workspace_id = Column(Integer, ForeignKey('workspaces.id', ondelete='CASCADE'), primary_key=True)
    setting_key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=True)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class ModelGroup(Base):
    """A named, ordered list of models, for agents to name as group/<name> (V053).

    models is a JSON list of {"model", "confirmed"}; shared/utils/model_groups.py reads
    and checks it.
    """

    __tablename__ = 'model_groups'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(40), nullable=False, unique=True)
    label = Column(String(100), nullable=False)
    description = Column(String(500), nullable=True)
    # What each of its models must do
    needs_tools = Column(Boolean, nullable=False, default=False)
    needs_images = Column(Boolean, nullable=False, default=False)
    # Every model runs on the installation's own endpoints
    own_servers_only = Column(Boolean, nullable=False, default=False)
    models = Column(Text, nullable=False, default='[]')
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class WorkspaceModelGroup(Base):
    """A workspace's own list of models for a model group (V057), in place of the
    installation's for its agents. No row means the group's own list applies."""

    __tablename__ = 'workspace_model_groups'

    workspace_id = Column(Integer, ForeignKey('workspaces.id', ondelete='CASCADE'), primary_key=True)
    group_id = Column(Integer, ForeignKey('model_groups.id', ondelete='CASCADE'), primary_key=True)
    # [{"model": ..., "confirmed": [...]}], as model_groups.models
    models = Column(Text, nullable=False, default='[]')
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class AgentConfig(Base):
    """Model for agent configuration."""
    
    __tablename__ = 'agents_config'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False, unique=True)
    type = Column(String(50), nullable=False)  # llm, graph, loop
    model_name = Column(String(255), nullable=True)
    # An OpenAI-compatible endpoint this agent's model lives behind. Without it the
    # endpoint comes from provider env vars, so every agent shares one per provider
    # and none can point at an agent you already run elsewhere.
    model_base_url = Column(String(1024), nullable=True)
    model_api_key = Column(EncryptedText, nullable=True)  # Literal (encrypted with MATE_SECRET_KEY), or ${VAR} read from the environment
    # Re-run a request on this model when model_name still fails after retries.
    # Reached through the provider env vars, never model_base_url / model_api_key.
    fallback_model = Column(String(255), nullable=True)
    # EU AI Act Art. 50: people must be told they are interacting with an AI.
    # NULL text means the default disclosure is shown. Setting a waiver turns the
    # disclosure off, and the column holds the reason — so it cannot be switched
    # off without one being recorded.
    ai_disclosure = Column(Text, nullable=True)
    ai_disclosure_waiver = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    instruction = Column(Text, nullable=True)
    mcp_servers_config = Column(EncryptedSecrets("mcp_servers_config"), nullable=True)  # JSON object containing multiple MCP server configurations
    parent_agents = Column(Text, nullable=True)  # JSON array of parent agent names
    allowed_for_roles = Column(Text, nullable=True)  # JSON string of roles
    tool_config = Column(EncryptedSecrets("tool_config"), nullable=True)  # JSON string for tool configuration
    max_iterations = Column(Integer, nullable=True)  # For LoopAgent - maximum number of iterations
    planner_config = Column(Text, nullable=True)  # JSON string for planner configuration
    generate_content_config = Column(Text, nullable=True)  # JSON string for LLM generation config (temperature, top_p, etc.)
    input_schema = Column(Text, nullable=True)  # JSON string for input validation schema
    output_schema = Column(Text, nullable=True)  # JSON string for output structure schema
    include_contents = Column(Text, nullable=True)  # JSON array for managing context/history
    guardrail_config = Column(Text, nullable=True)  # JSON config for safety guardrails (PII, injection, content policy, etc.)
    disabled = Column(Boolean, nullable=False, default=False)  # Flag to disable agent
    hardcoded = Column(Boolean, nullable=False, default=False)  # Flag to mark agent as hardcoded (skip folder creation)
    expose_as_model = Column(Boolean, nullable=False, default=False)  # Flag to expose agent as model to API
    debug_mode = Column(Boolean, nullable=False, default=False)  # Show detailed error messages in chat
    # The agent's conversation retention (tool_config.conversations) as last confirmed in the
    # dashboard: days, "keep", or NULL for the workspace's default. Not part of to_dict, so it
    # doesn't travel with versions, exports and templates (conversation_retention.py)
    conversation_retention_confirmed = Column(String(10), nullable=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False, default=1)
    
    project = relationship("Project", back_populates="agents")
    
    # Note: Relationships are handled in the AgentManager class
    # to avoid complex self-referential relationship issues
    
    def get_parent_agents(self) -> list:
        """Get parent agents as a list."""
        try:
            return json.loads(self.parent_agents) if self.parent_agents else []
        except json.JSONDecodeError:
            return []
    
    def set_parent_agents(self, parent_agents: list):
        """Set parent agents from a list."""
        self.parent_agents = json.dumps(parent_agents) if parent_agents else None
    
    def add_parent_agent(self, parent_agent: str):
        """Add a parent agent to the list."""
        current_parents = self.get_parent_agents()
        if parent_agent not in current_parents:
            current_parents.append(parent_agent)
            self.set_parent_agents(current_parents)
    
    def remove_parent_agent(self, parent_agent: str):
        """Remove a parent agent from the list."""
        current_parents = self.get_parent_agents()
        if parent_agent in current_parents:
            current_parents.remove(parent_agent)
            self.set_parent_agents(current_parents)
    
    
    
    
    


    def has_parent_agent(self, parent_agent: str) -> bool:
        """Check if agent has a specific parent agent."""
        return parent_agent in self.get_parent_agents()
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'name': self.name,
            'type': self.type,
            'model_name': self.model_name,
            'model_base_url': self.model_base_url,
            'model_api_key': self.model_api_key,
            'fallback_model': self.fallback_model,
            'ai_disclosure': self.ai_disclosure,
            'ai_disclosure_waiver': self.ai_disclosure_waiver,
            'description': self.description,
            'instruction': self.instruction,
            'mcp_servers_config': self.mcp_servers_config,
            'parent_agents': self.get_parent_agents(),
            'allowed_for_roles': self.allowed_for_roles,
            'tool_config': self.tool_config,
            'planner_config': self.planner_config,
            'max_iterations': self.max_iterations,
            'generate_content_config': self.generate_content_config,
            'input_schema': self.input_schema,
            'output_schema': self.output_schema,
            'include_contents': self.include_contents,
            'guardrail_config': self.guardrail_config,
            'disabled': self.disabled,
            'hardcoded': self.hardcoded,
            'expose_as_model': self.expose_as_model,
            'debug_mode': self.debug_mode,
            'project_id': self.project_id,
            'project': self.project.to_dict() if self.project else None
        }


class AgentConfigVersion(Base):
    """Versioned snapshots of agent configurations for history, diff, and rollback."""

    __tablename__ = 'agent_config_versions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_config_id = Column(Integer, ForeignKey('agents_config.id', ondelete='CASCADE'), nullable=False)
    version_number = Column(Integer, nullable=False)
    config_snapshot = Column(Text, nullable=False)
    changed_by = Column(String(255), nullable=True)
    change_type = Column(String(50), nullable=False, default='update')
    tag = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    agent_config = relationship("AgentConfig", backref="versions")

    def get_snapshot(self) -> dict:
        try:
            snapshot = json.loads(self.config_snapshot) if self.config_snapshot else {}
        except json.JSONDecodeError:
            return {}
        return decrypt_snapshot(snapshot)

    def set_snapshot(self, snapshot: dict) -> None:
        """Store a snapshot, its secrets encrypted like the agent's own columns."""
        self.config_snapshot = json.dumps(encrypt_snapshot(snapshot))

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'agent_config_id': self.agent_config_id,
            'version_number': self.version_number,
            'config_snapshot': self.get_snapshot(),
            'changed_by': self.changed_by,
            'change_type': self.change_type,
            'tag': self.tag,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class AgentMove(Base):
    """An agent moved to another workspace (Move to workspace, #495), one row for each
    agent of the moved tree. Its conversations stay in the workspace it left: they are
    keyed by archive_name from then on, which agent_workspace() reads as
    from_workspace_id's, and the agent starts without them."""

    __tablename__ = 'agent_moves'

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String(255), nullable=False, index=True)
    archive_name = Column(String(128), nullable=True, unique=True)
    from_workspace_id = Column(Integer, nullable=False)
    from_project_id = Column(Integer, nullable=True)
    to_workspace_id = Column(Integer, nullable=False)
    to_project_id = Column(Integer, nullable=True)
    moved_by = Column(String(255), nullable=True)
    moved_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class ConversationDeletion(Base):
    """A conversation the caller asked not to store (`store: false` on /v1), until it is
    deleted: written before its run (V083). See shared/utils/unstored_conversations.py.
    conversation_key is a digest that finds it again when a tool's results come back."""

    __tablename__ = 'conversation_deletions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    app_name = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=False, unique=True)
    conversation_key = Column(String(255), nullable=False, index=True)
    due_at = Column(DateTime, nullable=False, index=True)
    attempts = Column(Integer, nullable=False, default=0)


class Skill(Base):
    """A skill of a workspace (#498, Agent Skills): a SKILL.md, and the reference files,
    assets and scripts of its folder, as text (shared/utils/skills.py)."""

    __tablename__ = 'skills'
    __table_args__ = (UniqueConstraint('workspace_id', 'name'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False, index=True)
    name = Column(String(64), nullable=False)
    description = Column(Text, nullable=False)
    skill_md = Column(Text, nullable=False)
    # JSON: {"references/x.md": "...", "scripts/run.py": "..."}
    files = Column(Text, nullable=True)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class SkillVersion(Base):
    """A skill as one save left it; deleted with the skill."""

    __tablename__ = 'skill_versions'
    __table_args__ = (UniqueConstraint('skill_id', 'version'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    skill_id = Column(Integer, ForeignKey('skills.id', ondelete='CASCADE'), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    name = Column(String(64), nullable=False)
    description = Column(Text, nullable=False)
    skill_md = Column(Text, nullable=False)
    files = Column(Text, nullable=True)
    saved_by = Column(String(255), nullable=True)
    saved_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class Credential(Base):
    """Model for storing tool credentials."""
    
    __tablename__ = 'credentials'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    app_name = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=False)
    credential_key = Column(String(500), nullable=False)
    credential_data = Column(Text, nullable=False)  # JSON serialized credential
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), 
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Create composite unique index for app_name + user_id + credential_key
    __table_args__ = (
        {'extend_existing': True}
    )
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'app_name': self.app_name,
            'user_id': self.user_id,
            'credential_key': self.credential_key,
            'credential_data': self.credential_data,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


# Memory Models for DBMemoryService

class MemorySession(Base):
    """Model for storing memory sessions."""
    
    __tablename__ = 'memory_sessions'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(255), nullable=False, unique=True)
    app_name = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), 
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationship to memory events
    events = relationship("MemoryEvent", back_populates="session", cascade="all, delete-orphan")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'session_id': self.session_id,
            'app_name': self.app_name,
            'user_id': self.user_id,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class MemoryEvent(Base):
    """Model for storing memory events."""
    
    __tablename__ = 'memory_events'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(255), ForeignKey('memory_sessions.session_id'), nullable=False)
    event_id = Column(String(255), nullable=False)  # Original event ID from session
    content = Column(JSON, nullable=True)  # Store event content as JSON
    author = Column(String(255), nullable=True)
    timestamp = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    # Relationship to memory session
    session = relationship("MemorySession", back_populates="events")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'session_id': self.session_id,
            'event_id': self.event_id,
            'content': self.content,
            'author': self.author,
            'timestamp': self.timestamp.isoformat() if self.timestamp else None,
            'created_at': self.created_at.isoformat() if self.created_at else None
        }


# File Search Models for RAG functionality

class FileSearchStore(Base):
    """Model for Gemini File Search stores."""
    
    __tablename__ = 'file_search_stores'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    store_name = Column(String(500), nullable=False, unique=True)  # Full store name from Gemini API
    display_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    created_by_agent = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    project = relationship("Project")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'store_name': self.store_name,
            'display_name': self.display_name,
            'description': self.description,
            'project_id': self.project_id,
            'created_by_agent': self.created_by_agent,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class AgentFileSearchStore(Base):
    """Many-to-many relationship between agents and file search stores."""
    
    __tablename__ = 'agent_file_search_stores'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String(255), nullable=False)
    store_id = Column(Integer, ForeignKey('file_search_stores.id'), nullable=False)
    is_primary = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    
    store = relationship("FileSearchStore")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'agent_name': self.agent_name,
            'store_id': self.store_id,
            'is_primary': self.is_primary,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'store': self.store.to_dict() if self.store else None
        }


class MemoryBlock(Base):
    """Model for local memory blocks (dynamic instructions, user facts, etc.)."""

    __tablename__ = 'memory_blocks'
    # Never reuse a deleted block's id: its history in memory_block_versions is
    # keyed on it. The migrations already say AUTOINCREMENT; this covers create_all.
    # The seed inserts in V002 rely on the (project_id, label) unique constraint.
    __table_args__ = (
        UniqueConstraint('project_id', 'label'),
        {'sqlite_autoincrement': True},
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    label = Column(String(500), nullable=False)
    value = Column(Text, nullable=False, default='')
    description = Column(Text, nullable=True)
    block_metadata = Column('metadata', Text, nullable=True)  # JSON string; 'metadata' reserved in Declarative
    embedding = Column(Text, nullable=True)  # JSON list of floats for semantic search
    embedding_model = Column(String(200), nullable=True)
    embedding_hash = Column(String(64), nullable=True)  # sha256 of the embedded text
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    project = relationship("Project")

    def get_metadata(self) -> Optional[dict]:
        """Get metadata as dict."""
        if not self.block_metadata:
            return None
        try:
            return json.loads(self.block_metadata)
        except json.JSONDecodeError:
            return None

    def set_metadata(self, data: Optional[dict]):
        """Set metadata from dict."""
        self.block_metadata = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        """Convert to dict compatible with block API (block_id, label, value, etc.)."""
        return {
            'block_id': str(self.id),
            'label': self.label,
            'value': self.value,
            'description': self.description,
            'metadata': self.get_metadata(),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class MemoryBlockVersion(Base):
    """A memory block as it was after one write, for history and restore.

    block_id has no foreign key: a deleted block keeps its history, which is what
    lets it be restored.
    """

    __tablename__ = 'memory_block_versions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    project_id = Column(Integer, ForeignKey('projects.id', ondelete='CASCADE'), nullable=False)
    block_id = Column(Integer, nullable=False)
    version_number = Column(Integer, nullable=False)
    label = Column(String(500), nullable=False)
    value = Column(Text, nullable=False, default='')
    description = Column(Text, nullable=True)
    block_metadata = Column('metadata', Text, nullable=True)
    changed_by = Column(String(255), nullable=True)
    change_type = Column(String(50), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def to_dict(self) -> dict:
        try:
            metadata = json.loads(self.block_metadata) if self.block_metadata else None
        except json.JSONDecodeError:
            metadata = None
        return {
            'id': self.id,
            'block_id': str(self.block_id),
            'version_number': self.version_number,
            'label': self.label,
            'value': self.value,
            'description': self.description,
            'metadata': metadata,
            'changed_by': self.changed_by,
            'change_type': self.change_type,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class AuditLog(Base):
    """Append-only audit log. Evidence toward EU AI Act Art. 12. No UPDATE/DELETE on application side."""

    __tablename__ = 'audit_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    actor = Column(String(255), nullable=False)
    action = Column(String(100), nullable=False)
    resource_type = Column(String(100), nullable=False)
    resource_id = Column(String(500), nullable=True)
    details = Column(Text, nullable=True)  # JSON string for portability (SQLite/MySQL/PostgreSQL)
    ip_address = Column(String(45), nullable=True)
    # The project the entry is about: the agent's, or the project itself; NULL for
    # installation-wide entries (V044, shared/utils/log_projects.py)
    project_id = Column(Integer, nullable=True)
    # That project's workspace (V046); NULL for installation-wide entries too
    workspace_id = Column(Integer, nullable=True)

    def get_details(self) -> Optional[dict]:
        if not self.details:
            return None
        try:
            return json.loads(self.details)
        except json.JSONDecodeError:
            return None

    def set_details(self, data: Optional[dict]):
        self.details = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'timestamp': self.timestamp.isoformat() if self.timestamp else None,
            'actor': self.actor,
            'action': self.action,
            'resource_type': self.resource_type,
            'resource_id': self.resource_id,
            'details': self.get_details(),
            'ip_address': self.ip_address,
        }


class ApprovalRequest(Base):
    """A tool call an agent paused on for approval (require_confirmation), V050.

    Written by the agent runtime when it emits the adk_request_confirmation call
    (shared/utils/approval_service.py). project_id, workspace_id and trigger_id
    are copied, not foreign keys, so the history stays when those are deleted.
    """

    __tablename__ = 'approval_requests'
    __table_args__ = (
        UniqueConstraint('session_id', 'confirmation_call_id', name='uq_approval_requests_call'),
        Index('idx_approval_requests_status', 'status'),
        Index('idx_approval_requests_workspace_time', 'workspace_id', 'requested_at'),
        Index('idx_approval_requests_invocation', 'invocation_id'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    # pending | approved | rejected | expired | cancelled
    status = Column(String(20), nullable=False, default='pending')
    agent_name = Column(String(255), nullable=False)
    project_id = Column(Integer, nullable=True)
    workspace_id = Column(Integer, nullable=True)
    # Where the paused run lives
    app_name = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=False)
    invocation_id = Column(String(255), nullable=True)
    # The answer carries confirmation_call_id; tool_call_id is the model's own call
    confirmation_call_id = Column(String(255), nullable=False)
    tool_call_id = Column(String(255), nullable=True)
    tool_name = Column(String(255), nullable=False)
    tool_args = Column(Text, nullable=True)  # JSON, capped (approval_service.MAX_ARGS_CHARS)
    hint = Column(Text, nullable=True)
    # chat | api | trigger | slack | telegram | whatsapp | eval (response_metrics.resolve_origin) | a2a | mcp (run_surface)
    source = Column(String(20), nullable=False, default='chat')
    trigger_id = Column(Integer, nullable=True)
    requested_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at = Column(DateTime, nullable=True)
    decided_by = Column(String(255), nullable=True)
    decided_via = Column(String(20), nullable=True)  # chat | inbox | system
    decided_at = Column(DateTime, nullable=True)
    note = Column(Text, nullable=True)
    resume_status = Column(String(20), nullable=True)
    resume_result = Column(Text, nullable=True)
    # V051: who may answer (chat, inbox, either; NULL is chat), and when the answer reached the run
    approver = Column(String(10), nullable=True)
    # An agent role whose members decide it too, besides owners and admins (V058)
    approver_role = Column(String(100), nullable=True)
    answered_at = Column(DateTime, nullable=True)
    # The A2A task the run serves, for an A2A run: the decision resumes that task (V060)
    a2a_task_id = Column(String(255), nullable=True)
    # The condition of the rule that made the call ask (require_confirmation.rules, V061)
    matched_rule = Column(String(600), nullable=True)
    # Why the answer after the decision didn't reach the person's channel (V084)
    delivery_error = Column(String(500), nullable=True)
    # Set when a signed-in person was there (person_stamp.py): MATE's own address, '' when
    # unknown. The run the inbox resumes then has them again, and their accounts (V089)
    person_base = Column(String(500), nullable=True)

    def get_tool_args(self) -> Any:
        if not self.tool_args:
            return None
        try:
            return json.loads(self.tool_args)
        except json.JSONDecodeError:
            return self.tool_args

    def to_dict(self) -> dict:
        def iso(value):
            return value.isoformat() if value else None
        return {
            'id': self.id,
            'status': self.status,
            'agent_name': self.agent_name,
            'app_name': self.app_name,
            'user_id': self.user_id,
            'session_id': self.session_id,
            'tool_name': self.tool_name,
            'tool_args': self.get_tool_args(),
            'hint': self.hint,
            'matched_rule': self.matched_rule,
            'source': self.source,
            'trigger_id': self.trigger_id,
            'requested_at': iso(self.requested_at),
            'expires_at': iso(self.expires_at),
            'decided_by': self.decided_by,
            'decided_via': self.decided_via,
            'decided_at': iso(self.decided_at),
            'note': self.note,
            'resume_status': self.resume_status,
            'resume_result': self.resume_result,
            'delivery_error': self.delivery_error,
            'approver': self.approver or 'chat',
        }


class SystemSetting(Base):
    """A server-wide setting an admin changes in the dashboard.

    A stored value wins over the matching environment variable; no row means
    the environment (or the code's default) applies. See shared/utils/system_settings.py.
    """

    __tablename__ = 'system_settings'

    setting_key = Column(String(100), primary_key=True)
    value = Column(Text, nullable=True)
    updated_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class WidgetApiKey(Base):
    """Model for embeddable chat widget API keys, scoped to a project and root agent."""

    __tablename__ = 'widget_api_keys'

    id = Column(Integer, primary_key=True, autoincrement=True)
    api_key = Column(String(255), unique=True, nullable=False, index=True)
    # Separate secret for the /widget/api admin routes: api_key is embedded in
    # customer pages and therefore public, admin_key never leaves the dashboard.
    admin_key = Column(String(255), unique=True, nullable=True, index=True)
    # For a standalone build forwarding its ratings: only this key may send the rated
    # question and answer, which the server cannot check. Kept out of web pages.
    feedback_key = Column(String(255), unique=True, nullable=True, index=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    agent_name = Column(String(255), nullable=False)
    label = Column(String(255), nullable=True)
    allowed_origins = Column(Text, nullable=True)  # JSON array of allowed origins, null = all
    is_active = Column(Boolean, default=True, nullable=False)
    widget_config = Column(Text, nullable=True)  # JSON: greeting, theme, button color, etc.
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    project = relationship("Project")

    def get_allowed_origins(self) -> Optional[list]:
        if not self.allowed_origins:
            return None
        try:
            return json.loads(self.allowed_origins)
        except json.JSONDecodeError:
            return None

    def set_allowed_origins(self, origins: Optional[list]):
        self.allowed_origins = json.dumps(origins) if origins else None

    def get_widget_config(self) -> dict:
        if not self.widget_config:
            return {}
        try:
            return json.loads(self.widget_config)
        except json.JSONDecodeError:
            return {}

    def set_widget_config(self, config: dict):
        self.widget_config = json.dumps(config) if config else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'api_key': self.api_key,
            'admin_key': self.admin_key,
            'feedback_key': self.feedback_key,
            'project_id': self.project_id,
            'agent_name': self.agent_name,
            'label': self.label,
            'allowed_origins': self.get_allowed_origins(),
            'is_active': self.is_active,
            'widget_config': self.get_widget_config(),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class ChannelIntegration(Base):
    """Links an external chat platform (Slack, Discord, ...) to a MATE root agent."""

    __tablename__ = 'channel_integrations'

    id = Column(Integer, primary_key=True, autoincrement=True)
    platform = Column(String(30), nullable=False, default='slack')  # slack|discord|teams|whatsapp|viber
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    agent_name = Column(String(255), nullable=False)
    label = Column(String(255), nullable=True)
    # Slack team/workspace id; one integration per team (V047)
    team_id = Column(String(64), nullable=True, unique=True, index=True)
    # As Slack's auth.test named the team of bot_token (V052); NULL: team_id was typed in
    team_name = Column(String(255), nullable=True)
    bot_token = Column(EncryptedText, nullable=True)  # xoxb-... token used to post replies; encrypted
    signing_secret = Column(EncryptedText, nullable=True)  # verifies inbound request signatures; encrypted
    config = Column(Text, nullable=True)  # JSON per-integration options; nothing reads it yet
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    project = relationship("Project")

    def get_config(self) -> dict:
        if not self.config:
            return {}
        try:
            return json.loads(self.config)
        except json.JSONDecodeError:
            return {}

    def set_config(self, config: dict):
        self.config = json.dumps(config) if config else None

    def to_dict(self, include_secrets: bool = False) -> dict:
        data = {
            'id': self.id,
            'platform': self.platform,
            'project_id': self.project_id,
            'agent_name': self.agent_name,
            'label': self.label,
            'team_id': self.team_id,
            'team_name': self.team_name,
            'config': self.get_config(),
            'is_active': self.is_active,
            # False for one an import, a template, a copy or a move carried without it
            'has_token': bool(self.bot_token),
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_secrets:
            data['bot_token'] = self.bot_token
            data['signing_secret'] = self.signing_secret
        return data


class WizardSession(Base):
    """Tracks a public Agent Builder Wizard run and the trial it provisioned."""

    __tablename__ = 'wizard_sessions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_token = Column(String(64), unique=True, nullable=False, index=True)
    tier = Column(String(20), nullable=True)  # tier1, tier2, tier3, tier4
    step_data = Column(Text, nullable=True)  # JSON: accumulated step inputs
    status = Column(String(30), nullable=False, default='started')  # started|provisioning|provisioned|lead_submitted|failed|expired
    trial_project_id = Column(Integer, ForeignKey('projects.id', ondelete='SET NULL'), nullable=True)
    widget_api_key = Column(String(255), nullable=True)
    root_agent_name = Column(String(255), nullable=True)
    partner_key = Column(String(100), nullable=True)
    client_ip = Column(String(64), nullable=True)
    origin = Column(String(500), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at = Column(DateTime, nullable=True)

    def get_step_data(self) -> dict:
        try:
            return json.loads(self.step_data) if self.step_data else {}
        except json.JSONDecodeError:
            return {}

    def set_step_data(self, data: dict):
        self.step_data = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'session_token': self.session_token,
            'tier': self.tier,
            'step_data': self.get_step_data(),
            'status': self.status,
            'trial_project_id': self.trial_project_id,
            'widget_api_key': self.widget_api_key,
            'root_agent_name': self.root_agent_name,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
        }


class WizardLead(Base):
    """A captured lead from the Agent Builder Wizard (contact + chosen tier + trial refs)."""

    __tablename__ = 'wizard_leads'

    id = Column(Integer, primary_key=True, autoincrement=True)
    wizard_session_id = Column(Integer, ForeignKey('wizard_sessions.id', ondelete='SET NULL'), nullable=True)
    tier = Column(String(20), nullable=True)
    name = Column(String(255), nullable=True)
    email = Column(String(320), nullable=False)
    company = Column(String(255), nullable=True)
    phone = Column(String(64), nullable=True)
    message = Column(Text, nullable=True)
    requirements = Column(Text, nullable=True)  # JSON for Tier 4 structured form
    estimated_price = Column(String(64), nullable=True)  # snapshot of shown estimate
    partner_key = Column(String(100), nullable=True)  # which embedding site/partner this lead came from
    trial_project_id = Column(Integer, nullable=True)  # denormalized so lead survives trial cleanup
    trial_widget_key = Column(String(255), nullable=True)
    agent_snapshot = Column(Text, nullable=True)  # JSON export of the trial agent(s) + memory blocks
    status = Column(String(30), nullable=False, default='new')  # new|contacted|converted|archived
    client_ip = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def get_requirements(self) -> dict:
        try:
            return json.loads(self.requirements) if self.requirements else {}
        except json.JSONDecodeError:
            return {}

    def set_requirements(self, data: dict):
        self.requirements = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'wizard_session_id': self.wizard_session_id,
            'tier': self.tier,
            'name': self.name,
            'email': self.email,
            'company': self.company,
            'phone': self.phone,
            'message': self.message,
            'requirements': self.get_requirements(),
            'estimated_price': self.estimated_price,
            'partner_key': self.partner_key,
            'trial_project_id': self.trial_project_id,
            'trial_widget_key': self.trial_widget_key,
            'has_snapshot': bool(self.agent_snapshot),
            'status': self.status,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class WizardConfig(Base):
    """Key-value store for Agent Builder Wizard settings (e.g. tier pricing) edited from the dashboard."""

    __tablename__ = 'wizard_config'

    config_key = Column(String(100), primary_key=True)
    config_value = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)


class WizardPartner(Base):
    """A site/partner that embeds the wizard: own pricing, allowed origins, lead attribution."""

    __tablename__ = 'wizard_partners'

    id = Column(Integer, primary_key=True, autoincrement=True)
    partner_key = Column(String(100), unique=True, nullable=False, index=True)
    name = Column(String(255), nullable=True)
    allowed_origins = Column(Text, nullable=True)  # JSON array of origins; null/empty = any
    contact_email = Column(String(320), nullable=True)
    default_lang = Column(String(10), nullable=True)
    pricing = Column(Text, nullable=True)  # JSON {default_currency, prices:{tier:{cur:str}}}
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    def get_allowed_origins(self) -> list:
        try:
            return json.loads(self.allowed_origins) if self.allowed_origins else []
        except json.JSONDecodeError:
            return []

    def set_allowed_origins(self, origins):
        self.allowed_origins = json.dumps(origins) if origins else None

    def get_pricing(self) -> dict:
        try:
            return json.loads(self.pricing) if self.pricing else {}
        except json.JSONDecodeError:
            return {}

    def set_pricing(self, data):
        self.pricing = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'partner_key': self.partner_key,
            'name': self.name,
            'allowed_origins': self.get_allowed_origins(),
            'contact_email': self.contact_email,
            'default_lang': self.default_lang,
            'pricing': self.get_pricing(),
            'is_active': self.is_active,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class ShopOrder(Base):
    """An order placed through the e-commerce shop tools (shop_tools / shop_service).

    Persisted only for real deployments (those that set a partner_key); wizard trial
    widgets do not configure a partner key, so their test orders are not stored.
    """

    __tablename__ = 'shop_orders'

    id = Column(Integer, primary_key=True, autoincrement=True)
    order_id = Column(String(32), nullable=False, index=True)  # human-facing code, e.g. ORD-1A2B3C4D
    partner_key = Column(String(100), nullable=True, index=True)  # which merchant/site this order belongs to
    shop_name = Column(String(255), nullable=True)
    customer_name = Column(String(255), nullable=True)
    customer_email = Column(String(320), nullable=True)
    items = Column(Text, nullable=True)  # JSON array of {id,name,price,quantity,line_total}
    currency = Column(String(10), nullable=True)
    total = Column(Float, nullable=True)
    note = Column(Text, nullable=True)
    status = Column(String(30), nullable=False, default='new')  # new|contacted|fulfilled|cancelled
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    def get_items(self) -> list:
        try:
            return json.loads(self.items) if self.items else []
        except json.JSONDecodeError:
            return []

    def set_items(self, data):
        self.items = json.dumps(data) if data else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'order_id': self.order_id,
            'partner_key': self.partner_key,
            'shop_name': self.shop_name,
            'customer_name': self.customer_name,
            'customer_email': self.customer_email,
            'items': self.get_items(),
            'currency': self.currency,
            'total': self.total,
            'note': self.note,
            'status': self.status,
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


class PersonalAccessToken(Base):
    """Model for user Personal Access Tokens (PATs)."""
    
    __tablename__ = 'personal_access_tokens'
    
    id = Column(Integer, primary_key=True, autoincrement=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True) # SHA-256 hash
    token_prefix = Column(String(16), nullable=False) # e.g. "mate_pat_abcdef"
    name = Column(String(255), nullable=False) # Label (e.g., "OpenCode VS Code")
    user_id = Column(String(255), ForeignKey('users.user_id', ondelete='CASCADE'), nullable=False)
    # Its workspace (V046); 1.x code paths write the default one
    workspace_id = Column(Integer, nullable=False, default=DEFAULT_WORKSPACE_ID,
                          server_default=str(DEFAULT_WORKSPACE_ID))
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    # A request with the token after it expired: the last one, and how many, counted at
    # most once a minute (server/pat_auth.py), for the token_refused alert
    last_refused_at = Column(DateTime, nullable=True)
    refused_count = Column(Integer, nullable=False, default=0)
    
    user = relationship("User")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'token_prefix': self.token_prefix,
            'name': self.name,
            'user_id': self.user_id,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'last_used_at': self.last_used_at.isoformat() if self.last_used_at else None,
            'expires_at': self.expires_at.isoformat() if self.expires_at else None,
            'last_refused_at': self.last_refused_at.isoformat() if self.last_refused_at else None,
            'refused_count': self.refused_count or 0,
        }


class ClientApp(Base):
    """A client app that calls the workspace's agents on /v1 with a key of its own (V080,
    #649 part 1), without being a person. client_app_agents names the agents it may call,
    client_app_keys its keys. See shared/utils/client_apps.py."""

    __tablename__ = 'client_apps'
    __table_args__ = (Index('idx_client_apps_workspace', 'workspace_id'),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False)
    name = Column(String(255), nullable=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)


class ClientAppAgent(Base):
    """An agent a client app may call (V080)."""

    __tablename__ = 'client_app_agents'
    __table_args__ = (
        UniqueConstraint('app_id', 'agent_name', name='uq_client_app_agents'),
        Index('idx_client_app_agents_agent', 'agent_name'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    app_id = Column(Integer, nullable=False)
    agent_name = Column(String(255), nullable=False)


class ClientAppKey(Base):
    """One of a client app's keys (V080): its SHA-256 hash, and the start of it to tell it
    by. An app has as many as it needs, so a new version ships a new one while the
    versions already installed keep theirs. Revoking a key deletes the row."""

    __tablename__ = 'client_app_keys'
    __table_args__ = (
        UniqueConstraint('key_hash', name='uq_client_app_keys_hash'),
        Index('idx_client_app_keys_app', 'app_id'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    app_id = Column(Integer, nullable=False)
    name = Column(String(255), nullable=False)
    key_hash = Column(String(64), nullable=False)
    key_prefix = Column(String(24), nullable=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    last_used_at = Column(DateTime, nullable=True)


class AppAuthorizationCode(Base):
    """A code the browser hands a signed-in app on its loopback address (V063), exchanged
    once with the PKCE verifier (server/app_tokens.py). Only its hash is kept."""

    __tablename__ = 'app_authorization_codes'

    id = Column(Integer, primary_key=True, autoincrement=True)
    code_hash = Column(String(64), unique=True, nullable=False)
    user_id = Column(String(255), nullable=False)
    client_id = Column(String(64), nullable=False)
    device_name = Column(String(100), nullable=False)
    redirect_uri = Column(String(255), nullable=False)
    code_challenge = Column(String(128), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at = Column(DateTime, nullable=False)


class AppToken(Base):
    """An app signed in as a person (V063): its access and refresh tokens, as SHA-256
    hashes. A refresh replaces both. Every refresh token of one sign-in carries its
    refresh_family (V064), so one replaced before, used again, is told
    (server/app_tokens.py). No foreign key: the user is checked on every use, and
    deleting a user deletes their rows."""

    __tablename__ = 'app_tokens'
    __table_args__ = (
        Index('idx_app_tokens_user_id', 'user_id'),
        Index('idx_app_tokens_previous_refresh_hash', 'previous_refresh_hash'),
        Index('uq_app_tokens_refresh_family', 'refresh_family', unique=True),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String(255), nullable=False)
    client_id = Column(String(64), nullable=False)
    device_name = Column(String(100), nullable=False)
    access_hash = Column(String(64), unique=True, nullable=False)
    access_expires_at = Column(DateTime, nullable=False)
    refresh_hash = Column(String(64), unique=True, nullable=False)
    refresh_expires_at = Column(DateTime, nullable=False)
    previous_refresh_hash = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    # The sign-in's id in its refresh tokens (V064); NULL for one made before
    refresh_family = Column(String(64), nullable=True)
    refreshed_at = Column(DateTime, nullable=True)  # when the refresh token was last replaced

    def to_dict(self) -> dict:
        """What the person's Connected apps list shows: no hash. Times in UTC, marked so."""
        def utc(value: Optional[datetime]) -> Optional[str]:
            if value is None:
                return None
            return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()
        return {
            'id': self.id,
            'client_id': self.client_id,
            'device_name': self.device_name,
            'created_at': utc(self.created_at),
            'last_used_at': utc(self.last_used_at),
        }


class RateLimitConfig(Base):
    """Model for rate limit and budget configuration per user, agent, or project."""

    __tablename__ = 'rate_limit_config'

    id = Column(Integer, primary_key=True, autoincrement=True)
    scope = Column(String(20), nullable=False)  # rate_limit_service.SCOPES
    scope_id = Column(String(500), nullable=False)
    # Its workspace (V046); 1.x code paths write the default one
    workspace_id = Column(Integer, nullable=False, default=DEFAULT_WORKSPACE_ID,
                          server_default=str(DEFAULT_WORKSPACE_ID))
    requests_per_minute = Column(Integer, nullable=True)
    tokens_per_hour = Column(Integer, nullable=True)
    tokens_per_day = Column(Integer, nullable=True)
    tokens_per_month = Column(Integer, nullable=True)
    max_tokens_per_request = Column(Integer, nullable=True)
    # Spend in US dollars over the last 24 hours / 30 days, priced calls only
    usd_per_day = Column(Float, nullable=True)
    usd_per_month = Column(Float, nullable=True)
    # Treat calls without a price in the period as over the dollar budget
    block_unpriced = Column(Boolean, nullable=False, default=False)
    # Agent scope: count what the agent's sub-agents use too
    include_sub_agents = Column(Boolean, nullable=False, default=False)
    action_on_limit = Column(String(20), nullable=False, default='block')  # warn, throttle, block
    alert_thresholds = Column(Text, nullable=True)  # JSON array e.g. [80, 90, 100]
    alert_webhook_url = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    def get_alert_thresholds(self) -> list:
        if not self.alert_thresholds:
            return [80, 90, 100]
        try:
            return json.loads(self.alert_thresholds)
        except json.JSONDecodeError:
            return [80, 90, 100]

    def set_alert_thresholds(self, thresholds: list):
        self.alert_thresholds = json.dumps(thresholds) if thresholds else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'scope': self.scope,
            'scope_id': self.scope_id,
            'requests_per_minute': self.requests_per_minute,
            'tokens_per_hour': self.tokens_per_hour,
            'tokens_per_day': self.tokens_per_day,
            'tokens_per_month': self.tokens_per_month,
            'max_tokens_per_request': self.max_tokens_per_request,
            'usd_per_day': self.usd_per_day,
            'usd_per_month': self.usd_per_month,
            'block_unpriced': bool(self.block_unpriced),
            'include_sub_agents': bool(self.include_sub_agents),
            'action_on_limit': self.action_on_limit,
            'alert_thresholds': self.get_alert_thresholds(),
            'alert_webhook_url': self.alert_webhook_url,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class FileSearchDocument(Base):
    """Model for documents/files in file search stores."""

    __tablename__ = 'file_search_documents'

    id = Column(Integer, primary_key=True, autoincrement=True)
    store_id = Column(Integer, ForeignKey('file_search_stores.id'), nullable=False)
    document_name = Column(String(500), nullable=False)  # Full document name from Gemini API
    display_name = Column(String(255), nullable=True)
    file_path = Column(String(1000), nullable=True)  # Original file path if available
    file_size = Column(Integer, nullable=True)  # Use Integer for SQLite compatibility
    mime_type = Column(String(255), nullable=True)
    status = Column(String(50), nullable=False, default='processing')  # processing, completed, failed
    uploaded_by_agent = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                       onupdate=lambda: datetime.now(timezone.utc), nullable=False)
    
    store = relationship("FileSearchStore")
    
    def to_dict(self) -> dict:
        """Convert model instance to dictionary."""
        return {
            'id': self.id,
            'store_id': self.store_id,
            'document_name': self.document_name,
            'display_name': self.display_name,
            'file_path': self.file_path,
            'file_size': self.file_size,
            'mime_type': self.mime_type,
            'status': self.status,
            'uploaded_by_agent': self.uploaded_by_agent,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None
        }


class TestCase(Base):
    """Eval test case: an input/expected-output pair used to score an agent version."""

    __tablename__ = 'test_cases'

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String(255), nullable=False)
    version_id = Column(Integer, ForeignKey('agent_config_versions.id', ondelete='SET NULL'), nullable=True)
    input = Column(Text, nullable=False)
    expected_output = Column(Text, nullable=False)
    eval_method = Column(String(50), nullable=False, default='exact_match')
    judge_model = Column(String(255), nullable=True)
    threshold = Column(Float, nullable=False, default=0.7)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    created_by = Column(String(255), nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    # The rated-down response this case was made from, so it is not added twice
    source_feedback_id = Column(Integer, nullable=True)
    # Its workspace (V046); 1.x code paths write the default one
    workspace_id = Column(Integer, nullable=False, default=DEFAULT_WORKSPACE_ID,
                          server_default=str(DEFAULT_WORKSPACE_ID))

    version = relationship("AgentConfigVersion")
    results = relationship("EvalResult", back_populates="test_case", cascade="all, delete-orphan")

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'agent_name': self.agent_name,
            'version_id': self.version_id,
            'input': self.input,
            'expected_output': self.expected_output,
            'eval_method': self.eval_method,
            'judge_model': self.judge_model,
            'threshold': self.threshold,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'created_by': self.created_by,
            'is_active': self.is_active,
            'source_feedback_id': self.source_feedback_id,
        }


class EvalResult(Base):
    """Result of running a single test case against a specific agent version."""

    __tablename__ = 'eval_results'

    id = Column(Integer, primary_key=True, autoincrement=True)
    test_case_id = Column(Integer, ForeignKey('test_cases.id', ondelete='CASCADE'), nullable=False)
    version_id = Column(Integer, ForeignKey('agent_config_versions.id', ondelete='CASCADE'), nullable=False)
    actual_output = Column(Text, nullable=True)
    score = Column(Float, nullable=True)
    passed = Column(Boolean, nullable=True)
    eval_method = Column(String(50), nullable=False)
    details = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    run_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    # The model that answered, from the run's token_usage_logs rows, and its group: an agent
    # on a group changes model without a new version. NULL for a typed-in output.
    model_name = Column(String(255), nullable=True)
    model_group = Column(String(40), nullable=True)

    test_case = relationship("TestCase", back_populates="results")
    version = relationship("AgentConfigVersion")

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'test_case_id': self.test_case_id,
            'version_id': self.version_id,
            'actual_output': self.actual_output,
            'score': self.score,
            'passed': self.passed,
            'eval_method': self.eval_method,
            'details': self.details,
            'error': self.error,
            'run_at': self.run_at.isoformat() if self.run_at else None,
            'model_name': self.model_name,
            'model_group': self.model_group,
        }


class OnlineEvalScore(Base):
    """A judge's score of one of an agent's real conversations (online evals, V066).

    One row per agent and session, made before the judge is called, so two processes
    never score a conversation twice. See shared/utils/online_evals.py.
    """

    __tablename__ = 'online_eval_scores'

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=True)
    # pending | scored | skipped | error
    status = Column(String(20), nullable=False, default='pending')
    # The share of the criteria met, 0.0-1.0; NULL unless scored
    score = Column(Float, nullable=True)
    # JSON: {"criteria": [{"criterion", "met", "reasoning"}], "reasoning"}
    details = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    judge_model = Column(String(255), nullable=True)
    conversation_ended_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    scored_at = Column(DateTime, nullable=True)
    # The agent's project and workspace when the row was written, as on the other logs
    project_id = Column(Integer, nullable=True)
    workspace_id = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint('agent_name', 'session_id', name='uq_online_eval_agent_session'),
        Index('ix_online_eval_agent_created', 'agent_name', 'created_at'),
    )


class PersonMemory(Base):
    """A short fact a root agent remembers about a person (memory per person, V070).

    person is the run's end-user tag (id:<hmac>, shared/utils/end_users.py), never the
    value it was made from. via is user, widget or app, and via_id the widget key's id
    or the token owner's user id. embedding is float32 little-endian bytes as in
    knowledge_chunks; NULL when no embedding model is set. kind tells a memory from a
    profile fact (V073). See shared/utils/person_memory.py.
    """

    __tablename__ = 'person_memories'

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False)
    project_id = Column(Integer, nullable=True)
    agent_name = Column(String(255), nullable=False)
    person = Column(String(40), nullable=False)
    via = Column(String(10), nullable=False)
    via_id = Column(String(255), nullable=True)
    content = Column(Text, nullable=False)
    embedding = Column(LargeBinary, nullable=True)
    embedding_model = Column(String(255), nullable=True)
    dimensions = Column(Integer, nullable=True)
    # The conversation the fact last came from
    session_id = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    # When it was last added, confirmed or changed
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    # memory (extracted by long-term memory) or profile (kept with remember_about_user), V073
    kind = Column(String(10), nullable=False, default='memory', server_default='memory')

    __table_args__ = (
        Index('ix_person_memories_person', 'workspace_id', 'agent_name', 'person'),
        Index('ix_person_memories_expires', 'expires_at'),
    )


class ChannelLink(Base):
    """A person's chat account (a Telegram user id) linked to their MATE user (V077,
    #587 2.2), so their click on Approve there is theirs. A row waits with code_hash, the
    sha256 of a one-time code, until the code is sent to the bot; external_id is then
    set and the code cleared. A link holds in the workspace whose bot the code was sent
    to (workspace_id, V078). See shared/utils/channel_links.py."""

    __tablename__ = 'channel_links'
    __table_args__ = (
        UniqueConstraint('platform', 'external_id', 'workspace_id', name='uq_channel_links_external'),
        UniqueConstraint('code_hash', name='uq_channel_links_code'),
        Index('idx_channel_links_user', 'user_id'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    platform = Column(String(20), nullable=False)
    external_id = Column(String(64), nullable=True)
    user_id = Column(String(255), nullable=False)
    # The workspace whose bot linked it; NULL while the code waits (V078)
    workspace_id = Column(Integer, nullable=True)
    code_hash = Column(String(64), nullable=True)
    code_expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    linked_at = Column(DateTime, nullable=True)


class AccountConnection(Base):
    """What the MCP SDK's OAuth keeps for people who connect an account of their own to an
    agent's MCP server (V087, #672 1.1): a person's tokens for one root agent and server
    (kind "tokens"), and for a short while a sign-in in progress or a client registration.
    value is encrypted. revision is new with every write, so a write names the value it
    replaces. See shared/utils/account_connections.py."""

    __tablename__ = 'account_connections'
    __table_args__ = (
        UniqueConstraint('store_key', name='uq_account_connections_key'),
        Index('idx_account_connections_user', 'user_id'),
        Index('idx_account_connections_agent', 'agent_config_id'),
        Index('idx_account_connections_expires', 'expires_at'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    store_key = Column(String(128), nullable=False)
    kind = Column(String(32), nullable=False)
    # Whose it is; all NULL for a sign-in in progress, which the SDK keeps by its state
    user_id = Column(String(255), nullable=True)
    workspace_id = Column(Integer, nullable=True)
    agent_config_id = Column(Integer, nullable=True)
    server_url = Column(Text, nullable=True)
    value = Column(EncryptedText, nullable=False)
    revision = Column(String(32), nullable=False)
    expires_at = Column(DateTime, nullable=True)  # NULL: doesn't expire
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    last_used_at = Column(DateTime, nullable=True)


class Handoff(Base):
    """A conversation handed to a person, an operator of the workspace (V074, #587 1.1).

    open_session is handoff.open_key of the conversation (agent, user, session) while
    the hand-over is waiting or taken, NULL once it ends, so one conversation has at most
    one open hand-over. channel and
    channel_ref say where the person is (widget and its key, slack and its thread,
    client). See shared/utils/handoff.py and documents/design/operator-handoff.md.
    """

    __tablename__ = 'handoffs'
    __table_args__ = (
        UniqueConstraint('open_session', name='uq_handoffs_open_session'),
        Index('idx_handoffs_workspace_status', 'workspace_id', 'status'),
        Index('idx_handoffs_session', 'session_id'),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    # waiting | taken | closed | expired | cancelled
    status = Column(String(20), nullable=False, default='waiting')
    workspace_id = Column(Integer, nullable=True)
    project_id = Column(Integer, nullable=True)
    agent_name = Column(String(255), nullable=False)
    app_name = Column(String(255), nullable=False)
    user_id = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=False)
    open_session = Column(String(255), nullable=True)
    channel = Column(String(20), nullable=True)
    channel_ref = Column(String(255), nullable=True)
    person = Column(String(40), nullable=True)
    # tool | rule | operator
    reason = Column(String(20), nullable=False)
    started_by = Column(String(255), nullable=True)
    note = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    operator = Column(String(255), nullable=True)
    new_messages = Column(Integer, nullable=False, default=0)
    started_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    expires_at = Column(DateTime, nullable=True)
    taken_at = Column(DateTime, nullable=True)
    closed_at = Column(DateTime, nullable=True)
    # When the team was told and the summary written (handoff_prepare.py, V076)
    prepared_at = Column(DateTime, nullable=True)
    # JSON: {event id: why the person's chat platform refused it} (V090)
    undelivered = Column(Text, nullable=True)


class MemoryExtraction(Base):
    """How far a conversation was read for memories (V070): one row per agent and session,
    claimed before the model is called. See shared/utils/memory_extraction.py."""

    __tablename__ = 'memory_extractions'

    id = Column(Integer, primary_key=True, autoincrement=True)
    agent_name = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=False)
    person = Column(String(40), nullable=True)
    # running | done | skipped | error
    status = Column(String(20), nullable=False, default='running')
    # The start of the last response read
    extracted_through = Column(DateTime, nullable=True)
    # The conversation's turns read so far: the next reading starts after them
    events_read = Column(Integer, nullable=False, default=0)
    model = Column(String(255), nullable=True)
    error = Column(Text, nullable=True)
    claimed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, nullable=True)
    project_id = Column(Integer, nullable=True)
    workspace_id = Column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint('agent_name', 'session_id', name='uq_memory_extraction_agent_session'),
    )


class AgentTrigger(Base):
    """Autonomous trigger for an agent: cron, webhook, file_watch, or event_bus."""

    __tablename__ = 'agent_triggers'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    trigger_type = Column(String(50), nullable=False, default='cron')
    agent_name = Column(String(255), nullable=False)
    project_id = Column(Integer, ForeignKey('projects.id', ondelete='CASCADE'), nullable=False)
    prompt = Column(Text, nullable=False, default='')
    cron_expression = Column(String(100), nullable=True)
    webhook_path = Column(String(255), nullable=True, unique=True)
    fire_key_hash = Column(String(255), nullable=True)
    # HMAC secret for signing the request body. Unlike the fire key this is not
    # hashed — verifying a signature means recomputing it — so it is encrypted
    # with MATE_SECRET_KEY instead. Never returned by to_dict().
    signing_secret = Column(EncryptedText, nullable=True)
    require_signature = Column(Boolean, nullable=False, default=False)
    output_type = Column(String(50), nullable=False, default='memory_block')
    output_config = Column(EncryptedSecrets("output_config"), nullable=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    last_fired_at = Column(DateTime, nullable=True)
    last_result = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    project = relationship("Project")

    def get_output_config(self) -> dict:
        try:
            return json.loads(self.output_config) if self.output_config else {}
        except json.JSONDecodeError:
            return {}

    def set_output_config(self, config: dict) -> None:
        self.output_config = json.dumps(config) if config else None

    def get_last_result(self) -> Optional[dict]:
        try:
            return json.loads(self.last_result) if self.last_result else None
        except json.JSONDecodeError:
            return None

    def set_last_result(self, result: Optional[dict]) -> None:
        self.last_result = json.dumps(result) if result else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'trigger_type': self.trigger_type,
            'agent_name': self.agent_name,
            'project_id': self.project_id,
            'prompt': self.prompt,
            'cron_expression': self.cron_expression,
            'webhook_path': self.webhook_path,
            'require_signature': bool(self.require_signature),
            # The secret itself is shown once at creation and never again.
            'has_signing_secret': bool(self.signing_secret),
            'output_type': self.output_type,
            'output_config': mask('output_config', self.get_output_config()),
            'is_enabled': self.is_enabled,
            'last_fired_at': self.last_fired_at.isoformat() if self.last_fired_at else None,
            'last_result': self.get_last_result(),
            'created_by': self.created_by,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class ResponseFeedback(Base):
    """A visitor's thumbs up/down on one agent response.

    Keyed by the invocation id, which is what ties a rating to the response's cost
    and latency. One rating per message, changed in place rather than appended.
    """

    __tablename__ = 'response_feedback'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(String(255), nullable=False)
    message_id = Column(String(255), nullable=False)
    agent_name = Column(String(255), nullable=True)
    project_id = Column(Integer, ForeignKey('projects.id', ondelete='CASCADE'), nullable=True)
    rating = Column(String(10), nullable=False)  # up | down
    comment = Column(Text, nullable=True)
    # Sent by a standalone build, whose sessions this server cannot read. NULL for
    # MATE's own chats, where the exchange is read from the session.
    question = Column(Text, nullable=True)
    answer = Column(Text, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (UniqueConstraint('session_id', 'message_id', name='uq_rf_session_message'),)

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'session_id': self.session_id,
            'message_id': self.message_id,
            'agent_name': self.agent_name,
            'project_id': self.project_id,
            'rating': self.rating,
            'comment': self.comment,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class AgentResponse(Base):
    """One row per agent invocation: how long the whole response took, and where from.

    token_usage_logs records per-LLM-call cost but no duration, and the HTTP layer
    cannot supply one — six of the eight surfaces that invoke an agent bypass the
    proxy entirely. This is written at the runtime's invocation boundary instead, so
    every transport is covered by the same code.
    """

    __tablename__ = 'agent_responses'

    id = Column(Integer, primary_key=True, autoincrement=True)
    invocation_id = Column(String(255), nullable=False)
    session_id = Column(String(255), nullable=True)
    user_id = Column(String(255), nullable=True)
    agent_name = Column(String(255), nullable=True)
    # chat | api | widget | app:<client id> | trigger | slack | telegram | whatsapp | eval | mcp | a2a — see run_origin()
    origin = Column(String(80), nullable=False, default='chat')
    started_at = Column(DateTime, nullable=False)
    duration_ms = Column(Integer, nullable=True)
    status = Column(String(50), nullable=False, default='SUCCESS')
    # The agent's project when the row was written; kept when the agent is renamed,
    # moved or deleted (V044, shared/utils/log_projects.py)
    project_id = Column(Integer, nullable=True)
    # That project's workspace, copied the same way (V046)
    workspace_id = Column(Integer, nullable=True)

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'invocation_id': self.invocation_id,
            'session_id': self.session_id,
            'user_id': self.user_id,
            'agent_name': self.agent_name,
            'origin': self.origin,
            'started_at': self.started_at.isoformat() if self.started_at else None,
            'duration_ms': self.duration_ms,
            'status': self.status,
        }


class AlertRule(Base):
    """Notification rule: a condition over recorded events, a destination, a cooldown.

    Scoped like RateLimitConfig rather than by project_id: budgets have to target
    users and agents, and neither has a project foreign key.
    """

    __tablename__ = 'alert_rules'

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    scope = Column(String(20), nullable=False)  # user | agent | project | global
    scope_id = Column(String(255), nullable=True)  # NULL only when scope='global'
    # Its workspace (V046); 1.x code paths write the default one
    workspace_id = Column(Integer, nullable=False, default=DEFAULT_WORKSPACE_ID,
                          server_default=str(DEFAULT_WORKSPACE_ID))
    condition_type = Column(String(50), nullable=False)  # agent_error_count | budget_threshold | guardrail_count | model_fallback_count
    condition_config = Column(Text, nullable=True)
    destination_type = Column(String(50), nullable=False)  # http | email | slack | discord
    destination_config = Column(EncryptedSecrets("destination_config"), nullable=True)
    cooldown_seconds = Column(Integer, nullable=False, default=3600)
    is_enabled = Column(Boolean, nullable=False, default=True)
    # The durable cooldown: read before every evaluation, so a restart cannot
    # forget that a rule already fired.
    last_fired_at = Column(DateTime, nullable=True)
    last_state = Column(Text, nullable=True)
    last_error = Column(Text, nullable=True)
    fire_count = Column(Integer, nullable=False, default=0)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    def get_condition_config(self) -> dict:
        try:
            return json.loads(self.condition_config) if self.condition_config else {}
        except json.JSONDecodeError:
            return {}

    def set_condition_config(self, config: dict) -> None:
        self.condition_config = json.dumps(config) if config else None

    def get_destination_config(self) -> dict:
        try:
            return json.loads(self.destination_config) if self.destination_config else {}
        except json.JSONDecodeError:
            return {}

    def set_destination_config(self, config: dict) -> None:
        self.destination_config = json.dumps(config) if config else None

    def get_last_state(self) -> dict:
        try:
            return json.loads(self.last_state) if self.last_state else {}
        except json.JSONDecodeError:
            return {}

    def set_last_state(self, state: Optional[dict]) -> None:
        self.last_state = json.dumps(state) if state else None

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description,
            'scope': self.scope,
            'scope_id': self.scope_id,
            'condition_type': self.condition_type,
            'condition_config': self.get_condition_config(),
            'destination_type': self.destination_type,
            'destination_config': mask('destination_config', self.get_destination_config()),
            'cooldown_seconds': self.cooldown_seconds,
            'is_enabled': self.is_enabled,
            'last_fired_at': self.last_fired_at.isoformat() if self.last_fired_at else None,
            'last_state': self.get_last_state(),
            'last_error': self.last_error,
            'fire_count': self.fire_count,
            'created_by': self.created_by,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'updated_at': self.updated_at.isoformat() if self.updated_at else None,
        }


class LangGraphSession(Base):
    """Session metadata for the LangGraph runtime (AGENT_FRAMEWORK=langgraph).

    Graph state lives in the LangGraph checkpointer tables; this table exists to
    serve the ADK-compatible session HTTP contract (list/get/delete, state dict).
    """

    __tablename__ = 'lg_sessions'

    id = Column(String(255), primary_key=True)  # session id (uuid or client-provided)
    app_name = Column(String(255), nullable=False, index=True)
    user_id = Column(String(255), nullable=False, index=True)
    state = Column(Text, nullable=True)  # JSON dict of session state (tool state_delta flushes)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    events = relationship("LangGraphEvent", back_populates="session", cascade="all, delete-orphan")

    def get_state(self) -> dict:
        try:
            return json.loads(self.state) if self.state else {}
        except json.JSONDecodeError:
            return {}

    def set_state(self, state: dict) -> None:
        self.state = json.dumps(state) if state else None


class LangGraphEvent(Base):
    """Completed events for a LangGraph session, stored in ADK Event wire shape.

    Exists purely to serve GET /apps/{app}/users/{uid}/sessions/{sid} history;
    only complete events are persisted (no streaming partials).
    """

    __tablename__ = 'lg_events'

    id = Column(String(255), primary_key=True)  # event id (uuid)
    session_id = Column(String(255), ForeignKey('lg_sessions.id', ondelete='CASCADE'), nullable=False, index=True)
    author = Column(String(255), nullable=True)
    invocation_id = Column(String(255), nullable=True)
    content = Column(Text, nullable=True)  # JSON: {role, parts:[...]}
    actions = Column(Text, nullable=True)  # JSON: {transfer_to_agent, escalate, artifact_delta, state_delta}
    usage_metadata = Column(Text, nullable=True)  # JSON: {prompt_token_count, candidates_token_count, total_token_count}
    custom_metadata = Column(Text, nullable=True)  # JSON: customMetadata, e.g. mate_handoff, mate_operator (V075)
    timestamp = Column(Float, nullable=False, default=lambda: datetime.now(timezone.utc).timestamp())

    session = relationship("LangGraphSession", back_populates="events")

    def to_adk_event(self) -> dict:
        """Serialize to the ADK Event JSON shape the dashboard/widget parse."""
        event = {
            'id': self.id,
            'author': self.author,
            'invocationId': self.invocation_id,
            'timestamp': self.timestamp,
        }
        try:
            event['content'] = json.loads(self.content) if self.content else None
        except json.JSONDecodeError:
            event['content'] = None
        try:
            actions = json.loads(self.actions) if self.actions else None
        except json.JSONDecodeError:
            actions = None
        if actions:
            event['actions'] = actions
        try:
            usage = json.loads(self.usage_metadata) if self.usage_metadata else None
        except json.JSONDecodeError:
            usage = None
        if usage:
            event['usageMetadata'] = usage
        try:
            custom = json.loads(self.custom_metadata) if self.custom_metadata else None
        except json.JSONDecodeError:
            custom = None
        if custom:
            event['customMetadata'] = custom
        return event



class KnowledgeSource(Base):
    """A source of a project's knowledge: an upload, a site, a drive or a bucket (V068,
    V069).

    embedding_model is the source's own; NULL follows KNOWLEDGE_EMBEDDING_MODEL, and a
    source with no model is searched by keyword. See shared/utils/knowledge_store.py,
    and knowledge_sync.py for config, credentials, the schedule and the sync's state.
    """

    __tablename__ = 'knowledge_sources'

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False)
    project_id = Column(Integer, nullable=False)
    # upload | site | gdrive | s3 | client (a person's folder, sent by an app)
    kind = Column(String(20), nullable=False)
    name = Column(String(255), nullable=False)
    embedding_model = Column(String(255), nullable=True)
    # The kind's settings, JSON: a site's url, a folder id, a bucket and prefix
    config = Column(Text, nullable=True)
    # The kind's secrets, JSON, encrypted with MATE_SECRET_KEY; never sent back
    credentials = Column(EncryptedText, nullable=True)
    # A five-field cron expression (UTC); NULL syncs only when asked
    schedule = Column(String(100), nullable=True)
    next_sync_at = Column(DateTime, nullable=True)
    last_sync_at = Column(DateTime, nullable=True)
    sync_started_at = Column(DateTime, nullable=True)
    # idle | syncing | ok | error
    status = Column(String(20), nullable=False, default='idle')
    error = Column(Text, nullable=True)
    created_by = Column(String(255), nullable=True)
    # A client source is one person's (V079): only their runs search it, unless sharing
    # is 'yes'. NULL for every other source
    owner_user_id = Column(String(255), nullable=True)
    # NULL, 'requested' by the owner, or 'yes' once an admin allowed it
    sharing = Column(String(20), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (Index('ix_knowledge_sources_project', 'project_id'),)


class KnowledgeDocument(Base):
    """One file or page of a knowledge source (V068, V069)."""

    __tablename__ = 'knowledge_documents'

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False)
    project_id = Column(Integer, nullable=False)
    source_id = Column(Integer, nullable=False)
    # The path, URL or file id the source knows the document by
    external_id = Column(String(1000), nullable=False)
    title = Column(String(500), nullable=True)
    url = Column(String(2000), nullable=True)
    # sha256 of the document's text, so an unchanged document isn't embedded again
    content_hash = Column(String(64), nullable=True)
    # What the source says of its version (modified time, ETag), so an unchanged
    # document isn't read again; NULL where the source says nothing
    version = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc),
                        onupdate=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (Index('ix_knowledge_documents_source', 'source_id'),)


class KnowledgeChunk(Base):
    """A piece of a knowledge document, with its vector when its source has a model (V068).

    embedding is float32 little-endian bytes of `dimensions` numbers made by
    `embedding_model`; NULL for a chunk searched by keyword only. The keyword index is
    the database's own (PostgreSQL content_search, SQLite knowledge_chunks_fts, MySQL
    FULLTEXT), made by the migration and not mapped here.
    """

    __tablename__ = 'knowledge_chunks'

    id = Column(Integer, primary_key=True, autoincrement=True)
    workspace_id = Column(Integer, nullable=False)
    project_id = Column(Integer, nullable=False)
    source_id = Column(Integer, nullable=False)
    document_id = Column(Integer, nullable=False)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(LargeBinary, nullable=True)
    embedding_model = Column(String(255), nullable=True)
    dimensions = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)

    __table_args__ = (
        Index('ix_knowledge_chunks_vectors', 'project_id', 'embedding_model', 'dimensions'),
        Index('ix_knowledge_chunks_document', 'document_id'),
        Index('ix_knowledge_chunks_source', 'source_id'),
    )

# Registers the listeners that keep each user's membership of the default workspace
# in line with users.roles, wherever users are written. Imported last: it imports
# the models above.
from . import workspaces  # noqa: E402,F401

# Moves the expiry of an agent's memories when its retention changes, wherever the
# agent is written (person_memory.retime_on_update)
from . import person_memory  # noqa: E402,F401

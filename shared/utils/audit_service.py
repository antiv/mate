"""
Audit logging service.

An append-only record of who changed what, when. This is evidence toward
record-keeping obligations such as EU AI Act Art. 12 — it is not compliance,
which is a property of a deployed system and its operator, not of a log.
Append-only log: no UPDATE/DELETE from application code.
Retention: configurable auto-delete after N days (AUDIT_RETENTION_DAYS).
"""

import json
import logging
import os
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from .database_client import get_database_client
from .models import AuditLog

logger = logging.getLogger(__name__)

# Action constants for consistency
ACTION_AGENT_CREATE = "agent.create"
ACTION_AGENT_UPDATE = "agent.update"
ACTION_AGENT_DELETE = "agent.delete"
ACTION_AGENT_CLONE = "agent.clone"
ACTION_AGENT_COPY_TO_WORKSPACE = "agent.copy_to_workspace"
ACTION_AGENT_MOVE_TO_WORKSPACE = "agent.move_to_workspace"
ACTION_PROJECT_MOVE_TO_WORKSPACE = "project.move_to_workspace"
ACTION_USER_CREATE = "user.create"
ACTION_USER_UPDATE = "user.update"
ACTION_USER_DELETE = "user.delete"
ACTION_PROJECT_CREATE = "project.create"
ACTION_PROJECT_UPDATE = "project.update"
ACTION_PROJECT_DELETE = "project.delete"
ACTION_CONFIG_CHANGE = "config.change"
ACTION_RBAC_DENIAL = "rbac.denial"
ACTION_LOGIN = "auth.login"
ACTION_LOGOUT = "auth.logout"
ACTION_KEY_CREATE = "widget_key.create"
ACTION_KEY_UPDATE = "widget_key.update"
ACTION_KEY_DELETE = "widget_key.delete"
ACTION_RATE_LIMIT_CREATE = "rate_limit.create"
ACTION_RATE_LIMIT_UPDATE = "rate_limit.update"
ACTION_RATE_LIMIT_DELETE = "rate_limit.delete"
ACTION_MIGRATION_RUN = "migration.run"
ACTION_MIGRATION_ROLLBACK = "migration.rollback"
ACTION_SERVER_START = "server.start"
ACTION_SERVER_STOP = "server.stop"
ACTION_SERVER_RESTART = "server.restart"
ACTION_AGENT_ACCESS = "agent.access"
ACTION_AGENT_ROLLBACK = "agent.rollback"
ACTION_MODEL_FALLBACK = "agent.model_fallback"
# Turning off the Art. 50 "you are talking to an AI" notice is a compliance
# decision, not a preference, so it is recorded separately from agent.update.
ACTION_DISCLOSURE_WAIVED = "agent.disclosure_waived"
ACTION_DISCLOSURE_RESTORED = "agent.disclosure_restored"
ACTION_TEMPLATE_IMPORT = "template.import"
ACTION_TEMPLATE_DELETE = "template.delete"
ACTION_TEMPLATE_CREATE = "template.create"
ACTION_TEMPLATE_SYNC = "template.sync"
ACTION_AGENTS_IMPORT = "agents.import"
ACTION_FILE_STORE_CREATE = "file_store.create"
ACTION_FILE_STORE_DELETE = "file_store.delete"
ACTION_MEMORY_BLOCK_CREATE = "memory_block.create"
ACTION_MEMORY_BLOCK_UPDATE = "memory_block.update"
ACTION_MEMORY_BLOCK_DELETE = "memory_block.delete"
ACTION_MEMORY_BLOCK_RESTORE = "memory_block.restore"
# A Playground run makes real model calls, with the agent's tools, as the eval
# user; this entry names the admin who started it and what was compared.
ACTION_PLAYGROUND_RUN = "evals.playground_run"

RESOURCE_AGENT = "agent"
RESOURCE_USER = "user"
RESOURCE_PROJECT = "project"
RESOURCE_WIDGET_KEY = "widget_key"
RESOURCE_RATE_LIMIT = "rate_limit"
RESOURCE_MIGRATION = "migration"
RESOURCE_SERVER = "server"
RESOURCE_FILE_STORE = "file_store"
RESOURCE_MEMORY_BLOCK = "memory_block"
RESOURCE_TEMPLATE = "template"
RESOURCE_AUTH = "auth"
RESOURCE_WORKSPACE = "workspace"

# Platform → Workspaces (server/platform_workspace_routes.py)
ACTION_WORKSPACE_CREATE = "workspace.create"
ACTION_WORKSPACE_UPDATE = "workspace.update"
ACTION_WORKSPACE_SUSPEND = "workspace.suspend"
ACTION_WORKSPACE_RESUME = "workspace.resume"
ACTION_WORKSPACE_CLOSE = "workspace.close"

# Client apps and their keys (server/client_app_routes.py)
RESOURCE_CLIENT_APP = "client_app"
ACTION_CLIENT_APP_CREATE = "client_app.create"
ACTION_CLIENT_APP_UPDATE = "client_app.update"
ACTION_CLIENT_APP_DELETE = "client_app.delete"
ACTION_CLIENT_APP_KEY_CREATE = "client_app_key.create"
ACTION_CLIENT_APP_KEY_REVOKE = "client_app_key.revoke"

# Workspace members (server/member_routes.py)
RESOURCE_MEMBER = "workspace_member"
ACTION_MEMBER_UPDATE = "member.update"
ACTION_MEMBER_REMOVE = "member.remove"
ACTION_MEMBER_LEAVE = "member.leave"

# Workspace invitations (server/invitation_routes.py)
RESOURCE_INVITATION = "workspace_invitation"
ACTION_INVITATION_CREATE = "invitation.create"
ACTION_INVITATION_REVOKE = "invitation.revoke"
ACTION_INVITATION_ACCEPT = "invitation.accept"

# A workspace's provider keys and settings (server/workspace_model_routes.py)
RESOURCE_PROVIDER_KEY = "provider_key"
ACTION_PROVIDER_KEY_SET = "provider_key.set"
ACTION_PROVIDER_KEY_DELETE = "provider_key.delete"
RESOURCE_WORKSPACE_SETTING = "workspace_setting"
ACTION_WORKSPACE_SETTING_UPDATE = "workspace_setting.update"
# A workspace sets, changes or drops its own list of models for a model group
ACTION_WORKSPACE_MODEL_GROUP_UPDATE = "workspace_model_group.update"

# Platform → Model groups (server/model_group_routes.py)
RESOURCE_SKILL = "skill"
ACTION_SKILL_CREATE = "skill.create"
ACTION_SKILL_UPDATE = "skill.update"
ACTION_SKILL_DELETE = "skill.delete"

# An agent's memories of people (server/memory_routes.py): resource agent, no content
ACTION_PERSON_MEMORY_DELETE = "person_memory.delete"

# Conversations whose time was up, one entry per agent and pass (conversation_retention.py):
# resource agent, how many, never whose
ACTION_CONVERSATIONS_EXPIRE = "conversations.expire"
# The same, for those an admin deleted by age on Session Tracking
ACTION_CONVERSATIONS_DELETE = "conversations.delete"

RESOURCE_MODEL_GROUP = "model_group"
ACTION_MODEL_GROUP_CREATE = "model_group.create"
ACTION_MODEL_GROUP_UPDATE = "model_group.update"
ACTION_MODEL_GROUP_DELETE = "model_group.delete"
# The group's agents' eval suites run on a changed list before it is saved
ACTION_MODEL_GROUP_EVALS = "model_group.evals_run"

# A conversation handed to an operator, and its end (shared/utils/handoff.py): resource
# agent, no message text
ACTION_HANDOFF_START = "handoff.start"
ACTION_HANDOFF_EXPIRE = "handoff.expire"
ACTION_HANDOFF_TAKE = "handoff.take"
ACTION_HANDOFF_ANSWER = "handoff.answer"
# An answer the agent's output guardrails blocked; it was not sent
ACTION_HANDOFF_ANSWER_BLOCKED = "handoff.answer_blocked"
ACTION_HANDOFF_CLOSE = "handoff.close"

# An app signed in as a person, or signed out (server/app_tokens.py)
RESOURCE_APP = "app"
ACTION_APP_SIGN_IN = "app.sign_in"
ACTION_APP_REVOKE = "app.revoke"

# Accounts people connect to an agent's MCP servers (connected_accounts.py); the resource
# is the agent
ACTION_ACCOUNT_CONNECT = "account.connect"
ACTION_ACCOUNT_DISCONNECT = "account.disconnect"


def _client_ip(request: Any) -> Optional[str]:
    """Extract client IP from a FastAPI Request.

    X-Forwarded-For is only honoured when TRUSTED_PROXY_HOSTS names the proxies
    that set it. With the default ("*", i.e. nothing verified) any client could
    forge the header and write arbitrary text into the audit trail.
    """
    if request is None:
        return None
    trusted = os.getenv("TRUSTED_PROXY_HOSTS", "*").strip()
    if trusted and trusted != "*":
        forwarded = getattr(request, "headers", None) and request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    client = getattr(request, "client", None)
    if client:
        return getattr(client, "host", None)
    return None


def log(
    actor: str,
    action: str,
    resource_type: str,
    resource_id: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    request: Any = None,
    project_id: Optional[int] = None,
    workspace_id: Optional[int] = None,
) -> None:
    """
    Append a single audit log entry. Never raises; logs and swallows errors.

    project_id is the project the entry is about. Left out, it is taken from the
    agent or project named by resource_id; pass it when that is already gone.
    workspace_id is taken from the project; pass it when the project is gone.
    """
    ip = _client_ip(request) if request is not None else None
    db = get_database_client()
    if not db:
        logger.warning("Audit log: no database client, skipping log")
        return
    session = db.get_session()
    if not session:
        logger.warning("Audit log: no session, skipping log")
        return
    try:
        from .workspaces import workspace_of_project
        if project_id is None:
            from .log_projects import project_of_audit_entry
            project_id = project_of_audit_entry(session, resource_type, resource_id)
        entry = AuditLog(
            actor=actor or "system",
            action=action,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            ip_address=ip,
            project_id=project_id,
            workspace_id=workspace_id or workspace_of_project(session, project_id),
        )
        entry.set_details(details)
        session.add(entry)
        session.commit()
    except Exception as e:
        logger.warning("Audit log write failed: %s", e)
        try:
            session.rollback()
        except Exception:
            pass
    finally:
        session.close()


def run_retention() -> Dict[str, Any]:
    """
    Delete audit log entries older than AUDIT_RETENTION_DAYS.
    Returns dict with deleted_count and cutoff date.
    """
    days = int(os.getenv("AUDIT_RETENTION_DAYS", "0"))
    if days <= 0:
        return {"deleted_count": 0, "retention_days": 0, "message": "Retention disabled (AUDIT_RETENTION_DAYS <= 0)"}
    db = get_database_client()
    if not db:
        return {"error": "No database client", "deleted_count": 0}
    session = db.get_session()
    if not session:
        return {"error": "No session", "deleted_count": 0}
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        deleted = session.query(AuditLog).filter(AuditLog.timestamp < cutoff).delete()
        session.commit()
        logger.info("Audit retention: deleted %d rows older than %s", deleted, cutoff.isoformat())
        return {"deleted_count": deleted, "retention_days": days, "cutoff": cutoff.isoformat()}
    except Exception as e:
        logger.warning("Audit retention failed: %s", e)
        try:
            session.rollback()
        except Exception:
            pass
        return {"error": str(e), "deleted_count": 0}
    finally:
        session.close()


def get_retention_days() -> int:
    """Return configured retention days (0 = keep forever)."""
    return max(0, int(os.getenv("AUDIT_RETENTION_DAYS", "0")))

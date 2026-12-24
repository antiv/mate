"""
Per-response metrics: how long one agent invocation took, and where it came from.

Recorded at the runtime's invocation boundary rather than in the HTTP layer. Only
two of the eight surfaces that invoke an agent go through the auth server's proxy —
the widget, the OpenAI-compatible endpoint, MCP, triggers, Slack and evals all open
their own client straight to the agent process — so the HTTP layer cannot see most
responses. The runtime sees all of them.

Where a run came from is recorded where the auth server can tell, and guessed only
where it can't. The auth server puts the surface on the run's custom_metadata under
METADATA_KEY, in place of anything the caller put there: chat through the proxy, api on
the OpenAI API, widget, and app:<client id> for a connected app's token. A run without
it is classified by run_surface (A2A) and then by resolve_origin. The run boundary keeps
the result in a context variable, so every usage row the run writes carries it.
"""

import logging
import re
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from .database_client import get_database_client
from .models import AgentResponse

logger = logging.getLogger(__name__)

ORIGINS = ('chat', 'api', 'widget', 'trigger', 'slack', 'telegram', 'whatsapp', 'eval', 'mcp', 'a2a')

# On a run's custom_metadata, put there by the auth server only
METADATA_KEY = "mate_origin"
# What the auth server stamps; an app's client id is server/app_tokens.valid_client_id's
STAMPED_PATTERN = re.compile(r"(?:chat|api|widget|app:[a-z0-9][a-z0-9-]{0,63})\Z")
APP_PREFIX = "app:"

_run_origin: ContextVar[Optional[str]] = ContextVar("mate_run_origin", default=None)

# Each internal caller already stamps something distinctive on the run; these are the
# markers, in one place so they can be tested and kept honest.
#   trigger  shared/utils/trigger_runner.py:339   user_id="trigger_runner"
#   eval     shared/utils/dashboard/dashboard_server.py:128  user_id="eval_runner"
#   api      server/openai_routes.py:128          session_id="openai_sess_…", "openai_once_…"
#   slack    server/slack_routes.py:272           session_id="slack_…"
#   telegram, whatsapp  shared/utils/channels  session_id="telegram_…", "whatsapp_…"
#   mcp      shared/utils/mcp/agent_mcp_server.py session_id="mcp_sess_…"
#   eval     shared/utils/online_evals.py         user_id="online_eval" (the judge's calls)
# A2A is told by run_surface, and the auth server's surfaces by METADATA_KEY.
_USER_ID_ORIGINS = {
    'trigger_runner': 'trigger',
    'eval_runner': 'eval',
    'online_eval': 'eval',
}
_SESSION_PREFIX_ORIGINS = (
    ('openai_sess_', 'api'),
    ('openai_once_', 'api'),
    ('slack_', 'slack'),
    ('telegram_', 'telegram'),
    ('whatsapp_', 'whatsapp'),
    ('mcp_sess_', 'mcp'),
)


def resolve_origin(user_id: Optional[str], session_id: Optional[str]) -> str:
    """Classify an invocation so background work can be kept out of user-facing stats."""
    if user_id and user_id in _USER_ID_ORIGINS:
        return _USER_ID_ORIGINS[user_id]
    if session_id:
        for prefix, origin in _SESSION_PREFIX_ORIGINS:
            if session_id.startswith(prefix):
                return origin
    return 'chat'


def of_metadata(metadata: Any) -> Optional[str]:
    """The origin on a run's custom_metadata, when it is one the auth server stamps."""
    if not isinstance(metadata, dict):
        return None
    value = metadata.get(METADATA_KEY)
    return value if isinstance(value, str) and STAMPED_PATTERN.match(value) else None


def run_origin(metadata: Any, user_id: Optional[str], session_id: Optional[str]) -> str:
    """Where a run came from: what the auth server stamped, else A2A, else the guess."""
    from .run_surface import current as current_surface
    return of_metadata(metadata) or current_surface() or resolve_origin(user_id, session_id)


def set_run_origin(origin: Optional[str]) -> Token:
    """At the run boundary: the origin of the usage rows written in this context."""
    return _run_origin.set(origin)


def current_run_origin() -> Optional[str]:
    """The origin the run being served set, or None outside a run."""
    return _run_origin.get()


def stamp(payload: Dict[str, Any], origin: str) -> None:
    """Puts the origin on a run request, in place of anything the caller put there."""
    from .end_users import stamp_metadata
    stamp_metadata(payload, METADATA_KEY, origin)


def _session():
    """A DB session, or None. Never raises — this runs beside a live response."""
    try:
        db_client = get_database_client()
        if not db_client or not db_client.is_connected():
            return None
        return db_client.get_session()
    except Exception as e:
        logger.warning("Response metrics unavailable: %s", e)
        return None


def start_response(invocation_id: str, started_at: Optional[datetime] = None,
                   session_id: Optional[str] = None, user_id: Optional[str] = None,
                   agent_name: Optional[str] = None, origin: Optional[str] = None) -> bool:
    """Open a RUNNING row for an invocation. `origin` is run_origin()'s; without it the
    row's origin is guessed from the ids.

    Written up front rather than on completion because ADK does not guarantee the
    after-run hook on a failed invocation — `_run_with_plugins` calls it after the
    event loop rather than in a finally (google/adk/runners.py:1413). A row left
    RUNNING is therefore a response that errored or never finished, which is worth
    seeing rather than losing.
    """
    session = _session()
    if not session:
        return False
    try:
        from .log_projects import scope_of_agent
        session.add(AgentResponse(
            invocation_id=invocation_id,
            session_id=session_id,
            user_id=user_id,
            agent_name=agent_name,
            **scope_of_agent(session, agent_name),
            origin=origin or resolve_origin(user_id, session_id),
            started_at=started_at or datetime.now(timezone.utc),
            duration_ms=None,
            status='RUNNING',
        ))
        session.commit()
        return True
    except Exception as e:
        session.rollback()
        logger.warning("Failed to open agent response %s: %s", invocation_id, e)
        return False
    finally:
        session.close()


def finish_response(invocation_id: str, duration_ms: int,
                    status: str = 'SUCCESS') -> bool:
    """Close the RUNNING row for an invocation with its duration."""
    session = _session()
    if not session:
        return False
    try:
        updated = session.query(AgentResponse).filter(
            AgentResponse.invocation_id == invocation_id,
            AgentResponse.status == 'RUNNING',
        ).update({'duration_ms': duration_ms, 'status': status},
                 synchronize_session=False)
        session.commit()
        return updated > 0
    except Exception as e:
        session.rollback()
        logger.warning("Failed to close agent response %s: %s", invocation_id, e)
        return False
    finally:
        session.close()

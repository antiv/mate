"""
Approve and Reject in Slack, for a request that waits in the approvals inbox.

An agent's notify {"type": "slack", "channel": "..."} (approval_config.py) posts the
request through its workspace's Slack integration: that integration's bot token, with
chat.postMessage, and two buttons. The integration is the one of the agent, else the
workspace's oldest active one.

A click comes back to /integrations/slack/interactions (server/slack_routes.py), signed
with the integration's signing secret. decide() then, off the request path:

- takes only a request of the integration's own MATE workspace;
- asks Slack for the clicker's email (users.info, which needs the bot's users:read and
  users:read.email scopes) and finds the MATE user with it who may decide there: an
  owner or admin of the workspace, for the default workspace's integration a platform
  administrator, or a member holding the agent role the request names (approver_role),
  for a run not their own. Anyone else is told so, in a message only they see, and
  nothing happens;
- decides through approval_service.claim_decision, as the inbox does, so a request is
  decided once and audited, with decided_via "slack" and the Slack user beside it;
- resumes the run as the inbox does, and replaces the message's buttons with the
  outcome, through the interaction's response_url (only ever Slack's own host).

The Slack user is who Slack says it is: outside the default workspace, the workspace's
own admins set the integration's secret and token, so they choose whom a click names.
That reaches only their own workspace's requests, which they may decide anyway.
"""

import logging
import os
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlparse

import httpx

from . import approval_notify, approval_service

logger = logging.getLogger(__name__)

SLACK_API = "https://slack.com/api"
ACTION_APPROVE = "mate_approval_approve"
ACTION_REJECT = "mate_approval_reject"
DECISIONS = {ACTION_APPROVE: "approve", ACTION_REJECT: "reject"}
TIMEOUT = 10.0


def is_approval_action(action_id: Optional[str]) -> bool:
    return action_id in DECISIONS


def channel_destination(destination: Optional[Dict[str, Any]]) -> Optional[str]:
    """The Slack channel a destination names for the workspace's Slack app, else None."""
    if not destination or destination.get("type") != "slack":
        return None
    channel = str(destination.get("channel") or "").strip()
    return channel or None


# --------------------------------------------------------------------------- #
# The message
# --------------------------------------------------------------------------- #

def _escape(text: Any) -> str:
    """Slack reads <...> as links and mentions; these three are its escapes."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def blocks(request: Dict[str, Any], outcome: Optional[str] = None) -> List[Dict[str, Any]]:
    """The message's blocks: what waits, and the buttons, or the outcome in their place."""
    body = approval_notify.payload(request)
    found: List[Dict[str, Any]] = [
        {"type": "section", "text": {"type": "mrkdwn", "text": (
            f"*{_escape(body['agent'])}* is waiting for approval to run *{_escape(body['tool'])}*")}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": _escape(
            f"From {body['source']} · arguments: {body['arguments']}"
            + (f" · expires {body['expires_at']}" if body.get("expires_at") else ""))}]},
    ]
    if outcome:
        found.append({"type": "context", "elements": [{"type": "mrkdwn", "text": _escape(outcome)}]})
        return found
    buttons: List[Dict[str, Any]] = [
        {"type": "button", "action_id": ACTION_APPROVE, "style": "primary", "value": str(request["id"]),
         "text": {"type": "plain_text", "text": "Approve"}},
        {"type": "button", "action_id": ACTION_REJECT, "style": "danger", "value": str(request["id"]),
         "text": {"type": "plain_text", "text": "Reject"}},
    ]
    # Slack takes only an absolute address for a link button
    if body["link"].startswith("http"):
        buttons.append({"type": "button", "action_id": "mate_approval_open", "url": body["link"],
                        "text": {"type": "plain_text", "text": "Open in MATE"}})
    found.append({"type": "actions", "elements": buttons})
    return found


def integration_for(session: Any, workspace_id: Optional[int], agent_name: Optional[str]) -> Any:
    """The Slack integration that speaks for the workspace: the agent's, else the oldest
    active one of the workspace. None when it has none."""
    from .models import DEFAULT_WORKSPACE_ID, ChannelIntegration, Project
    query = session.query(ChannelIntegration).join(Project, Project.id == ChannelIntegration.project_id).filter(
        ChannelIntegration.platform == "slack", ChannelIntegration.is_active.is_(True),
        ChannelIntegration.bot_token.isnot(None),
        Project.workspace_id == (workspace_id or DEFAULT_WORKSPACE_ID))
    return (query.filter(ChannelIntegration.agent_name == agent_name).order_by(ChannelIntegration.id).first()
            or query.order_by(ChannelIntegration.id).first())


def post_request(request: Dict[str, Any], channel: str) -> Tuple[bool, str]:
    """Post the waiting request to the channel, with its buttons. Never raises."""
    from .database_client import get_database_client
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return False, "no database"
    try:
        integration = integration_for(session, request.get("workspace_id"), request.get("agent_name"))
        token = integration.bot_token if integration else None
    finally:
        session.close()
    if not token:
        return False, "the workspace has no active Slack integration with a bot token"
    body = approval_notify.payload(request)
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            response = client.post(f"{SLACK_API}/chat.postMessage", headers={"Authorization": f"Bearer {token}"},
                                   json={"channel": channel, "text": body["message"], "blocks": blocks(request)})
        answer = response.json()
    except Exception as e:
        return False, f"{type(e).__name__}"
    if not answer.get("ok"):
        # not_in_channel, channel_not_found, missing_scope, ...
        return False, f"Slack: {answer.get('error', 'refused')}"
    return True, "posted"


# --------------------------------------------------------------------------- #
# The click
# --------------------------------------------------------------------------- #

def decider(session: Any, email: str, workspace_id: int, request_id: Optional[int] = None,
            own_runs: Iterable[str] = ()) -> Optional[str]:
    """The MATE user with this email who may decide the request: an owner or admin of its
    workspace, a platform administrator for the default workspace, or a member whose
    agent role decides it (approval_service.decider_filters), for a run that is neither
    theirs nor one of own_runs, the clicker's Slack runs. None for anyone else, and when
    more than one MATE user has the email: whose click it is would be a guess."""
    from sqlalchemy import func, or_

    from .models import User
    email = (email or "").strip().lower()
    if not email:
        return None
    users = session.query(User).filter(or_(func.lower(User.email) == email,
                                           func.lower(User.user_id) == email)).limit(2).all()
    if len(users) != 1:
        return None
    return may_decide(session, users[0], workspace_id, request_id, own_runs)


def may_decide(session: Any, user: Any, workspace_id: int, request_id: Optional[int] = None,
               own_runs: Iterable[str] = ()) -> Optional[str]:
    """The user's id when they may decide the request (as decider), else None. A
    Telegram click names its MATE user by a linked account (telegram_approvals.py)."""
    from .models import DEFAULT_WORKSPACE_ID, ApprovalRequest
    from .workspaces import ROLE_ADMIN, ROLE_OWNER, member_role
    if workspace_id == DEFAULT_WORKSPACE_ID and "admin" in user.get_roles():
        return user.user_id
    if member_role(session, workspace_id, user.user_id) in (ROLE_OWNER, ROLE_ADMIN):
        return user.user_id
    if request_id is None:
        return None
    filters = approval_service.decider_filters(session, workspace_id, user.user_id, False, own_runs=own_runs)
    if filters and session.query(ApprovalRequest.id).filter(ApprovalRequest.id == request_id, *filters).first():
        return user.user_id
    return None


def slack_runs(team_id: Optional[str], slack_user: Optional[str], workspace_id: int) -> Set[str]:
    """The user ids a Slack user's runs have (server.slack_routes._slack_user_id)."""
    if not team_id or not slack_user:
        return set()
    return {f"slack_{team_id}_{slack_user}", f"slack_w{workspace_id}_{team_id}_{slack_user}"}


async def slack_email(bot_token: str, slack_user: str) -> Tuple[Optional[str], Optional[str]]:
    """(email, None) for a Slack user, or (None, why not)."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.get(f"{SLACK_API}/users.info", params={"user": slack_user},
                                        headers={"Authorization": f"Bearer {bot_token}"})
        answer = response.json()
    except Exception as e:
        return None, f"Slack didn't answer ({type(e).__name__})"
    if not answer.get("ok"):
        if answer.get("error") == "missing_scope":
            return None, "the MATE Slack app needs the users:read and users:read.email scopes"
        return None, f"Slack: {answer.get('error', 'refused')}"
    email = ((answer.get("user") or {}).get("profile") or {}).get("email")
    return (email, None) if email else (None, "Slack has no email for your account")


def _slack_hook(url: Optional[str]) -> bool:
    """Whether a response_url is Slack's own: it comes in the click's payload."""
    parsed = urlparse(url or "")
    return parsed.scheme == "https" and parsed.hostname == "hooks.slack.com"


async def _respond(response_url: Optional[str], body: Dict[str, Any]) -> None:
    if not _slack_hook(response_url):
        logger.warning("Slack approval: response_url isn't Slack's; not answered")
        return
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            await client.post(response_url, json=body)
    except Exception as e:
        logger.warning("Slack approval: answering the click failed: %s", type(e).__name__)


async def _tell(response_url: Optional[str], text: str) -> None:
    """A message only the clicker sees; the request's message stays as it was."""
    await _respond(response_url, {"response_type": "ephemeral", "replace_original": False, "text": text})


def _row(request_id: int) -> Optional[Dict[str, Any]]:
    from .models import ApprovalRequest
    session = approval_service._session()
    if session is None:
        return None
    try:
        row = session.get(ApprovalRequest, request_id)
        return approval_service.notice(row) if row else None
    finally:
        session.close()


def _outcome(row: Dict[str, Any], slack_user: Optional[str] = None) -> str:
    """What the message says once decided: who decided only as Slack's mention of the
    clicker who just did, never a MATE user id, which everyone in the channel would see."""
    status = row.get("status")
    if status in (approval_service.APPROVED, approval_service.REJECTED):
        if slack_user and row.get("decided_via") == "slack":
            return f"{status.title()} in Slack by <@{slack_user}>"
        return f"{status.title()} {'in Slack' if row.get('decided_via') == 'slack' else 'in MATE'}"
    return status.title() if status else "Decided"


async def decide(integration: Dict[str, Any], payload: Dict[str, Any]) -> None:
    """A click on Approve or Reject, from a request signed with the integration's secret.
    Never raises; the clicker is answered in Slack."""
    import asyncio

    from .database_client import get_database_client
    from .models import DEFAULT_WORKSPACE_ID
    from .workspaces import workspace_of_project
    action = (payload.get("actions") or [{}])[0]
    response_url = payload.get("response_url")
    slack_user = (payload.get("user") or {}).get("id")
    try:
        request_id = int(action.get("value"))
    except (TypeError, ValueError):
        return
    decision = DECISIONS.get(action.get("action_id"))

    def workspace_and_row() -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        db = get_database_client()
        session = db.get_session() if db else None
        if session is None:
            return None, None
        try:
            workspace_id = workspace_of_project(session, integration["project_id"])
        finally:
            session.close()
        return workspace_id, _row(request_id)

    workspace_id, row = await asyncio.to_thread(workspace_and_row)
    # Another workspace's request is none of this integration's, and isn't described.
    # A request with no workspace is a hardcoded agent's: the default workspace's (rows_of)
    if workspace_id is None or not row or (row.get("workspace_id") or DEFAULT_WORKSPACE_ID) != workspace_id:
        await _tell(response_url, "This request isn't one this Slack app can decide.")
        return
    if row["status"] != approval_service.PENDING:
        await _respond(response_url, {"replace_original": True, "text": _outcome(row),
                                      "blocks": blocks(row, _outcome(row))})
        return
    email, problem = await slack_email(integration["bot_token"], slack_user or "")
    if not email:
        await _tell(response_url, f"Nothing was decided: {problem}.")
        return

    def who() -> Optional[str]:
        db = get_database_client()
        session = db.get_session() if db else None
        if session is None:
            return None
        try:
            return decider(session, email, workspace_id, request_id,
                           own_runs=slack_runs(integration.get("team_id"), slack_user, workspace_id))
        finally:
            session.close()

    member = await asyncio.to_thread(who)
    if not member:
        await _tell(response_url, f"Nothing was decided: {email} isn't one MATE user who is an owner or "
                                  "admin of the workspace this request is in, nor holds the role that "
                                  "decides it (and a run's own user doesn't decide it).")
        return
    from .models import ApprovalRequest
    from .workspaces import rows_of
    status, outcome = await asyncio.to_thread(
        approval_service.claim_decision, request_id, decision=decision, decided_by=member, note=None,
        row_filters=rows_of(ApprovalRequest, workspace_id), via="slack",
        audit={"slack_user": slack_user, "slack_team": integration.get("team_id")})
    if status == 409:
        row = await asyncio.to_thread(_row, request_id) or row
        await _respond(response_url, {"replace_original": True, "text": _outcome(row),
                                      "blocks": blocks(row, _outcome(row))})
        return
    if status != 200:
        await _tell(response_url, f"Nothing was decided: {outcome}")
        return
    from . import approval_resume
    approval_resume.resume_in_background(outcome, confirmed=outcome["confirmed"])
    row = await asyncio.to_thread(_row, request_id) or row
    await _respond(response_url, {"replace_original": True, "text": _outcome(row, slack_user),
                                  "blocks": blocks(row, _outcome(row, slack_user))})


def default_channel() -> Optional[str]:
    """APPROVALS_NOTIFY_CHANNEL, for APPROVALS_NOTIFY_TYPE=slack without a webhook URL."""
    return (os.getenv("APPROVALS_NOTIFY_CHANNEL") or "").strip() or None

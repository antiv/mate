"""
Approve and Reject in Telegram (#587, 2.2), for a request that waits in the approvals
inbox, as slack_approvals.py does for Slack.

An agent's notify {"type": "telegram", "channel": "<chat id>"} (approval_config.py)
posts the request with the workspace's Telegram bot (the agent's integration, else the
workspace's oldest active one) and two inline buttons, whose callback data is
a:approve:<id> or a:reject:<id>.

A click reaches /integrations/telegram/<bot> (server/telegram_routes.py) with the
integration's secret token. decide() then:

- takes only a request of the integration's own MATE workspace;
- finds the clicker's MATE user by their Telegram account linked in that workspace
  (channel_links.py: a one-time code from the account menu, sent to a bot of the
  workspace as /link <code>); without one the clicker is told to link it, and nothing
  happens;
- lets them decide when slack_approvals.may_decide does (an owner or admin of the
  workspace, a platform administrator for the default workspace, or a member holding
  the request's approver_role), never for a run of their own;
- decides through approval_service.claim_decision with decided_via "telegram", resumes
  the run, and replaces the message's buttons with the outcome.
"""

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from . import approval_notify, approval_service

logger = logging.getLogger(__name__)

PREFIX = "a:"
DECISIONS = {"approve": "approve", "reject": "reject"}
NOT_LINKED = ("Link your Telegram account to this workspace first: in MATE, open your account menu, "
              "Linked chat accounts, and send me /link with the code.")


def is_approval(data: Optional[str]) -> bool:
    return str(data or "").startswith(PREFIX)


def text(request: Dict[str, Any], outcome: Optional[str] = None) -> str:
    body = approval_notify.payload(request)
    lines = [f"{body['agent']} is waiting for approval to run {body['tool']}",
             f"From {body['source']} · arguments: {body['arguments']}"
             + (f" · expires {body['expires_at']}" if body.get("expires_at") else "")]
    if outcome:
        lines.append(outcome)
    elif not body["link"].startswith("https://"):
        lines.append(f"Open: {body['link']}")
    return "\n".join(lines)


def keyboard(request: Dict[str, Any]) -> Dict[str, Any]:
    rows: List[List[Dict[str, str]]] = [[
        {"text": "Approve", "callback_data": f"{PREFIX}approve:{request['id']}"},
        {"text": "Reject", "callback_data": f"{PREFIX}reject:{request['id']}"}]]
    link = approval_notify.link(request["id"])
    # Telegram takes only a public address for a link button
    if link.startswith("https://"):
        rows.append([{"text": "Open in MATE", "url": link}])
    return {"inline_keyboard": rows}


def integration_for(session: Any, workspace_id: Optional[int], agent_name: Optional[str]) -> Any:
    """The Telegram integration that speaks for the workspace: the agent's, else the
    oldest active one of the workspace. None when it has none."""
    from .models import DEFAULT_WORKSPACE_ID, ChannelIntegration, Project
    query = session.query(ChannelIntegration).join(Project, Project.id == ChannelIntegration.project_id).filter(
        ChannelIntegration.platform == "telegram", ChannelIntegration.is_active.is_(True),
        ChannelIntegration.bot_token.isnot(None),
        Project.workspace_id == (workspace_id or DEFAULT_WORKSPACE_ID))
    return (query.filter(ChannelIntegration.agent_name == agent_name).order_by(ChannelIntegration.id).first()
            or query.order_by(ChannelIntegration.id).first())


def post_request(request: Dict[str, Any], chat: str) -> Tuple[bool, str]:
    """Post the waiting request to the chat, with its buttons. Never raises. Blocking."""
    from .channels import telegram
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
        return False, "the workspace has no active Telegram integration"
    answer = telegram.call_blocking(token, "sendMessage", {"chat_id": chat, "text": text(request),
                                                          "reply_markup": keyboard(request)})
    if not answer.get("ok"):
        return False, f"Telegram: {answer.get('description', 'refused')}"
    return True, "posted"


def telegram_runs(bot_id: Optional[str], telegram_user: Optional[str], workspace_id: int) -> Set[str]:
    """The user ids a Telegram user's runs have (channels/telegram.py, user_id)."""
    if not bot_id or not telegram_user:
        return set()
    return {f"telegram_{bot_id}_{telegram_user}", f"telegram_w{workspace_id}_{bot_id}_{telegram_user}"}


def _outcome(row: Dict[str, Any]) -> str:
    status = row.get("status")
    if status in (approval_service.APPROVED, approval_service.REJECTED):
        return f"{status.title()} {'in Telegram' if row.get('decided_via') == 'telegram' else 'in MATE'}"
    return status.title() if status else "Decided"


def _row(request_id: int) -> Optional[Dict[str, Any]]:
    from .slack_approvals import _row as row_of
    return row_of(request_id)


async def decide(integration: Dict[str, Any], query: Dict[str, Any]) -> None:
    """A click on Approve or Reject, from an update with the integration's secret token.
    Never raises; the clicker is answered in Telegram."""
    import asyncio

    from . import channel_links
    from .channels import telegram
    from .database_client import get_database_client
    from .models import DEFAULT_WORKSPACE_ID, ApprovalRequest, User
    from .workspaces import rows_of, workspace_of_project

    token = integration["bot_token"]
    clicker = str((query.get("from") or {}).get("id") or "")
    message = query.get("message") or {}

    async def answer(note: Optional[str] = None) -> None:
        body: Dict[str, Any] = {"callback_query_id": query.get("id")}
        if note:
            body.update(text=note[:200], show_alert=True)
        await telegram.call(token, "answerCallbackQuery", body)

    async def show(row: Dict[str, Any]) -> None:
        chat = (message.get("chat") or {}).get("id")
        if chat is not None and message.get("message_id"):
            await telegram.call(token, "editMessageText", {
                "chat_id": chat, "message_id": message["message_id"], "text": text(row, _outcome(row))})

    try:
        _, kind, raw_id = str(query.get("data") or "").split(":", 2)
        request_id, decision = int(raw_id), DECISIONS[kind]
    except (ValueError, KeyError):
        await answer()
        return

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
    if workspace_id is None or not row or (row.get("workspace_id") or DEFAULT_WORKSPACE_ID) != workspace_id:
        await answer("This request isn't one this bot can decide.")
        return
    if row["status"] != approval_service.PENDING:
        await answer()
        await show(row)
        return
    member_id = await asyncio.to_thread(channel_links.user_of, "telegram", clicker, workspace_id)
    if not member_id:
        await answer(NOT_LINKED)
        return

    def who() -> Optional[str]:
        from .slack_approvals import may_decide
        db = get_database_client()
        session = db.get_session() if db else None
        if session is None:
            return None
        try:
            user = session.query(User).filter(User.user_id == member_id).first()
            return user and may_decide(session, user, workspace_id, request_id,
                                       own_runs=telegram_runs(integration.get("team_id"), clicker, workspace_id))
        finally:
            session.close()

    member = await asyncio.to_thread(who)
    if not member:
        await answer("Nothing was decided: your MATE user isn't an owner or admin of this request's "
                     "workspace, nor holds the role that decides it (and a run's own user doesn't decide it).")
        return
    status, outcome = await asyncio.to_thread(
        approval_service.claim_decision, request_id, decision=decision, decided_by=member, note=None,
        row_filters=rows_of(ApprovalRequest, workspace_id), via="telegram",
        audit={"telegram_user": clicker, "telegram_bot": integration.get("team_id")})
    if status == 409:
        await answer()
        await show(await asyncio.to_thread(_row, request_id) or row)
        return
    if status != 200:
        await answer(f"Nothing was decided: {outcome}")
        return
    from . import approval_resume
    approval_resume.resume_in_background(outcome, confirmed=outcome["confirmed"])
    await answer()
    await show(await asyncio.to_thread(_row, request_id) or row)

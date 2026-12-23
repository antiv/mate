"""
Telegram's webhook (#587, 2.2): a bot's updates reach the integration's agent through
the channel adapter (shared/utils/channels/telegram.py).

Every update must carry the integration's secret token in
X-Telegram-Bot-Api-Secret-Token (setWebhook gave it to Telegram), else it is refused
with 401. An update id is handled once. A private chat's messages all reach the agent;
in a group, those that name the bot (@its username) or reply to it. A click on a
card's button is sent to the agent as the person's message; a click on Approve or
Reject goes to telegram_approvals.decide. /link <code> and /unlink, in a private chat,
link the Telegram account to a MATE user in the bot's workspace
(shared/utils/channel_links.py); wrong codes are limited per Telegram user.
"""

import json
import logging
import re
import time
from collections import OrderedDict
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response

from shared.utils import channels
from shared.utils.channels import telegram
from server.request_body import raw_body

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/telegram", tags=["Telegram Integration"])

_seen: "OrderedDict[str, float]" = OrderedDict()
_SEEN_MAX = 2000

EXPIRED = "This button has expired. Type your answer instead."
LINK_IN_PRIVATE = "Send /link with your code to me in a private chat."
LINKED = "Your Telegram account is linked to MATE as {user}. Its Approve and Reject buttons are now yours."
NOT_A_CODE = "That code isn't one I know, or it has expired. Get a new one in MATE's account menu."
TOO_MANY = "Too many wrong codes. Try again in a few minutes."
UNLINKED = "Your Telegram account is no longer linked to MATE."
NOTHING_LINKED = "Your Telegram account isn't linked to MATE."
_LINK = re.compile(r"^/(link|unlink)(?:\s+(\S+))?\s*$", re.IGNORECASE)
# Wrong /link codes per Telegram user: at most _MAX_TRIES in _TRY_WINDOW seconds
_tries: Dict[str, list] = {}
_MAX_TRIES = 5
_TRY_WINDOW = 600


def _already_handled(key: str) -> bool:
    if key in _seen:
        return True
    _seen[key] = time.time()
    while len(_seen) > _SEEN_MAX:
        _seen.popitem(last=False)
    return False


def _snapshot(integration: Any) -> Dict[str, Any]:
    return {"id": integration.id, "agent_name": integration.agent_name, "bot_token": integration.bot_token,
            "team_id": integration.team_id, "team_name": integration.team_name,
            "project_id": integration.project_id}


def _too_many(telegram_user: str) -> bool:
    now = time.time()
    recent = [t for t in _tries.pop(telegram_user, []) if now - t < _TRY_WINDOW]
    if recent:
        _tries[telegram_user] = recent
    return len(recent) >= _MAX_TRIES


def _workspace_of(integration: Dict[str, Any]) -> Optional[int]:
    """The MATE workspace of the integration's project. Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.workspaces import workspace_of_project
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return None
    try:
        return workspace_of_project(session, integration.get("project_id"))
    finally:
        session.close()


def _link(text: str, telegram_user: str, workspace_id: Optional[int]) -> str:
    """The answer to /link <code> or /unlink (shared/utils/channel_links.py), for the
    workspace of the bot it was sent to. Blocking."""
    from shared.utils import channel_links
    match = _LINK.match(text)
    if match.group(1).lower() == "unlink":
        user_id = channel_links.user_of("telegram", telegram_user, workspace_id)
        if not user_id:
            return NOTHING_LINKED
        channel_links.unlink(user_id, platform="telegram", external_id=telegram_user, workspace_id=workspace_id)
        return UNLINKED
    if _too_many(telegram_user):
        return TOO_MANY
    user_id = channel_links.redeem("telegram", telegram_user, match.group(2) or "", workspace_id)
    if not user_id:
        _tries.setdefault(telegram_user, []).append(time.time())
        return NOT_A_CODE
    _tries.pop(telegram_user, None)
    return LINKED.format(user=user_id)


async def _answer_link(adapter: Any, integration: Dict[str, Any], place: channels.Place,
                       text: str, telegram_user: str) -> None:
    import asyncio
    if place.private:
        workspace_id = await asyncio.to_thread(_workspace_of, integration)
        reply = await asyncio.to_thread(_link, text, telegram_user, workspace_id)
    else:
        reply = LINK_IN_PRIVATE
    await adapter.send(integration, place, reply, cards=False)


def _addressed(message: Dict[str, Any], bot_id: str, username: str) -> Optional[str]:
    """The text of a message meant for the bot, without its @username; None for one that
    isn't. In a private chat every message is."""
    text = (message.get("text") or "").strip()
    if not text:
        return None
    named = re.compile(rf"@{re.escape(username)}\b", re.IGNORECASE) if username else None
    if (message.get("chat") or {}).get("type") != "private":
        replied = ((message.get("reply_to_message") or {}).get("from") or {}).get("id")
        if not ((named and named.search(text)) or str(replied) == bot_id):
            return None
    return (named.sub("", text) if named else text).strip() or None


def _place(bot_id: str, message: Dict[str, Any]) -> channels.Place:
    chat = message.get("chat") or {}
    topic = message.get("message_thread_id") if message.get("is_topic_message") else None
    return channels.Place(chat=str(chat.get("id") or ""),
                          session_id=telegram.session_of(bot_id, chat.get("id"), topic),
                          thread=str(topic) if topic else None,
                          private=chat.get("type") == "private")


async def _answer_click(token: str, query_id: str, text: Optional[str] = None) -> None:
    body: Dict[str, Any] = {"callback_query_id": query_id}
    if text:
        body["text"] = text
    await telegram.call(token, "answerCallbackQuery", body)


@router.post("/{bot_id}")
def telegram_update(bot_id: str, request: Request, background_tasks: BackgroundTasks,
                    request_raw: bytes = Depends(raw_body)) -> Response:
    adapter = channels.adapter_for("telegram")
    integration = channels.active_integration("telegram", bot_id) if bot_id.isdigit() else None
    if not integration:
        return Response(status_code=404)
    if not adapter.verify(integration, request.headers, request_raw):
        logger.warning("Telegram update without the secret token, bot %s", bot_id)
        return Response(status_code=401)
    try:
        update = json.loads(request_raw)
    except Exception:
        return Response(status_code=400)
    if not isinstance(update, dict) or _already_handled(f"{bot_id}:{update.get('update_id')}"):
        return Response(status_code=200)
    snapshot = _snapshot(integration)

    message = update.get("message")
    if isinstance(message, dict):
        sender = message.get("from") or {}
        text = _addressed(message, bot_id, integration.team_name or "")
        if text and sender.get("id") and not sender.get("is_bot") and _LINK.match(text):
            background_tasks.add_task(_answer_link, adapter, snapshot, _place(bot_id, message), text,
                                      str(sender["id"]))
        elif text and sender.get("id") and not sender.get("is_bot"):
            background_tasks.add_task(channels.dispatch, adapter, snapshot, _place(bot_id, message),
                                      str(sender["id"]), text)
        return Response(status_code=200)

    query = update.get("callback_query")
    if isinstance(query, dict) and query.get("id"):
        sender = query.get("from") or {}
        # Approve or Reject on a request waiting in the approvals inbox
        from shared.utils.telegram_approvals import is_approval
        if is_approval(query.get("data")):
            background_tasks.add_task(adapter.decide, snapshot, query)
            return Response(status_code=200)
        value = telegram.value_of(query.get("data"))
        message = query.get("message") or {}
        background_tasks.add_task(_answer_click, integration.bot_token, query["id"],
                                  None if value else EXPIRED)
        if value and sender.get("id") and not sender.get("is_bot") and message.get("chat"):
            background_tasks.add_task(channels.dispatch, adapter, snapshot, _place(bot_id, message),
                                      str(sender["id"]), value)
    return Response(status_code=200)

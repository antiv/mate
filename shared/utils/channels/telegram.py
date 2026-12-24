"""
Telegram as a channel adapter (#587, 2.2).

An integration's `bot_token` is the bot's token from BotFather, `team_id` the bot's id
(the part of the token before the colon, as getMe answers it) and `team_name` its
username. `signing_secret` is the secret token MATE gives Telegram with setWebhook:
Telegram sends it back in X-Telegram-Bot-Api-Secret-Token on every update, and a request
without it is refused (server/telegram_routes.py).

A Telegram user is a MATE user of their own per bot: telegram_<bot>_<user>, or
telegram_w<workspace>_<bot>_<user> outside the default workspace, for the reason Slack's
are per MATE workspace (server/slack_routes._slack_user_id). A private chat is one
session, telegram_<bot>_<chat>; a group is one too, and a forum topic of a group its
own, telegram_<bot>_<chat>_<topic>.

The bot's token is part of every Bot API address. httpx logs the address of each
request, so this module puts a filter on httpx's logger that hides the token.
"""

import hmac
import logging
import re
import secrets
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Tuple

from . import ChannelAdapter, Place, workspace_of_agent

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
TIMEOUT = 10.0
MAX_TEXT = 4096
MAX_CALLBACK = 64
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
SESSION = re.compile(r"^telegram_(\d+)_(-?\d+)(?:_(\d+))?$")
_TOKEN_IN_URL = re.compile(r"/bot\d+:[A-Za-z0-9_-]+")

# A card button's text that doesn't fit in Telegram's 64 bytes of callback data waits
# here, under a short key, until the button is clicked. Lost on a restart: the click
# is then answered that the button expired.
_values: "OrderedDict[str, str]" = OrderedDict()
_VALUES_MAX = 2000


class _HideToken(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            record.args = tuple(_TOKEN_IN_URL.sub("/bot<token>", str(a)) if "/bot" in str(a) else a
                                for a in record.args)
        if isinstance(record.msg, str) and "/bot" in record.msg:
            record.msg = _TOKEN_IN_URL.sub("/bot<token>", record.msg)
        return True


logging.getLogger("httpx").addFilter(_HideToken())


def bot_id_of(token: Optional[str]) -> Optional[str]:
    """The bot's id, the digits before the token's colon, else None."""
    head = (token or "").split(":", 1)[0]
    return head if head.isdigit() and ":" in (token or "") else None


def new_secret() -> str:
    """A secret token for setWebhook: Telegram takes 1-256 of A-Z, a-z, 0-9, _ and -."""
    return secrets.token_urlsafe(32)


async def call(token: str, method: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A Bot API call. {"ok": False, "description": why} when it fails; never raises."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(f"{API}/bot{token}/{method}", json=body)
        return response.json()
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


def call_blocking(token: str, method: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """As call, for code off the event loop."""
    import httpx
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            return client.post(f"{API}/bot{token}/{method}", json=body).json()
    except Exception as e:
        return {"ok": False, "description": type(e).__name__}


def session_of(bot_id: str, chat_id: Any, topic: Optional[Any] = None) -> str:
    return f"telegram_{bot_id}_{chat_id}" + (f"_{topic}" if topic else "")


def target_of(found: Dict[str, Any]) -> Optional[Tuple[str, str, Optional[str]]]:
    """(bot, chat, topic or None) of a Telegram conversation, else None."""
    if not str(found.get("user_id") or "").startswith("telegram_"):
        return None
    match = SESSION.match(str(found.get("session_id") or ""))
    return (match.group(1), match.group(2), match.group(3)) if match else None


# --------------------------------------------------------------------------- #
# Cards: the text of each card under the answer, and its buttons as an inline keyboard
# --------------------------------------------------------------------------- #

def callback_data(value: str) -> str:
    """What a card's message button carries back: the text itself when it fits, else a
    key to it."""
    data = f"m:{value}"
    if len(data.encode("utf-8")) <= MAX_CALLBACK:
        return data
    key = secrets.token_urlsafe(12)
    _values[key] = value
    while len(_values) > _VALUES_MAX:
        _values.popitem(last=False)
    return f"k:{key}"


def value_of(data: Optional[str]) -> Optional[str]:
    """The text a clicked button carries, None when it has expired or is no card's."""
    data = data or ""
    if data.startswith("m:"):
        return data[2:]
    if data.startswith("k:"):
        return _values.get(data[2:])
    return None


def _plain(s: Any) -> str:
    return str(s or "").replace("**", "")


def _card_text(card: Dict[str, Any]) -> str:
    lines: List[str] = []
    for key in ("badge", "title", "subtitle"):
        if card.get(key):
            lines.append(_plain(card[key]))
    lines += [_plain(line) for line in card.get("lines", [])]
    if card.get("location"):
        lines.append(f"📍 {_plain(card['location'])}")
    image = card.get("image")
    if isinstance(image, str) and image.startswith("http"):
        lines.append(image)
    return "\n".join(lines)


def _buttons(card: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    rows = []
    for act in card.get("actions", []):
        label = str(act.get("label") or "Select")[:64]
        if act.get("kind") == "link" and str(act.get("value") or "").startswith(("http://", "https://")):
            rows.append([{"text": label, "url": str(act["value"])}])
        elif act.get("kind") == "message":
            rows.append([{"text": label, "callback_data": callback_data(str(act.get("value") or label)[:2000])}])
        # ics and other kinds have no Telegram button
    return rows


def build_reply(text: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """(text, reply_markup or None) for an agent's answer with [[CARD]] markers."""
    from server.slack_routes import _extract_cards
    cleaned, cards = _extract_cards(text)
    if not cards:
        return text, None
    parts = [cleaned] if cleaned else []
    rows: List[List[Dict[str, str]]] = []
    for card in cards:
        card_text = _card_text(card)
        if card_text:
            parts.append(card_text)
        rows += _buttons(card)
    markup = {"inline_keyboard": rows[:100]} if rows else None
    return "\n\n".join(parts) or "(interactive message)", markup


def chunks(text: str) -> List[str]:
    """The text in pieces Telegram takes, split at a line where one is near."""
    out = []
    while len(text) > MAX_TEXT:
        cut = text.rfind("\n", 0, MAX_TEXT)
        cut = cut if cut > MAX_TEXT // 2 else MAX_TEXT
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return out + [text]


# --------------------------------------------------------------------------- #
# The adapter
# --------------------------------------------------------------------------- #

class TelegramAdapter(ChannelAdapter):
    platform = "telegram"
    user_prefix = "telegram_"
    in_a_group = ("I don't list what I keep about you in a group. Send /memories to me "
                  "in a private chat.")

    def verify(self, integration: Any, headers: Mapping[str, str], raw_body: bytes) -> bool:
        secret = getattr(integration, "signing_secret", None) or ""
        sent = headers.get(SECRET_HEADER) or ""
        return bool(secret and sent) and hmac.compare_digest(secret.encode(), sent.encode())

    def user_id(self, integration: Dict[str, Any], platform_user: str) -> str:
        bot = integration.get("team_id") or "b"
        workspace_id = workspace_of_agent(integration["agent_name"])
        from shared.utils.models import DEFAULT_WORKSPACE_ID
        if workspace_id in (None, DEFAULT_WORKSPACE_ID):
            return f"telegram_{bot}_{platform_user}"
        return f"telegram_w{workspace_id}_{bot}_{platform_user}"

    async def send(self, integration: Dict[str, Any], place: Place, text: str,
                   cards: bool = True) -> Optional[str]:
        markup = None
        if cards:
            text, markup = build_reply(text)
        pieces = chunks(text)
        for i, piece in enumerate(pieces):
            body: Dict[str, Any] = {"chat_id": place.chat, "text": piece}
            if place.thread:
                body["message_thread_id"] = int(place.thread)
            if markup and i == len(pieces) - 1:
                body["reply_markup"] = markup
            answer = await call(integration["bot_token"], "sendMessage", body)
            if not answer.get("ok"):
                logger.error("Telegram sendMessage failed: %s", answer.get("description"))
                return f"Telegram: {answer.get('description', 'refused')}"
        return None

    def place_of(self, found: Dict[str, Any]) -> Optional[Tuple[Optional[str], Place]]:
        target = target_of(found)
        if target is None:
            return None
        bot, chat, topic = target
        return bot, Place(chat=chat, session_id=found["session_id"], thread=topic)

    async def decide(self, integration: Dict[str, Any], payload: Dict[str, Any]) -> None:
        """payload is the click's callback_query (telegram_approvals.decide)."""
        from shared.utils import telegram_approvals
        await telegram_approvals.decide(integration, payload)

    def post_event(self, found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        target = target_of(found)
        text = text_of(event)
        if target is None or text is None:
            return False, None
        bot, chat, topic = target
        token = _token_for(found.get("workspace_id"), bot)
        if not token:
            return False, "the workspace has no active Telegram integration for that bot"
        body: Dict[str, Any] = {"chat_id": chat, "text": text}
        if topic:
            body["message_thread_id"] = int(topic)
        answer = call_blocking(token, "sendMessage", body)
        if not answer.get("ok"):
            return False, f"Telegram: {answer.get('description', 'refused')}"
        return True, "posted"


def text_of(event: Dict[str, Any]) -> Optional[str]:
    """What Telegram shows of an operator's answer or a notice, else None."""
    from shared.utils import handoff
    from shared.utils.handoff_slack import PERSON
    text = " ".join(p.get("text", "") for p in ((event.get("content") or {}).get("parts") or [])
                    if p.get("text")).strip()
    if not text:
        return None
    if event.get("author") == handoff.OPERATOR_AUTHOR:
        label = (event.get("customMetadata") or {}).get(handoff.OPERATOR_MARKER) or "Team"
        return f"{label} ({PERSON}): {text}"
    if (event.get("customMetadata") or {}).get(handoff.MARKER) in (handoff.KIND_BACK, handoff.KIND_EXPIRED):
        return text
    return None


def _token_for(workspace_id: Optional[int], bot_id: str) -> Optional[str]:
    """The token of the workspace's active integration of that bot, else None. Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import DEFAULT_WORKSPACE_ID, ChannelIntegration, Project
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return None
    try:
        row = session.query(ChannelIntegration).join(Project, Project.id == ChannelIntegration.project_id).filter(
            ChannelIntegration.platform == "telegram", ChannelIntegration.is_active.is_(True),
            ChannelIntegration.team_id == bot_id,
            Project.workspace_id == (workspace_id or DEFAULT_WORKSPACE_ID)).first()
        return row.bot_token if row else None
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Connecting a bot (the dashboard's integration routes)
# --------------------------------------------------------------------------- #

async def identify(token: Optional[str]) -> Tuple[str, str]:
    """(bot id, username) of a bot token, as getMe answers. ValueError with why not."""
    if not bot_id_of(token):
        raise ValueError("A Telegram bot token looks like 123456:ABC..., as BotFather gives it")
    answer = await call(token or "", "getMe", {})
    me = answer.get("result")
    if not answer.get("ok") or not isinstance(me, dict) or not me.get("id"):
        raise ValueError(f"Telegram didn't accept the bot token ({answer.get('description', 'refused')})")
    return str(me["id"]), me.get("username") or str(me["id"])


def webhook_url(bot_id: str) -> Optional[str]:
    """Where Telegram sends the bot's updates, under MATE_PUBLIC_URL; None without it."""
    import os
    base = (os.getenv("MATE_PUBLIC_URL") or "").strip().rstrip("/")
    return f"{base}/integrations/telegram/{bot_id}" if base.startswith("https://") else None


async def connect(token: str, bot_id: str, secret: str) -> str:
    """Point the bot's webhook at MATE with the secret token. What happened, in words."""
    url = webhook_url(bot_id)
    if not url:
        return "not set: MATE_PUBLIC_URL must be MATE's https address"
    answer = await call(token, "setWebhook", {"url": url, "secret_token": secret,
                                               "allowed_updates": ["message", "callback_query"]})
    return "set" if answer.get("ok") else f"not set: {answer.get('description', 'refused')}"


async def disconnect(token: str) -> None:
    await call(token, "deleteWebhook", {})

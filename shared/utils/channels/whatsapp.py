"""
WhatsApp (Cloud API) as a channel adapter (#587, 2.3).

The Meta Business registration and the app are the customer's (docs/user/whatsapp.md).
An integration's `bot_token` is their access token (a system user's), `signing_secret`
the Meta app's secret, `team_id` the business phone number's id and `team_name` its
verified name and number, as the Graph API answers for that id. `config.verify_token`,
which MATE makes, answers Meta's subscription handshake.

Meta posts every update of the app to one address, /integrations/whatsapp, signed with
the app secret (X-Hub-Signature-256: sha256 HMAC of the raw body). Each change names its
phone number id; the integration of that id must verify the signature, else the change
is skipped (server/whatsapp_routes.py).

A WhatsApp user is a MATE user of their own per business number: whatsapp_<number id>_<wa
id>, or whatsapp_w<workspace>_<number id>_<wa id> outside the default workspace. Each
person's chat is one session, whatsapp_<number id>_<wa id>.

Meta lets a business answer only within 24 hours of the person's last message (the
customer service window); after that only an approved template goes through. An answer
Meta refuses for it is reported as OUTSIDE_WINDOW: an operator's late answer is then
shown to the operator as not delivered (handoff_routes).
"""

import hashlib
import hmac
import logging
import re
import secrets
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Tuple

from . import ChannelAdapter, Place, handoff_ref, workspace_of_agent

logger = logging.getLogger(__name__)

GRAPH = "https://graph.facebook.com/v26.0"
TIMEOUT = 10.0
MAX_TEXT = 4096
MAX_BODY = 1024
MAX_BUTTONS = 3
MAX_ROWS = 10
MAX_ID = 256
SIGNATURE_HEADER = "X-Hub-Signature-256"
SESSION = re.compile(r"^whatsapp_(\d+)_(\d+)$")
# Meta's error for a message outside the customer service window
WINDOW_ERROR = 131047
OUTSIDE_WINDOW = ("outside WhatsApp's 24-hour window: the person last wrote more than a day ago, "
                  "and WhatsApp lets only a template through until they write again")

# A button's text that doesn't fit in its 256-character id waits here (lost on a restart)
_values: "OrderedDict[str, str]" = OrderedDict()
_VALUES_MAX = 2000


def new_verify_token() -> str:
    return secrets.token_urlsafe(24)


def signature_ok(secret: Optional[str], raw_body: bytes, header: Optional[str]) -> bool:
    """Whether X-Hub-Signature-256 is the sha256 HMAC of the raw body with the app secret."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):].strip().lower())


def _error_of(answer: Dict[str, Any]) -> Optional[str]:
    """None for a sent message, else why not."""
    error = answer.get("error")
    if not error and answer.get("messages"):
        return None
    if isinstance(error, dict) and error.get("code") == WINDOW_ERROR:
        return OUTSIDE_WINDOW
    if isinstance(error, dict):
        return f"WhatsApp: {error.get('message') or error.get('code') or 'refused'}"
    return f"WhatsApp: {answer.get('description') or 'refused'}"


def why_failed(status: Dict[str, Any]) -> str:
    """Why a message whose status is failed didn't reach the person."""
    error = (status.get("errors") or [None])[0]
    return _error_of({"error": error if isinstance(error, dict) else {}}) or "WhatsApp: refused"


async def call(token: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A Graph API call: POST with a body, else GET. Never raises."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            headers = {"Authorization": f"Bearer {token}"}
            response = (await client.post(f"{GRAPH}/{path}", json=body, headers=headers) if body is not None
                        else await client.get(f"{GRAPH}/{path}", headers=headers))
        return response.json()
    except Exception as e:
        return {"error": {"message": type(e).__name__}}


def call_blocking(token: str, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
    import httpx
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            return client.post(f"{GRAPH}/{path}", json=body,
                               headers={"Authorization": f"Bearer {token}"}).json()
    except Exception as e:
        return {"error": {"message": type(e).__name__}}


def session_of(number_id: str, wa_id: str) -> str:
    return f"whatsapp_{number_id}_{wa_id}"


def target_of(found: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """(number id, wa id) of a WhatsApp conversation, else None."""
    if not str(found.get("user_id") or "").startswith("whatsapp_"):
        return None
    match = SESSION.match(str(found.get("session_id") or ""))
    return (match.group(1), match.group(2)) if match else None


# --------------------------------------------------------------------------- #
# Cards: a card's message buttons as reply buttons (up to 3) or a list (up to 10)
# --------------------------------------------------------------------------- #

def button_id(value: str) -> str:
    data = f"m:{value}"
    if len(data) <= MAX_ID:
        return data
    key = secrets.token_urlsafe(12)
    _values[key] = value
    while len(_values) > _VALUES_MAX:
        _values.popitem(last=False)
    return f"k:{key}"


def value_of(data: Optional[str]) -> Optional[str]:
    data = data or ""
    if data.startswith("m:"):
        return data[2:]
    if data.startswith("k:"):
        return _values.get(data[2:])
    return None


def _plain(s: Any) -> str:
    return str(s or "").replace("**", "*")


def _card_text(card: Dict[str, Any]) -> str:
    lines: List[str] = []
    if card.get("badge"):
        lines.append(_plain(card["badge"]))
    if card.get("title"):
        lines.append(f"*{_plain(card['title'])}*")
    if card.get("subtitle"):
        lines.append(f"_{_plain(card['subtitle'])}_")
    lines += [_plain(line) for line in card.get("lines", [])]
    if card.get("location"):
        lines.append(f"📍 {_plain(card['location'])}")
    image = card.get("image")
    if isinstance(image, str) and image.startswith("http"):
        lines.append(image)
    for act in card.get("actions", []):
        if act.get("kind") == "link" and str(act.get("value") or "").startswith(("http://", "https://")):
            lines.append(f"{_plain(act.get('label') or 'Link')}: {act['value']}")
    return "\n".join(lines)


def _unique(titles: List[str], size: int) -> List[str]:
    """Titles cut to size and made unique, as WhatsApp asks of a message's buttons."""
    out: List[str] = []
    for title in titles:
        title = (title or "Select")[:size]
        n = 2
        base = title
        while title in out:
            suffix = f" {n}"
            title = base[:size - len(suffix)] + suffix
            n += 1
        out.append(title)
    return out


def card_message(card: Dict[str, Any]) -> Dict[str, Any]:
    """The message body (type and its object) for one card."""
    text = _card_text(card) or "Choose one"
    actions = [a for a in card.get("actions", []) if a.get("kind") == "message"][:MAX_ROWS]
    if not actions:
        return {"type": "text", "text": {"body": text[:MAX_TEXT]}}
    labels = [str(a.get("label") or "Select") for a in actions]
    ids = [button_id(str(a.get("value") or a.get("label") or "Select")[:2000]) for a in actions]
    if len(actions) <= MAX_BUTTONS:
        titles = _unique(labels, 20)
        return {"type": "interactive", "interactive": {
            "type": "button", "body": {"text": text[:MAX_BODY]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": i, "title": t}}
                                   for i, t in zip(ids, titles)]}}}
    titles = _unique(labels, 24)
    return {"type": "interactive", "interactive": {
        "type": "list", "body": {"text": text[:MAX_BODY]},
        "action": {"button": "Choose", "sections": [{"rows": [{"id": i, "title": t}
                                                               for i, t in zip(ids, titles)]}]}}}


def build_messages(text: str) -> List[Dict[str, Any]]:
    """The messages for an agent's answer: its text, then each card."""
    from server.slack_routes import _extract_cards
    cleaned, cards = _extract_cards(text)
    out = [{"type": "text", "text": {"body": piece}} for piece in chunks(cleaned if cards else text) if piece]
    return out + [card_message(card) for card in cards]


def chunks(text: str) -> List[str]:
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

class WhatsAppAdapter(ChannelAdapter):
    platform = "whatsapp"
    user_prefix = "whatsapp_"

    def verify(self, integration: Any, headers: Mapping[str, str], raw_body: bytes) -> bool:
        return signature_ok(getattr(integration, "signing_secret", None), raw_body,
                            headers.get(SIGNATURE_HEADER))

    def user_id(self, integration: Dict[str, Any], platform_user: str) -> str:
        from shared.utils.models import DEFAULT_WORKSPACE_ID
        number = integration.get("team_id") or "n"
        workspace_id = workspace_of_agent(integration["agent_name"])
        if workspace_id in (None, DEFAULT_WORKSPACE_ID):
            return f"whatsapp_{number}_{platform_user}"
        return f"whatsapp_w{workspace_id}_{number}_{platform_user}"

    async def send(self, integration: Dict[str, Any], place: Place, text: str,
                   cards: bool = True) -> Optional[str]:
        messages = build_messages(text) if cards else [
            {"type": "text", "text": {"body": piece}} for piece in chunks(text)]
        for message in messages:
            body = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": place.chat, **message}
            if place.ref:
                # Comes back in the message's status (whatsapp_routes._not_delivered)
                body["biz_opaque_callback_data"] = place.ref
            why = _error_of(await call(integration["bot_token"], f"{integration['team_id']}/messages", body))
            if why:
                logger.error("WhatsApp message to a person not sent: %s", why)
                return why
        return None

    def place_of(self, found: Dict[str, Any]) -> Optional[Tuple[Optional[str], Place]]:
        target = target_of(found)
        if target is None:
            return None
        number, wa_id = target
        return number, Place(chat=wa_id, session_id=found["session_id"], private=True)

    def post_event(self, found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        from .telegram import text_of
        target = target_of(found)
        text = text_of(event)
        if target is None or text is None:
            return False, None
        number, wa_id = target
        token = _token_for(found.get("workspace_id"), number)
        if not token:
            return False, "the workspace has no active WhatsApp integration for that number"
        why = _error_of(call_blocking(token, f"{number}/messages", {
            "messaging_product": "whatsapp", "recipient_type": "individual", "to": wa_id,
            "type": "text", "text": {"body": text[:MAX_TEXT]},
            "biz_opaque_callback_data": handoff_ref(found["id"], event["id"])}))
        return (True, "posted") if why is None else (False, why)


def _token_for(workspace_id: Optional[int], number_id: str) -> Optional[str]:
    """The token of the workspace's active integration of that number. Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import DEFAULT_WORKSPACE_ID, ChannelIntegration, Project
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return None
    try:
        row = session.query(ChannelIntegration).join(Project, Project.id == ChannelIntegration.project_id).filter(
            ChannelIntegration.platform == "whatsapp", ChannelIntegration.is_active.is_(True),
            ChannelIntegration.team_id == number_id,
            Project.workspace_id == (workspace_id or DEFAULT_WORKSPACE_ID)).first()
        return row.bot_token if row else None
    finally:
        session.close()


# --------------------------------------------------------------------------- #
# Connecting a number (the dashboard's integration routes)
# --------------------------------------------------------------------------- #

async def identify(token: Optional[str], number_id: Optional[str]) -> Tuple[str, str]:
    """(number id, "verified name · number") as the Graph API answers for the id with
    the token. ValueError with why not."""
    number_id = str(number_id or "").strip()
    if not number_id.isdigit():
        raise ValueError("Enter the phone number ID from WhatsApp → API Setup in your Meta app")
    if not token:
        raise ValueError("Enter the access token")
    answer = await call(token, f"{number_id}?fields=display_phone_number,verified_name")
    if answer.get("error") or str(answer.get("id") or "") != number_id:
        error = answer.get("error") or {}
        raise ValueError(f"WhatsApp didn't accept the token for that number "
                         f"({error.get('message') or 'refused'})")
    name = " · ".join(str(v) for v in (answer.get("verified_name"), answer.get("display_phone_number")) if v)
    return number_id, name or number_id


def webhook_url() -> Optional[str]:
    """The callback URL for the Meta app, under MATE_PUBLIC_URL; None without it."""
    import os
    base = (os.getenv("MATE_PUBLIC_URL") or "").strip().rstrip("/")
    return f"{base}/integrations/whatsapp" if base.startswith("https://") else None

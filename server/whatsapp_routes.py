"""
WhatsApp's webhook (#587, 2.3): the updates of a customer's Meta app reach the agent of
the integration of each business number, through the channel adapter
(shared/utils/channels/whatsapp.py).

GET /integrations/whatsapp is Meta's subscription handshake: hub.verify_token must be an
active integration's config.verify_token, and the answer is hub.challenge.

POST /integrations/whatsapp carries changes for one or more numbers. A change is handled
only when the integration of its number verifies X-Hub-Signature-256 with its app secret;
a request none of whose changes verifies gets 401. A message id is handled once (Meta
retries for days). A text message or a tap on a card's button reaches the agent; any
other kind of message is answered that only text is read. Of the message statuses only a
failed answer to an approval request is read, and noted on the request.
"""

import hmac
import json
import logging
import time
from collections import OrderedDict
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import PlainTextResponse

from shared.utils import channels
from shared.utils.channels import whatsapp
from server.request_body import raw_body

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/whatsapp", tags=["WhatsApp Integration"])

_seen: "OrderedDict[str, float]" = OrderedDict()
_SEEN_MAX = 5000

TEXT_ONLY = "I can only read text messages here."
EXPIRED = "That button has expired. Type your answer instead."


def _already_handled(key: str) -> bool:
    if key in _seen:
        return True
    _seen[key] = time.time()
    while len(_seen) > _SEEN_MAX:
        _seen.popitem(last=False)
    return False


def _verify_token_matches(token: str) -> bool:
    """Whether an active WhatsApp integration has this verify token. Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import ChannelIntegration
    if not token:
        return False
    db = get_database_client()
    session = db.get_session() if db else None
    if session is None:
        return False
    try:
        rows = session.query(ChannelIntegration).filter(ChannelIntegration.platform == "whatsapp",
                                                        ChannelIntegration.is_active.is_(True)).all()
        return any(hmac.compare_digest(str(r.get_config().get("verify_token") or ""), token)
                   for r in rows if r.get_config().get("verify_token"))
    finally:
        session.close()


@router.get("")
def whatsapp_handshake(request: Request) -> Response:
    params = request.query_params
    if params.get("hub.mode") == "subscribe" and _verify_token_matches(params.get("hub.verify_token") or ""):
        return PlainTextResponse(params.get("hub.challenge") or "")
    return Response(status_code=403)


def _snapshot(integration: Any) -> Dict[str, Any]:
    return {"id": integration.id, "agent_name": integration.agent_name, "bot_token": integration.bot_token,
            "team_id": integration.team_id, "project_id": integration.project_id}


def _text_of(message: Dict[str, Any]) -> Optional[str]:
    """The person's text, or a tapped button's; "" for a button that expired; None for
    another kind of message."""
    kind = message.get("type")
    if kind == "text":
        return ((message.get("text") or {}).get("body") or "").strip() or None
    if kind == "interactive":
        reply = message.get("interactive") or {}
        chosen = reply.get("button_reply") or reply.get("list_reply") or {}
        return whatsapp.value_of(chosen.get("id")) or ""
    if kind == "button":  # a template's quick reply
        return ((message.get("button") or {}).get("text") or "").strip()
    return None


def _not_delivered(status: Dict[str, Any], number: str) -> None:
    """Note on its approval request, or its hand-over, that an answer didn't reach the
    person: Meta may take a message and refuse it only in its status, with the ref it was
    sent with. Blocking."""
    from shared.utils import approval_service, handoff
    if status.get("status") != "failed":
        return
    ref, sessions = status.get("biz_opaque_callback_data"), whatsapp.session_of(number, "")
    request_id, handed_over = channels.approval_of_ref(ref), channels.handoff_of_ref(ref)
    why = whatsapp.why_failed(status)
    if request_id is not None:
        logger.warning("Approval request %s: the answer didn't reach the person: %s", request_id, why)
        approval_service.note_undelivered(request_id, why, session_prefix=sessions)
    elif handed_over is not None:
        logger.warning("Hand-over %s: an answer didn't reach the person: %s", handed_over[0], why)
        handoff.note_undelivered(*handed_over, why, session_prefix=sessions)


@router.post("")
def whatsapp_update(request: Request, background_tasks: BackgroundTasks,
                    request_raw: bytes = Depends(raw_body)) -> Response:
    adapter = channels.adapter_for("whatsapp")
    try:
        update = json.loads(request_raw)
    except Exception:
        return Response(status_code=400)
    if not isinstance(update, dict) or update.get("object") != "whatsapp_business_account":
        return Response(status_code=200)
    verified = False
    for entry in update.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            number = str((value.get("metadata") or {}).get("phone_number_id") or "")
            integration = channels.active_integration("whatsapp", number) if number.isdigit() else None
            if not integration or not adapter.verify(integration, request.headers, request_raw):
                continue
            verified = True
            snapshot = _snapshot(integration)
            for status in value.get("statuses") or []:
                _not_delivered(status, number)
            for message in value.get("messages") or []:
                wa_id = str(message.get("from") or "")
                if not wa_id.isdigit() or _already_handled(f"{number}:{message.get('id')}"):
                    continue
                place = channels.Place(chat=wa_id, session_id=whatsapp.session_of(number, wa_id), private=True)
                text = _text_of(message)
                if text:
                    background_tasks.add_task(channels.dispatch, adapter, snapshot, place, wa_id, text)
                else:
                    background_tasks.add_task(adapter.send, snapshot, place,
                                              EXPIRED if text == "" else TEXT_ONLY, False)
    if not verified:
        logger.warning("WhatsApp update without a valid signature")
        return Response(status_code=401)
    return Response(status_code=200)

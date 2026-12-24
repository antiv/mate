"""
Slack integration routes.

Receives Slack Events API callbacks, verifies the request signature, maps the
Slack (team, channel, thread) to a stable MATE conversation, runs the configured
agent, and posts the reply back into the thread. Agent [[CARD]] markers are
translated into Slack Block Kit; card button clicks arrive on /interactions and
are fed back to the agent. Approve and Reject on a request waiting in the approvals
inbox arrive there too, and go to shared.utils.slack_approvals.decide. The /memories
and /forget slash commands arrive on /commands (server/channel_commands.py).

A Slack user is a person to long-term memory and the profile: their runs carry the tag
of their MATE user id (_person_of).

The heavy lifting (agent invocation) is delegated to
`shared.utils.agent_invoke.run_agent_message`; this module is a thin Slack<->MATE
adapter. Configuration lives in the `channel_integrations` table.
"""

import hashlib
import hmac
import json
import logging
import re
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from shared.utils import channels
from shared.utils.agent_invoke import run_agent_message
from shared.utils.database_client import get_database_client
from shared.utils.models import DEFAULT_WORKSPACE_ID, ChannelIntegration, User
from shared.utils.slack_approvals import decide as decide_in_slack, is_approval_action
from shared.utils.workspaces import (
    agent_in_project_workspace, agent_roles_in, agent_workspace, in_projects_of, missing_from,
    project_is_open,
)
from server.request_context import RequestContext, get_api_request_context
from server.request_body import raw_body

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/slack", tags=["Slack Integration"])
dashboard_router = APIRouter(prefix="/dashboard/api", tags=["Dashboard - Channel Integrations"])


SLACK_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"
SLACK_AUTH_TEST_URL = "https://slack.com/api/auth.test"
_MENTION_RE = re.compile(r"<@[A-Z0-9]+>")

# Bounded set of recently handled Slack event ids — Slack retries deliveries, and
# we must not run the agent twice for the same message.
_seen_event_ids: "OrderedDict[str, float]" = OrderedDict()
_SEEN_MAX = 2000


def _already_handled(event_id: Optional[str]) -> bool:
    if not event_id:
        return False
    if event_id in _seen_event_ids:
        return True
    _seen_event_ids[event_id] = time.time()
    while len(_seen_event_ids) > _SEEN_MAX:
        _seen_event_ids.popitem(last=False)
    return False


def _get_integration(team_id: Optional[str]) -> Optional[ChannelIntegration]:
    """Look up the active Slack integration for a Slack workspace. A payload with no
    team id gets the oldest integration that has none, not any workspace's. One of a
    closed or suspended MATE workspace counts as none, and so does one whose agent has
    moved to another workspace."""
    db = get_database_client()
    session = db.get_session()
    if not session:
        return None
    try:
        query = session.query(ChannelIntegration).filter(
            ChannelIntegration.platform == "slack",
            ChannelIntegration.is_active.is_(True),
        )
        if team_id:
            query = query.filter(ChannelIntegration.team_id == team_id)
        else:
            query = query.filter(ChannelIntegration.team_id.is_(None))
        integration = query.order_by(ChannelIntegration.id).first()
        if integration and not (project_is_open(session, integration.project_id)
                                and agent_in_project_workspace(session, integration.agent_name,
                                                               integration.project_id)):
            return None
        if integration:
            session.expunge(integration)
        return integration
    finally:
        session.close()


def _verify_signature(secret: str, timestamp: str, raw_body: bytes, signature: str) -> bool:
    """Verify a Slack request signature (v0 scheme)."""
    if not secret or not timestamp or not signature:
        return False
    try:
        # Reject stale requests (replay protection): older than 5 minutes.
        if abs(time.time() - int(timestamp)) > 60 * 5:
            return False
    except ValueError:
        return False
    basestring = f"v0:{timestamp}:{raw_body.decode('utf-8', errors='replace')}"
    computed = "v0=" + hmac.new(
        secret.encode("utf-8"), basestring.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(computed, signature)


# --------------------------------------------------------------------------- #
# Rich-card translation: agents emit [[CARD]]{json} markers that the web chat
# renders as interactive cards. Slack can't read those, so we translate them to
# Block Kit blocks (section + buttons). Mirrors _extractCards in
# static/js/widget/chat.js.
# --------------------------------------------------------------------------- #

_CARD_RE = re.compile(r"\[\[(CARD|APPOINTMENT)\]\]\s*(?:```(?:json|JSON)?\s*)?\{")


def _balanced_end(text: str, start: int) -> int:
    """Index of the '}' that closes the object opened at `start`, or -1."""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _repair_card_json(s: str) -> str:
    """Fix near-JSON the models sometimes emit: \\' escapes and unescaped
    double quotes inside string values. Mirrors _repairCardJson in
    static/js/widget/chat.js."""
    s = s.replace("\\'", "'")
    out, in_str, esc = [], False, False
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                # A quote only closes the string if followed by a structural char.
                if re.match(r'\s*[,:\}\]]', s[i + 1:]):
                    in_str = False
                else:
                    out.append('\\"')
                    continue
        elif ch == '"':
            in_str = True
        out.append(ch)
    return "".join(out)


def _extract_cards(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Return (cleaned_text, [card_dicts]) by stripping [[CARD]] markers."""
    cards, ranges = [], []
    for m in _CARD_RE.finditer(text):
        brace_start = text.index("{", m.start())
        end = _balanced_end(text, brace_start)
        if end == -1:
            continue
        raw = text[brace_start:end + 1]
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            try:
                data = json.loads(_repair_card_json(raw))
            except json.JSONDecodeError:
                continue
        cards.append(data)
        end_ext = end + 1
        fence = re.match(r"[ \t]*\n?[ \t]*```[ \t]*\n?", text[end + 1:])
        if fence:
            end_ext += fence.end()
        ranges.append((m.start(), end_ext))
    cleaned = text
    for start, stop in sorted(ranges, key=lambda r: r[0], reverse=True):
        cleaned = cleaned[:start] + cleaned[stop:]
    return cleaned.strip(), cards


def _mrkdwn(s: str) -> str:
    """Light markdown → Slack mrkdwn: ** bold ** becomes * bold *."""
    return (s or "").replace("**", "*")


def _card_to_blocks(card: dict, counter: list) -> list:
    """Translate one card dict into Slack blocks. `counter` yields unique ids."""
    blocks = []
    if card.get("badge"):
        blocks.append({"type": "context",
                       "elements": [{"type": "mrkdwn", "text": _mrkdwn(str(card["badge"]))}]})

    section_lines = []
    if card.get("title"):
        section_lines.append(f"*{_mrkdwn(str(card['title']))}*")
    if card.get("subtitle"):
        section_lines.append(f"_{_mrkdwn(str(card['subtitle']))}_")
    for line in card.get("lines", []):
        section_lines.append(_mrkdwn(str(line)))
    if card.get("location"):
        section_lines.append(f"📍 {_mrkdwn(str(card['location']))}")

    section = {"type": "section",
               "text": {"type": "mrkdwn", "text": "\n".join(section_lines) or " "}}
    image = card.get("image")
    if isinstance(image, str) and image.startswith("http"):
        section["accessory"] = {"type": "image", "image_url": image,
                                "alt_text": str(card.get("title") or "image")}
    blocks.append(section)

    elements = []
    for act in card.get("actions", []):
        kind = act.get("kind")
        label = str(act.get("label") or "Select")[:75]
        counter[0] += 1
        button = {"type": "button", "text": {"type": "plain_text", "text": label, "emoji": True}}
        if kind == "link" and act.get("value"):
            button["url"] = str(act["value"])
            button["action_id"] = f"card_link_{counter[0]}"
            elements.append(button)
        elif kind == "message":
            # Carried back to us on click; the click handler runs the agent with it.
            button["value"] = str(act.get("value") or label)[:2000]
            button["action_id"] = f"card_msg_{counter[0]}"
            elements.append(button)
        # kind == "ics" and others are skipped — not expressible as a Slack button.

    if elements:
        # Slack allows max 25 elements per actions block.
        blocks.append({"type": "actions", "elements": elements[:25]})
    return blocks


def _build_reply(text: str) -> Tuple[str, Optional[List[Dict[str, Any]]]]:
    """Return (fallback_text, blocks_or_None) for a Slack message."""
    cleaned, cards = _extract_cards(text)
    if not cards:
        return text, None
    blocks = []
    if cleaned:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": _mrkdwn(cleaned)}})
    counter = [0]
    for card in cards:
        blocks.extend(_card_to_blocks(card, counter))
    # Slack caps a message at 50 blocks; keep the intro plus as many as fit.
    blocks = blocks[:50]
    fallback = cleaned or "(interactive message)"
    return fallback, blocks


async def _post_reply(bot_token: str, channel: str, text: str,
                      thread_ts: Optional[str], blocks: Optional[list] = None) -> Optional[str]:
    """Post a message. None once sent, else why Slack refused it."""
    payload = {"channel": channel, "text": text}
    if blocks:
        payload["blocks"] = blocks
    if thread_ts:
        payload["thread_ts"] = thread_ts
    headers = {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(SLACK_POST_MESSAGE_URL, json=payload, headers=headers)
        data = resp.json()
        if not data.get("ok"):
            logger.error("Slack chat.postMessage failed: %s", data.get("error"))
            return f"Slack: {data.get('error', 'refused')}"
    return None


def _conversation_ids(team_id: str, channel: str, thread_ts: Optional[str], is_dm: bool) -> Tuple[str, Optional[str]]:
    """Map a Slack location to (session_id, reply_thread), consistent across
    message events and button interactions."""
    if is_dm:
        # Direct message: one stable conversation per DM channel; reply inline.
        return f"slack_{team_id}_{channel}", None
    # Channel: keep the exchange in one thread so each thread is its own session.
    reply_thread = thread_ts
    return f"slack_{team_id}_{channel}_{reply_thread}", reply_thread


def _slack_user_id(team_id: str, slack_user: str, workspace_id: Optional[int] = None) -> str:
    """The MATE user id of a Slack user: per Slack workspace, as the same Slack user
    id in two workspaces must not share roles, profile, credentials or memory. Outside
    MATE's default workspace, per MATE workspace too: that workspace's admin sets the
    integration's team id and signing secret, so the Slack users its events name are
    theirs to choose, and must not be the default workspace's users with their roles."""
    if workspace_id in (None, DEFAULT_WORKSPACE_ID):
        return f"slack_{team_id}_{slack_user}"
    return f"slack_w{workspace_id}_{team_id}_{slack_user}"


def _workspace_of_agent(agent_name: str) -> Optional[int]:
    """The agent's workspace, None when it has no config or the database is down."""
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        return None
    try:
        return agent_workspace(session, agent_name)
    finally:
        session.close()


def _legacy_slack_user_id(slack_user: str) -> str:
    """The id before 1.6, without the workspace."""
    return f"slack_{slack_user}"


def _carry_over_roles(user_id: str, legacy_user_id: str, agent_name: str) -> None:
    """On a Slack user's first message under the per-workspace id, start them with
    the roles an admin gave the id they had before 1.6, so no one loses access to a
    restricted agent at the upgrade. Only roles: profile, credentials and memory of
    the old id stay with it. Only for an agent of the default workspace, where the old
    id lived: another workspace's admin sets their integration's signing secret, so
    the Slack user an event names is theirs to choose, and the old id's roles (admin
    among them) were never theirs to hand out. The user joins the agent's workspace,
    as one the platform creates for the agent would (get_or_create_user). Never raises."""
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        return
    try:
        if session.query(User.id).filter(User.user_id == user_id).first():
            return
        workspace_id = agent_workspace(session, agent_name)
        if workspace_id not in (None, DEFAULT_WORKSPACE_ID):
            return
        legacy = session.query(User).filter(User.user_id == legacy_user_id).first()
        if not legacy:
            return
        # Its platform roles, and its agent roles in the default workspace, which the
        # new user's membership there gets (shared/utils/workspaces.py)
        roles = legacy.get_roles()
        roles += [r for r in agent_roles_in(session, DEFAULT_WORKSPACE_ID, legacy_user_id)
                  if r not in roles]
        new_user = User(user_id=user_id)
        new_user.set_roles(roles)
        new_user.home_workspace_id = workspace_id
        session.add(new_user)
        session.commit()
        logger.info("Slack user %s starts with the roles of %s: %s", user_id, legacy_user_id, roles)
    except Exception as exc:
        # A concurrent first message created it, or the database failed: the user
        # is then created with the default role, as for any new id
        session.rollback()
        logger.warning("Could not carry roles from %s to %s: %s", legacy_user_id, user_id, exc)
        return
    finally:
        session.close()
    try:
        from shared.utils.audit_service import ACTION_USER_CREATE, RESOURCE_USER, log
        log("system", ACTION_USER_CREATE, RESOURCE_USER, resource_id=user_id,
            details={"roles": roles, "roles_from": legacy_user_id})
    except Exception as exc:
        logger.warning("Audit entry for %s failed: %s", user_id, exc)


def _person_of(user_id: str) -> Optional[str]:
    """The end-user tag of a Slack user's MATE user id, as a signed-in user's runs carry
    their own (person_memory.person_of_user). Blocking."""
    from shared.utils.person_memory import person_of_user
    return person_of_user(user_id)


def _command_reply(agent_name: str, user_id: str, command: tuple) -> str:
    """The reply to /memories or /forget for the Slack user and the integration's agent.
    Blocking."""
    from server import channel_commands
    workspace_id = _workspace_of_agent(agent_name)
    return channel_commands.answer(command, workspace_id, agent_name, _person_of(user_id), user_id)


IN_A_CHANNEL = ("I don't list what I keep about you in a channel. Send /memories to me "
                "in a direct message.")


async def _dispatch(integration_dict: dict, channel: str, slack_user: str,
                    session_id: str, reply_thread: Optional[str], user_text: str,
                    is_dm: bool = False) -> None:
    """Run the agent for `user_text` and post the (card-aware) reply to Slack. A
    /memories or /forget typed as a message is answered without the agent, in a direct
    message only, as the list is the person's (shared/utils/channels.dispatch)."""
    await channels.dispatch(channels.adapter_for("slack"), integration_dict,
                            channels.Place(chat=channel, session_id=session_id,
                                           thread=reply_thread, private=is_dm),
                            slack_user, user_text)


async def _handle_event(integration_dict: dict, event: dict) -> None:
    """Background task for an inbound message event (mention or DM)."""
    channel = event.get("channel")
    user_text = _MENTION_RE.sub("", event.get("text", "")).strip()
    team_id = integration_dict.get("team_id") or "t"
    is_dm = event.get("channel_type") == "im"
    thread_ts = event.get("thread_ts") or event.get("ts")
    session_id, reply_thread = _conversation_ids(team_id, channel, thread_ts, is_dm)
    await _dispatch(integration_dict, channel, event.get("user") or "unknown",
                    session_id, reply_thread, user_text, is_dm)


@router.post("/events", response_model=None)
def slack_events(request: Request, background_tasks: BackgroundTasks,
                 request_raw: bytes = Depends(raw_body)) -> Union[Response, Dict[str, Any]]:
    raw_body = request_raw
    try:
        payload = json.loads(request_raw)
    except Exception:
        return Response(status_code=400)

    # URL verification handshake (no signature/team available yet).
    if payload.get("type") == "url_verification":
        return {"challenge": payload.get("challenge", "")}

    team_id = payload.get("team_id")
    integration = _get_integration(team_id)
    if not integration:
        logger.warning("No active Slack integration for team_id=%s", team_id)
        return Response(status_code=404)

    if not channels.adapter_for("slack").verify(integration, request.headers, raw_body):
        logger.warning("Invalid Slack signature for team_id=%s", team_id)
        return Response(status_code=401)

    if payload.get("type") != "event_callback":
        return Response(status_code=200)

    # De-duplicate Slack's at-least-once retries.
    if _already_handled(payload.get("event_id")):
        return Response(status_code=200)

    event = payload.get("event") or {}
    # Accept channel mentions and direct messages to the bot.
    is_mention = event.get("type") == "app_mention"
    is_direct_message = event.get("type") == "message" and event.get("channel_type") == "im"
    if not (is_mention or is_direct_message):
        return Response(status_code=200)
    # Ignore the bot's own messages and edit/delete/system subtypes to avoid loops.
    if event.get("bot_id") or event.get("subtype"):
        return Response(status_code=200)

    # Snapshot the fields the background task needs (detached from the DB session).
    integration_dict = {
        "id": integration.id,
        "agent_name": integration.agent_name,
        "bot_token": integration.bot_token,
        "team_id": integration.team_id,
    }
    background_tasks.add_task(_handle_event, integration_dict, event)

    # Slack requires a response within 3s; ack now and process asynchronously.
    return Response(status_code=200)


@router.post("/interactions")
def slack_interactions(request: Request, background_tasks: BackgroundTasks,
                       request_raw: bytes = Depends(raw_body)) -> Response:
    """Handle Block Kit button clicks. A card 'message' button carries the text
    to send back to the agent as if the user had typed it."""
    raw_body = request_raw
    parsed = parse_qs(raw_body.decode("utf-8", errors="replace"))
    payload_raw = (parsed.get("payload") or [""])[0]
    if not payload_raw:
        return Response(status_code=400)
    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        return Response(status_code=400)

    team_id = (payload.get("team") or {}).get("id")
    integration = _get_integration(team_id)
    if not integration:
        logger.warning("No active Slack integration for interaction team_id=%s", team_id)
        return Response(status_code=404)

    if not channels.adapter_for("slack").verify(integration, request.headers, raw_body):
        logger.warning("Invalid Slack signature for interaction team_id=%s", team_id)
        return Response(status_code=401)

    if payload.get("type") != "block_actions":
        return Response(status_code=200)

    actions = payload.get("actions") or []
    value = actions[0].get("value") if actions else None
    # Approve or Reject on a request waiting in the approvals inbox
    if actions and is_approval_action(actions[0].get("action_id")):
        if not _already_handled(actions[0].get("action_ts")):
            background_tasks.add_task(channels.adapter_for("slack").decide, {
                "project_id": integration.project_id, "bot_token": integration.bot_token,
                "team_id": integration.team_id}, payload)
        return Response(status_code=200)
    if not value:
        # Link buttons (url) carry no value — Slack opens the URL, nothing to run.
        return Response(status_code=200)

    # De-duplicate Slack's retries (each click has a unique action_ts).
    if _already_handled(actions[0].get("action_ts")):
        return Response(status_code=200)

    channel = (payload.get("channel") or {}).get("id")
    slack_user = (payload.get("user") or {}).get("id") or "unknown"
    message = payload.get("message") or {}
    is_dm = bool(channel and channel.startswith("D"))
    thread_ts = message.get("thread_ts") or message.get("ts")
    session_id, reply_thread = _conversation_ids(
        integration.team_id or "t", channel, thread_ts, is_dm)

    integration_dict = {
        "id": integration.id,
        "agent_name": integration.agent_name,
        "bot_token": integration.bot_token,
        "team_id": integration.team_id,
    }
    background_tasks.add_task(_dispatch, integration_dict, channel, slack_user,
                             session_id, reply_thread, value)

    # Ack within 3s; the agent runs asynchronously.
    return Response(status_code=200)


@router.post("/commands", response_model=None)
def slack_commands(request: Request, request_raw: bytes = Depends(raw_body)) -> Union[Response, Dict[str, Any]]:
    """The /memories and /forget slash commands (#587, 0.6): answered to the Slack user
    alone (ephemeral), for the integration's agent, without running it."""
    from server import channel_commands
    parsed = parse_qs(request_raw.decode("utf-8", errors="replace"))

    def field(name: str) -> str:
        return (parsed.get(name) or [""])[0]

    integration = _get_integration(field("team_id"))
    if not integration:
        return Response(status_code=404)
    if not channels.adapter_for("slack").verify(integration, request.headers, request_raw):
        logger.warning("Invalid Slack signature for a command, team_id=%s", field("team_id"))
        return Response(status_code=401)
    command = channel_commands.parse(f"{field('command')} {field('text')}")
    slack_user = field("user_id")
    if not command or not slack_user:
        return {"response_type": "ephemeral",
                "text": "I know /memories and /forget."}
    user_id = _slack_user_id(integration.team_id or "t", slack_user,
                             _workspace_of_agent(integration.agent_name))
    return {"response_type": "ephemeral",
            "text": _command_reply(integration.agent_name, user_id, command)}


# ---------------------------------------------------------------------------
# Dashboard CRUD for channel integrations
# ---------------------------------------------------------------------------

_EDITABLE_FIELDS = (
    "platform", "project_id", "agent_name", "label",
    "bot_token", "signing_secret", "is_active",
)


async def _slack_team(bot_token: Optional[str]) -> Tuple[str, str]:
    """The (id, name) of the Slack team the bot token is of, as Slack's auth.test names
    it. 400 when Slack refuses the token; 502 when Slack gives no answer, rather than
    saving a team nobody checked."""
    token = (bot_token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="A Slack integration needs a bot token")
    unreachable = HTTPException(status_code=502, detail="Slack could not be reached to check the bot token. "
                                "Nothing was saved; try again.")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # In the body, as httpx quotes a header it cannot send in its error
            resp = await client.post(SLACK_AUTH_TEST_URL, data={"token": token})
        answer = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Slack auth.test failed: %s", type(exc).__name__)
        raise unreachable from None
    if not isinstance(answer, dict):
        logger.warning("Slack auth.test answered %s", resp.status_code)
        raise unreachable
    if not answer.get("ok"):
        raise HTTPException(status_code=400, detail=f"Slack refused the bot token: {answer.get('error')}")
    if not answer.get("team_id"):
        logger.warning("Slack auth.test named no team")
        raise unreachable
    return answer["team_id"], answer.get("team") or answer["team_id"]


def _workspace_integration(session: Session, ctx: RequestContext,
                           integration_id: int) -> ChannelIntegration:
    """The integration, if its project is the caller's workspace's; 404 otherwise."""
    integration = session.query(ChannelIntegration).filter(
        ChannelIntegration.id == integration_id,
        *in_projects_of(ChannelIntegration.project_id, ctx.workspace_id)).first()
    if not integration:
        raise HTTPException(status_code=404, detail="Integration not found")
    return integration


def _check_target(session: Session, ctx: RequestContext, project_id: Optional[int],
                  agent_name: str) -> None:
    """404 unless the project and agent are the workspace's."""
    missing = missing_from(session, ctx.workspace_id, is_platform_admin=ctx.is_platform_admin,
                           project_id=project_id, agent_name=agent_name)
    if missing:
        raise HTTPException(status_code=404, detail=f"{missing} not found")


_TEAM_TAKEN = ("This Slack team is already connected. "
               "If it is yours, ask a platform administrator.")


def _check_team(session: Session, team_id: str, integration_id: Optional[int] = None,
                taken: str = _TEAM_TAKEN) -> None:
    """409 when another integration, of any workspace, has the Slack team (V047), or the
    Telegram bot. It doesn't say whose: the first to connect a team keeps it, and a
    platform administrator, who opens every workspace, resolves a dispute."""
    if session.query(ChannelIntegration.id).filter(
            ChannelIntegration.team_id == team_id,
            ChannelIntegration.id != integration_id).first():
        raise HTTPException(status_code=409, detail=taken)


_BOT_TAKEN = ("This Telegram bot is already connected. "
              "If it is yours, ask a platform administrator.")
_NUMBER_TAKEN = ("This WhatsApp number is already connected. "
                 "If it is yours, ask a platform administrator.")
_TELEGRAM_SECRET = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


async def _telegram_bot(bot_token: Optional[str]) -> Tuple[str, str]:
    """(bot id, username) of a Telegram bot token (getMe), else 400."""
    from shared.utils.channels import telegram
    try:
        return await telegram.identify(bot_token)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _whatsapp_number(bot_token: Optional[str], number_id: Any) -> Tuple[str, str]:
    """(phone number id, verified name and number) of a WhatsApp number, else 400."""
    from shared.utils.channels import whatsapp
    try:
        return await whatsapp.identify(bot_token, number_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _whatsapp_config(given: Any, stored: Optional[dict] = None) -> dict:
    """The config of a WhatsApp integration: what is given, the stored verify token (or
    a new one) kept, as Meta's handshake answers with it."""
    from shared.utils.channels import whatsapp
    config = {**(stored or {}), **(given if isinstance(given, dict) else {})}
    config["verify_token"] = (stored or {}).get("verify_token") or whatsapp.new_verify_token()
    return config


def _telegram_secret(given: Optional[str]) -> str:
    """The webhook's secret token: the one given, else a new one. 400 for one Telegram
    doesn't take."""
    from shared.utils.channels import telegram
    if not given:
        return telegram.new_secret()
    if not _TELEGRAM_SECRET.match(given):
        raise HTTPException(status_code=400, detail="A Telegram secret token is 1-256 of A-Z, a-z, 0-9, _ and -")
    return given


async def _webhook(integration: ChannelIntegration) -> dict:
    """For a Telegram integration, whether its webhook was set: {"webhook": "set"} or
    why not. For a WhatsApp one, what to enter in the Meta app: the callback URL and the
    verify token. Nothing for another platform."""
    if integration.platform == "whatsapp":
        from shared.utils.channels import whatsapp
        return {"webhook": {"callback_url": whatsapp.webhook_url(),
                            "verify_token": integration.get_config().get("verify_token")}}
    if integration.platform != "telegram":
        return {}
    from shared.utils.channels import telegram
    return {"webhook": await telegram.connect(integration.bot_token, integration.team_id,
                                              integration.signing_secret)}


@dashboard_router.get("/channel-integrations")
def list_integrations(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        rows = session.query(ChannelIntegration).filter(
            *in_projects_of(ChannelIntegration.project_id, ctx.workspace_id)).order_by(
            ChannelIntegration.created_at.desc()
        ).all()
        return {"success": True, "integrations": [r.to_dict() for r in rows]}
    finally:
        session.close()


@dashboard_router.post("/channel-integrations")
async def create_integration(request: Request,
                             ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    data = await request.json()
    project_id = data.get("project_id")
    agent_name = (data.get("agent_name") or "").strip()
    if not project_id or not agent_name:
        raise HTTPException(status_code=400, detail="project_id and agent_name are required")

    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        _check_target(session, ctx, project_id, agent_name)
        platform = (data.get("platform") or "slack").strip()
        bot_token = (data.get("bot_token") or "").strip() or None
        team_id = team_name = None
        signing_secret = data.get("signing_secret")
        if platform == "slack":
            team_id, team_name = await _slack_team(bot_token)
            _check_team(session, team_id)
        elif platform == "telegram":
            team_id, team_name = await _telegram_bot(bot_token)
            _check_team(session, team_id, taken=_BOT_TAKEN)
            signing_secret = _telegram_secret((signing_secret or "").strip())
        elif platform == "whatsapp":
            config = data.get("config") if isinstance(data.get("config"), dict) else {}
            team_id, team_name = await _whatsapp_number(bot_token, config.get("phone_number_id"))
            _check_team(session, team_id, taken=_NUMBER_TAKEN)
            if not (signing_secret or "").strip():
                raise HTTPException(status_code=400, detail="Enter the Meta app's secret")
            data["config"] = _whatsapp_config(config)
        integration = ChannelIntegration(
            platform=platform,
            project_id=project_id,
            agent_name=agent_name,
            label=data.get("label"),
            team_id=team_id,
            team_name=team_name,
            bot_token=bot_token,
            signing_secret=signing_secret,
            is_active=data.get("is_active", True),
        )
        if isinstance(data.get("config"), dict):
            integration.set_config(data["config"])
        session.add(integration)
        session.commit()
        session.refresh(integration)
        return {"success": True, "integration": integration.to_dict(), **await _webhook(integration)}
    except HTTPException:
        raise
    except IntegrityError:
        # Connected by another request since the check
        session.rollback()
        raise HTTPException(status_code=409, detail=_TEAM_TAKEN)
    except Exception as exc:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        session.close()


@dashboard_router.put("/channel-integrations/{integration_id}")
async def update_integration(integration_id: int, request: Request,
                             ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    data = await request.json()
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        integration = _workspace_integration(session, ctx, integration_id)
        if any(field in data for field in ("project_id", "agent_name")):
            agent_name = data.get("agent_name", integration.agent_name)
            _check_target(session, ctx, data.get("project_id", integration.project_id),
                          agent_name.strip() if isinstance(agent_name, str) else agent_name)
        platform = data.get("platform", integration.platform)
        # A row from before V052 has no team name: its team was typed in, and is checked
        # when it is edited. It can be switched off without Slack's answer.
        unchecked = not integration.team_name and data.get("is_active", integration.is_active)
        if platform == "slack" and (
                "bot_token" in data or platform != integration.platform or unchecked):
            team_id, team_name = await _slack_team(data.get("bot_token", integration.bot_token))
            _check_team(session, team_id, integration.id)
            integration.team_id, integration.team_name = team_id, team_name
        config = data.get("config") if isinstance(data.get("config"), dict) else None
        if platform == "whatsapp" and ("bot_token" in data or platform != integration.platform or (
                config is not None and str(config.get("phone_number_id") or "")
                != str(integration.get_config().get("phone_number_id") or ""))):
            stored = integration.get_config() if platform == integration.platform else {}
            number = (config or {}).get("phone_number_id") or stored.get("phone_number_id")
            team_id, team_name = await _whatsapp_number(data.get("bot_token", integration.bot_token), number)
            _check_team(session, team_id, integration.id, taken=_NUMBER_TAKEN)
            integration.team_id, integration.team_name = team_id, team_name
            if platform != integration.platform and not data.get("signing_secret"):
                raise HTTPException(status_code=400, detail="Enter the Meta app's secret")
        if platform == "whatsapp":
            data["config"] = _whatsapp_config(config or {}, integration.get_config()
                                              if platform == integration.platform else {})
        telegram_changed = platform == "telegram" and (
            "bot_token" in data or "signing_secret" in data or platform != integration.platform)
        if telegram_changed:
            team_id, team_name = await _telegram_bot(data.get("bot_token", integration.bot_token))
            _check_team(session, team_id, integration.id, taken=_BOT_TAKEN)
            integration.team_id, integration.team_name = team_id, team_name
            data["signing_secret"] = _telegram_secret(
                (data.get("signing_secret") or "").strip()
                or (integration.signing_secret if platform == integration.platform else None))
        for field in _EDITABLE_FIELDS:
            if field in data:
                val = data[field]
                if field in ("agent_name", "bot_token") and isinstance(val, str):
                    val = val.strip()
                setattr(integration, field, val)
        if isinstance(data.get("config"), dict):
            integration.set_config(data["config"])
        # One carried here without its keys (integration_carry) is switched on with them
        if integration.is_active and not integration.bot_token:
            raise HTTPException(status_code=400, detail="Enter the integration's token to switch it on")
        if integration.is_active and integration.platform == "whatsapp" and not integration.signing_secret:
            raise HTTPException(status_code=400, detail="Enter the Meta app's secret")
        session.commit()
        session.refresh(integration)
        return {"success": True, "integration": integration.to_dict(),
                **(await _webhook(integration) if telegram_changed or integration.platform == "whatsapp" else {})}
    except HTTPException:
        raise
    except IntegrityError:
        # Connected by another request since the check
        session.rollback()
        raise HTTPException(status_code=409, detail=_TEAM_TAKEN)
    except Exception as exc:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        session.close()


def _base_url(request: Request) -> str:
    """MATE's address for a platform: MATE_PUBLIC_URL, else the one this request came to."""
    import os
    return ((os.getenv("MATE_PUBLIC_URL") or "").strip() or str(request.base_url)).rstrip("/")


def _detached_integration(ctx: RequestContext, integration_id: int) -> ChannelIntegration:
    """The workspace's integration, detached from the database; 404 otherwise. Blocking."""
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        integration = _workspace_integration(session, ctx, integration_id)
        session.expunge(integration)
        return integration
    finally:
        session.close()


@dashboard_router.get("/channel-integrations/{integration_id}/setup")
async def integration_setup(integration_id: int, request: Request,
                            ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """What to enter on the platform's side for the integration: Slack's request URLs, a
    Telegram bot's webhook as Telegram has it (getWebhookInfo), or the Meta app's callback
    URL and verify token for a WhatsApp number. No token or secret."""
    import asyncio
    integration = await asyncio.to_thread(_detached_integration, ctx, integration_id)
    platform, team_id, token = integration.platform, integration.team_id, integration.bot_token
    config = integration.get_config()
    base = _base_url(request)
    if platform == "slack":
        return {"platform": platform, "urls": {
            "events": f"{base}/integrations/slack/events",
            "interactions": f"{base}/integrations/slack/interactions",
            "commands": f"{base}/integrations/slack/commands"}}
    if platform == "telegram":
        from shared.utils.channels import telegram
        answer = await telegram.call(token or "", "getWebhookInfo", {}) if token else {}
        info = answer.get("result") if answer.get("ok") else None
        return {"platform": platform, "expected_url": telegram.webhook_url(team_id or ""),
                "webhook": {"url": info.get("url") or "", "pending": info.get("pending_update_count", 0),
                            "last_error": info.get("last_error_message")} if isinstance(info, dict) else None,
                "error": None if info is not None else (answer.get("description") or "Telegram didn't answer")}
    if platform == "whatsapp":
        from shared.utils.channels import whatsapp
        return {"platform": platform, "callback_url": whatsapp.webhook_url(),
                "verify_token": config.get("verify_token")}
    return {"platform": platform}


@dashboard_router.post("/channel-integrations/{integration_id}/webhook")
async def reconnect_integration(integration_id: int,
                                ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """Point a Telegram bot at MATE again (setWebhook), such as after MATE_PUBLIC_URL was
    set or the webhook was changed elsewhere. 400 for another platform."""
    import asyncio
    integration = await asyncio.to_thread(_detached_integration, ctx, integration_id)
    if integration.platform != "telegram":
        raise HTTPException(status_code=400, detail="Only a Telegram bot is pointed at MATE from here")
    return await _webhook(integration)


@dashboard_router.delete("/channel-integrations/{integration_id}")
def delete_integration(integration_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        integration = _workspace_integration(session, ctx, integration_id)
        token = integration.bot_token if integration.platform == "telegram" else None
        # Its limit goes with it: a later integration may get the same id
        from shared.utils.models import RateLimitConfig
        session.query(RateLimitConfig).filter(
            RateLimitConfig.scope == "integration",
            RateLimitConfig.scope_id == str(integration.id)).delete(synchronize_session=False)
        session.delete(integration)
        session.commit()
        if token:
            # Telegram stops sending the bot's updates to MATE
            from shared.utils.channels import telegram
            telegram.call_blocking(token, "deleteWebhook", {})
        return {"success": True}
    except HTTPException:
        raise
    except Exception as exc:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(exc))
    finally:
        session.close()

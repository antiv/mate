"""
Channel adapters (#587, 2.1): what MATE does with a chat platform's messages, written
once, and what differs per platform behind one interface.

An adapter verifies an incoming request, maps the platform's user to a MATE user id,
sends an answer (with the agent's cards as the platform shows them), decides an
approval button, and posts an operator's answer to a handed-over conversation
(part 1). `dispatch` is the part every channel shares: a /memories or /forget typed as
a message, else the agent's run, then the answer. A message a limit stops gets a short
notice instead (over_limit).

Slack is the first adapter (slack.py). An adapter is found by its platform, the
`platform` column of channel_integrations (adapter_for), or by the MATE user id of a
conversation (adapter_of_user), as each platform's user ids start with its own prefix.
"""

import asyncio
import importlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

ERROR_REPLY = "Sorry — I hit an error while processing that."
# What a person gets when a limit stops their message: never the limit's figures
LIMIT_REPLY = "Too many messages right now. Please try again later."
# A person is told about a limit once a minute at most, so a flood isn't answered
_LIMIT_NOTICE_SECONDS = 60
_limit_noticed: Dict[Tuple[Any, str], float] = {}

# platform -> "module:class"; imported on first use
KNOWN = {
    "slack": "shared.utils.channels.slack:SlackAdapter",
    "telegram": "shared.utils.channels.telegram:TelegramAdapter",
    "whatsapp": "shared.utils.channels.whatsapp:WhatsAppAdapter",
}
_loaded: Dict[str, "ChannelAdapter"] = {}


@dataclass
class Place:
    """Where a message came from, and so where its answer goes."""
    chat: str                     # the platform's chat (a Slack channel)
    session_id: str               # the MATE session of the conversation
    thread: Optional[str] = None  # the thread to answer in, if any
    private: bool = False         # a direct message to the bot, not a group
    ref: Optional[str] = None     # given back by a platform that refuses the message only later


class ChannelAdapter:
    """One chat platform. `integration` is a dict snapshot of a channel_integrations
    row (agent_name, its secrets, the platform's ids), detached from the database."""

    platform: str = ""
    # Every MATE user id the adapter makes starts with it
    user_prefix: str = ""
    # The answer to /memories or /forget in a group: the list is the person's own
    in_a_group: str = ("I don't list what I keep about you here. Send /memories to me "
                       "in a direct message.")

    def verify(self, integration: Any, headers: Mapping[str, str], raw_body: bytes) -> bool:
        """Whether the request was sent by the platform for this integration."""
        raise NotImplementedError

    def user_id(self, integration: Dict[str, Any], platform_user: str) -> str:
        """The MATE user id of the platform's user. Blocking."""
        raise NotImplementedError

    async def send(self, integration: Dict[str, Any], place: Place, text: str,
                   cards: bool = True) -> Optional[str]:
        """Post `text` to the place; with cards, the agent's cards as the platform's
        own buttons and fields. None once sent, else why the platform refused it."""
        raise NotImplementedError

    def place_of(self, found: Dict[str, Any]) -> Optional[Tuple[Optional[str], Place]]:
        """The team id (ChannelIntegration.team_id) and the place of a conversation of this
        platform, read from its user_id and session_id; None when it is none."""
        return None

    def before_run(self, integration: Dict[str, Any], user_id: str, platform_user: str) -> None:
        """Anything to do before the person's first run, such as carrying roles over."""

    def person_of(self, user_id: str) -> Optional[str]:
        """The end-user tag of the user's runs (person_memory.person_of_user). Blocking."""
        from shared.utils.person_memory import person_of_user
        return person_of_user(user_id)

    async def run(self, integration: Dict[str, Any], user_id: str, session_id: str,
                  text: str) -> Optional[str]:
        """Run the integration's agent for the message and return its answer."""
        from shared.utils.agent_invoke import run_agent_message
        return await run_agent_message(
            agent_name=integration["agent_name"], user_id=user_id, session_id=session_id,
            text=text, end_user=await asyncio.to_thread(self.person_of, user_id))

    def command_reply(self, integration: Dict[str, Any], user_id: str, command: tuple) -> str:
        """The answer to /memories or /forget, for the user and the integration's agent.
        Blocking."""
        from server import channel_commands
        workspace_id = workspace_of_agent(integration["agent_name"])
        return channel_commands.answer(command, workspace_id, integration["agent_name"],
                                       self.person_of(user_id), user_id)

    async def decide(self, integration: Dict[str, Any], payload: Dict[str, Any]) -> None:
        """A click on Approve or Reject of a request in the approvals inbox. Never raises."""
        raise NotImplementedError

    def post_event(self, found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Post an operator's answer, or a notice that the assistant is back, to a handed-
        over conversation of this platform. (True, "posted"); (False, None) when there is
        nothing to post there; (False, why) when the platform refused. Never raises.
        Blocking."""
        return False, None


def active_integration(platform: str, team_id: Optional[str]) -> Any:
    """The active integration of a platform for its team (a Slack team, a Telegram bot),
    detached from the database. One with no team id gets the oldest that has none, not
    any workspace's. One of a closed or suspended MATE workspace counts as none, and so
    does one whose agent has moved to another workspace."""
    from shared.utils.database_client import get_database_client
    from shared.utils.models import ChannelIntegration
    from shared.utils.workspaces import agent_in_project_workspace, project_is_open
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        return None
    try:
        query = session.query(ChannelIntegration).filter(
            ChannelIntegration.platform == platform,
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


def workspace_of_agent(agent_name: str) -> Optional[int]:
    """The agent's workspace, None when it has no config or the database is down.
    Blocking."""
    from shared.utils.database_client import get_database_client
    from shared.utils.workspaces import agent_workspace
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        return None
    try:
        return agent_workspace(session, agent_name)
    finally:
        session.close()


def adapter_for(platform: Optional[str]) -> Optional[ChannelAdapter]:
    """The adapter of a platform, None for one MATE has none for."""
    platform = platform or ""
    if platform in _loaded:
        return _loaded[platform]
    target = KNOWN.get(platform)
    if not target:
        return None
    module, name = target.split(":")
    adapter = getattr(importlib.import_module(module), name)()
    _loaded[platform] = adapter
    return adapter


def adapter_of_user(user_id: Optional[str]) -> Optional[ChannelAdapter]:
    """The adapter whose users the MATE user id is, else None."""
    for platform in KNOWN:
        adapter = adapter_for(platform)
        if adapter and adapter.user_prefix and (user_id or "").startswith(adapter.user_prefix):
            return adapter
    return None


def post_event(found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """Post a hand-over's event to its conversation on the platform it is on, if any
    (ChannelAdapter.post_event). Never raises. Blocking."""
    adapter = adapter_of_user(found.get("user_id"))
    if adapter is None:
        return False, None
    try:
        return adapter.post_event(found, event)
    except Exception as e:
        logger.warning("Hand-over %s: not posted to %s: %s", found.get("id"), adapter.platform, e)
        return False, type(e).__name__


def post_answer(request: Dict[str, Any], text: str) -> Tuple[bool, Optional[str]]:
    """Post the agent's answer after an approval request was decided to the conversation
    the request came from (approval_service.snapshot). (True, None) when posted; (False,
    None) when the run is no channel's; (False, why) when it could not be. Never raises.
    Blocking, and not for a thread with a running event loop."""
    adapter = adapter_for(request.get("source"))
    found = adapter.place_of(request) if adapter else None
    if found is None:
        return False, None
    team_id, place = found
    try:
        integration = active_integration(adapter.platform, team_id)
        # The conversation's own bot, unless it has gone to another workspace since
        if (not integration or not integration.bot_token
                or workspace_of_agent(integration.agent_name) != request.get("workspace_id")):
            return False, f"the workspace has no active {adapter.platform} integration for this conversation"
        place.ref = approval_ref(request["id"])
        why = asyncio.run(adapter.send(
            {"id": integration.id, "agent_name": integration.agent_name, "bot_token": integration.bot_token,
             "team_id": integration.team_id, "project_id": integration.project_id}, place, text))
        return why is None, why
    except Exception as e:
        logger.warning("Approval request %s: the answer was not posted to %s: %s",
                       request.get("id"), adapter.platform, e)
        return False, type(e).__name__


_APPROVAL_REF = "mate_approval:"


def approval_ref(request_id: int) -> str:
    """Place.ref of the answer to an approval request."""
    return f"{_APPROVAL_REF}{request_id}"


def approval_of_ref(ref: Any) -> Optional[int]:
    """The approval request a Place.ref names, else None."""
    number = ref[len(_APPROVAL_REF):] if isinstance(ref, str) and ref.startswith(_APPROVAL_REF) else ""
    return int(number) if number.isascii() and number.isdigit() else None


async def over_limit(adapter: ChannelAdapter, integration: Dict[str, Any], user_id: str) -> bool:
    """Whether a limit stops the person's message (RATE_LIMIT_ENABLED): the
    integration's own, then the person's, the agent's, its project's and its
    workspace's (rate_limit_service). An allowed message is counted. A check that
    fails lets the message through."""
    from shared.utils import rate_limit_service
    if not rate_limit_service.enabled():
        return False
    svc = rate_limit_service.get_rate_limit_service()
    integration_id = integration.get("id")
    try:
        result, _ = await svc.check_request_limit(
            user_id=user_id, agent_name=integration["agent_name"], integration_id=integration_id,
            user_prefix=adapter.user_id(integration, ""))
        if result.allowed:
            await svc.record_request(user_id=user_id, agent_name=integration["agent_name"],
                                     integration_id=integration_id)
            return False
    except Exception as e:
        logger.warning("Limits not checked for a %s message: %s", adapter.platform, e)
        return False
    logger.warning("[RATE_LIMIT] %s integration %s: %s", adapter.platform, integration_id, result.message)
    return True


def _notice_due(integration: Dict[str, Any], user_id: str) -> bool:
    """Whether to tell the person their message was stopped: once a minute at most."""
    now = time.monotonic()
    for key, at in list(_limit_noticed.items()):
        if now - at >= _LIMIT_NOTICE_SECONDS:
            del _limit_noticed[key]
    key = (integration.get("id"), user_id)
    if key in _limit_noticed:
        return False
    _limit_noticed[key] = now
    return True


async def dispatch(adapter: ChannelAdapter, integration: Dict[str, Any], place: Place,
                   platform_user: str, text: str) -> None:
    """Answer a person's message: a /memories or /forget without the agent (listed in
    a direct message only), else the agent's run, and send the answer."""
    if not place.chat or not text:
        return
    from server import channel_commands
    user_id = adapter.user_id(integration, platform_user)
    command = channel_commands.parse(text)
    if command:
        reply = (await asyncio.to_thread(adapter.command_reply, integration, user_id, command)
                 if place.private else adapter.in_a_group)
        await adapter.send(integration, place, reply, cards=False)
        return
    if await over_limit(adapter, integration, user_id):
        if _notice_due(integration, user_id):
            await adapter.send(integration, place, LIMIT_REPLY, cards=False)
        return
    adapter.before_run(integration, user_id, platform_user)
    try:
        reply = await adapter.run(integration, user_id, place.session_id, text)
    except Exception as exc:
        logger.exception("Agent invocation failed for a %s message: %s", adapter.platform, exc)
        reply = ERROR_REPLY
    if reply:
        await adapter.send(integration, place, reply)


_HANDOFF_REF = "mate_handoff:"


def handoff_ref(handoff_id: int, event_id: str) -> str:
    """The ref of an operator's answer, or a notice, in a handed-over conversation."""
    return f"{_HANDOFF_REF}{handoff_id}:{event_id}"


def handoff_of_ref(ref: Any) -> Optional[Tuple[int, str]]:
    """The hand-over and the event a handoff_ref names, else None."""
    if not isinstance(ref, str) or not ref.startswith(_HANDOFF_REF):
        return None
    number, _, event_id = ref[len(_HANDOFF_REF):].partition(":")
    return (int(number), event_id) if number.isascii() and number.isdigit() and event_id else None

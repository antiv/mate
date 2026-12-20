"""
A handed-over conversation in Slack (#587, step 3; documents/design/operator-handoff.md
§5): the operators' answers, and the notices that the assistant is back or no one came,
are posted to the conversation's Slack thread at once, by the workspace's Slack app.

A Slack conversation's session id names where it is (server/slack_routes.py,
_conversation_ids): slack_<team>_<channel> for a direct message, and
slack_<team>_<channel>_<thread ts> for a thread of a channel. The message is posted
with the bot token of the workspace's integration for that Slack team (the agent's,
else the workspace's oldest; slack_approvals.integration_for), and only when the run's
user is a Slack user.
"""

import logging
import re
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

SESSION = re.compile(r"^slack_([A-Za-z0-9]+)_([A-Za-z0-9]+)(?:_(\d+\.\d+))?$")
PERSON = "a person from the team"
NOT_HERE = "not a Slack conversation"


def target_of(found: Dict[str, Any]) -> Optional[Tuple[str, str, Optional[str]]]:
    """(team, channel, thread ts or None) of a Slack conversation, else None."""
    if not str(found.get("user_id") or "").startswith("slack_"):
        return None
    match = SESSION.match(str(found.get("session_id") or ""))
    return (match.group(1), match.group(2), match.group(3)) if match else None


def text_of(event: Dict[str, Any]) -> Optional[str]:
    """What Slack shows of an operator's answer or a notice, or None for any other event."""
    from .slack_approvals import _escape
    from . import handoff
    text = " ".join(p.get("text", "") for p in ((event.get("content") or {}).get("parts") or [])
                    if p.get("text")).strip()
    if not text:
        return None
    if event.get("author") == handoff.OPERATOR_AUTHOR:
        label = (event.get("customMetadata") or {}).get(handoff.OPERATOR_MARKER) or "Team"
        return f"*{_escape(label)}* ({PERSON}): {_escape(text)}"
    if (event.get("customMetadata") or {}).get(handoff.MARKER) in (handoff.KIND_BACK, handoff.KIND_EXPIRED):
        return f"_{_escape(text)}_"
    return None


def post_event(found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, str]:
    """Post the event to the conversation's Slack thread. (False, why) when it is no
    Slack conversation or Slack refused. Never raises. Blocking."""
    target = target_of(found)
    text = text_of(event)
    if target is None or text is None:
        return False, NOT_HERE
    team, channel, thread = target
    try:
        import httpx
        from . import handoff
        from .slack_approvals import SLACK_API, TIMEOUT, integration_for
        session = handoff._session()
        if session is None:
            return False, "no database"
        try:
            integration = integration_for(session, found.get("workspace_id"), found.get("agent_name"))
            token = integration.bot_token if integration and integration.team_id == team else None
        finally:
            session.close()
        if not token:
            return False, "the workspace has no active Slack integration for that team"
        body: Dict[str, Any] = {"channel": channel, "text": text}
        if thread:
            body["thread_ts"] = thread
        with httpx.Client(timeout=TIMEOUT) as client:
            answer = client.post(f"{SLACK_API}/chat.postMessage", headers={"Authorization": f"Bearer {token}"},
                                 json=body).json()
        if not answer.get("ok"):
            return False, f"Slack: {answer.get('error', 'refused')}"
        return True, "posted"
    except Exception as e:
        logger.warning("Hand-over %s: not posted to Slack: %s", found.get("id"), e)
        return False, type(e).__name__

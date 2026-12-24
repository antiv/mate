"""
Slack as a channel adapter (#587, 2.1). The Slack code stays where it was
(server/slack_routes.py, shared/utils/slack_approvals.py, shared/utils/handoff_slack.py);
the adapter names it through the interface of shared/utils/channels. It looks each
function up on its module when called, so a test that patches one there patches the
adapter too.
"""

from typing import Any, Dict, Mapping, Optional, Tuple

from . import ChannelAdapter, Place


def _routes():
    from server import slack_routes
    return slack_routes


class SlackAdapter(ChannelAdapter):
    platform = "slack"
    user_prefix = "slack_"

    @property
    def in_a_group(self) -> str:
        return _routes().IN_A_CHANNEL

    def verify(self, integration: Any, headers: Mapping[str, str], raw_body: bytes) -> bool:
        return _routes()._verify_signature(
            integration.signing_secret, headers.get("X-Slack-Request-Timestamp", ""),
            raw_body, headers.get("X-Slack-Signature", ""))

    def user_id(self, integration: Dict[str, Any], platform_user: str) -> str:
        routes = _routes()
        return routes._slack_user_id(integration.get("team_id") or "t", platform_user,
                                     routes._workspace_of_agent(integration["agent_name"]))

    async def send(self, integration: Dict[str, Any], place: Place, text: str,
                   cards: bool = True) -> Optional[str]:
        routes = _routes()
        if not cards:
            return await routes._post_reply(integration["bot_token"], place.chat, text, place.thread)
        fallback, blocks = routes._build_reply(text)
        return await routes._post_reply(integration["bot_token"], place.chat, fallback, place.thread, blocks)

    def place_of(self, found: Dict[str, Any]) -> Optional[Tuple[Optional[str], Place]]:
        from shared.utils import handoff_slack
        target = handoff_slack.target_of(found)
        if target is None:
            return None
        team, channel, thread = target
        # slack_routes names a conversation "t" when its integration has no team id
        return None if team == "t" else team, Place(chat=channel, session_id=found["session_id"], thread=thread)

    def before_run(self, integration: Dict[str, Any], user_id: str, platform_user: str) -> None:
        routes = _routes()
        routes._carry_over_roles(user_id, routes._legacy_slack_user_id(platform_user),
                                 integration["agent_name"])

    def person_of(self, user_id: str) -> Optional[str]:
        return _routes()._person_of(user_id)

    async def run(self, integration: Dict[str, Any], user_id: str, session_id: str,
                  text: str) -> Optional[str]:
        import asyncio
        routes = _routes()
        return await routes.run_agent_message(
            agent_name=integration["agent_name"], user_id=user_id, session_id=session_id,
            text=text, end_user=await asyncio.to_thread(self.person_of, user_id))

    def command_reply(self, integration: Dict[str, Any], user_id: str, command: tuple) -> str:
        return _routes()._command_reply(integration["agent_name"], user_id, command)

    async def decide(self, integration: Dict[str, Any], payload: Dict[str, Any]) -> None:
        await _routes().decide_in_slack(integration, payload)

    def post_event(self, found: Dict[str, Any], event: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        from shared.utils import handoff_slack
        posted, detail = handoff_slack.post_event(found, event)
        return posted, (None if detail == handoff_slack.NOT_HERE else detail)

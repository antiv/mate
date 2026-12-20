"""
Channel integrations carried with agents and projects (#587, 2.4). See docs/dev/channel-adapters.md.

Export and import, templates, Copy to workspace, Move to workspace and Move project
carry an agent's integrations as they carry the agent: without their keys. What goes
is the platform, the agent, the label and the settings that are no secret (a WhatsApp
number's id). The bot token, the signing or app secret, the verify token and the team
or bot the token named stay behind. The integration arrives switched off, and waits
for its token on the Integrations page: saving one checks it, as connecting a new
integration does.

A move or a copy leaves the source's integration where it was (agent_move.py says
what happens to it); the target gets one of its own.
"""

from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from .models import ChannelIntegration

# The settings that aren't secrets and go along
CARRIED_CONFIG = ("phone_number_id",)
_NAMES = {"slack": "Slack", "telegram": "Telegram", "whatsapp": "WhatsApp"}
_MAX_LABEL = 255


def platforms() -> Iterable[str]:
    from .channels import KNOWN
    return KNOWN


def name_of(integration: Any) -> str:
    """How the notes name an integration: its label, else its platform."""
    label = integration.get("label") if isinstance(integration, dict) else integration.label
    platform = integration.get("platform") if isinstance(integration, dict) else integration.platform
    return label or f"{_NAMES.get(platform, platform)} integration"


def definition(integration: ChannelIntegration) -> Dict[str, Any]:
    """What an export or a template keeps of an integration: never a token or a secret."""
    config = integration.get_config()
    return {"platform": integration.platform, "agent_name": integration.agent_name,
            "label": integration.label,
            "config": {key: config[key] for key in CARRIED_CONFIG if key in config}}


def definitions(session: Session, agent_names: Iterable[str]) -> List[Dict[str, Any]]:
    """The definitions of the agents' integrations."""
    names = list(agent_names)
    if not names:
        return []
    rows = session.query(ChannelIntegration).filter(
        ChannelIntegration.agent_name.in_(names)).order_by(ChannelIntegration.id).all()
    return [definition(row) for row in rows]


def _waiting(platform: str, agent_name: str, project_id: int, label: Optional[str],
             config: Dict[str, Any]) -> ChannelIntegration:
    integration = ChannelIntegration(platform=platform, project_id=project_id, agent_name=agent_name,
                                     label=label, team_id=None, team_name=None, bot_token=None,
                                     signing_secret=None, is_active=False)
    integration.set_config(config)
    return integration


def copy(session: Session, integration: ChannelIntegration, agent_name: str,
         project_id: int) -> ChannelIntegration:
    """A copy of the integration for the agent in the project, in the caller's
    transaction, without its keys and switched off."""
    copied = _waiting(integration.platform, agent_name, project_id, integration.label,
                      definition(integration)["config"])
    session.add(copied)
    return copied


def make(session: Session, item: Any, agent_name: str, project_id: int) -> Tuple[bool, Optional[str]]:
    """Makes an integration of an import or a template, in the caller's transaction,
    without keys and switched off, unless the agent has one of the platform and label
    already. Returns (made, why it was refused). A token or secret in the item is
    ignored: a file can't connect a bot."""
    if not isinstance(item, dict) or item.get("platform") not in platforms():
        return False, "A channel integration of a platform MATE doesn't know"
    label = item.get("label")
    if label is not None and (not isinstance(label, str) or len(label) > _MAX_LABEL):
        return False, f"{name_of({'platform': item['platform']})} of {agent_name}: its label isn't usable"
    label = label or None
    if session.query(ChannelIntegration.id).filter_by(
            agent_name=agent_name, platform=item["platform"], label=label).first():
        return False, None
    given = item.get("config") if isinstance(item.get("config"), dict) else {}
    config = {key: str(given[key])[:64] for key in CARRIED_CONFIG if given.get(key) is not None}
    session.add(_waiting(item["platform"], agent_name, project_id, label, config))
    return True, None


def notes(names: Iterable[str]) -> List[str]:
    """What a person does next about the integrations that arrived."""
    return [f"Channel integration {name}: enter its token on the Integrations page" for name in names]

"""
Long-term memory per person (#555, part 1): short facts a root agent remembers about the
person it talks to. Design: documents/design/memory-per-person.md.

- A memory belongs to a workspace, a root agent and a person. The person is the run's
  end-user tag (id:<hmac>, shared/utils/end_users.py), never the value it was made from,
  so an app's named user never crosses tokens. An ip: tag is never a person.
- Settings live in the agent's tool_config under "memory" (parse_settings), so they go
  with its versions, copies, moves, exports and templates. Off unless they are there.
- What may be stored is checked here (refusal): at most MAX_CONTENT characters, nothing
  that looks like a secret. The agent's output guardrails are applied by the caller.
- memory_extraction.py writes memories after a conversation ends; this module keeps
  what both writing and reading need.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .models import PersonMemory

logger = logging.getLogger(__name__)

SETTINGS_KEY = "memory"

DEFAULT_RETENTION_DAYS = 180
MAX_RETENTION_DAYS = 3650
MAX_REMEMBER = 1000
MAX_CONTENT = 300
# Per agent and person: past it, the ones updated longest ago go first
MAX_PER_PERSON = 100

VIA_USER, VIA_WIDGET, VIA_APP = "user", "widget", "app"

# What a memory may never hold. The PII guardrail's ssn and credit_card patterns
# (guardrails/pii_detector.py), and keys and tokens, which the guardrails don't look for.
_SECRETS = (
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
    re.compile(r"[A-Za-z0-9+_-]{40,}={0,2}"),
)
# A password stated outright: "password is ...", "lozinka je ..."
_STATED_SECRET = re.compile(r"\b(?:password|passcode|passwd|pin|lozinka|šifra|sifra)\b\s*(?:is|je|:|=)", re.I)


@dataclass(frozen=True)
class Settings:
    remember: Optional[str] = None
    retention_days: int = DEFAULT_RETENTION_DAYS
    model: Optional[str] = None


def validated(raw: Any) -> Dict[str, Any]:
    """The settings to store, from what the dashboard sends. Raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("Settings must be an object")
    remember = raw.get("remember")
    if remember is not None and not isinstance(remember, str):
        raise ValueError("remember must be text")
    remember = (remember or "").strip()
    if len(remember) > MAX_REMEMBER:
        raise ValueError(f"remember is at most {MAX_REMEMBER} characters")
    days = raw.get("retention_days", DEFAULT_RETENTION_DAYS)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_RETENTION_DAYS:
        raise ValueError(f"retention_days must be between 1 and {MAX_RETENTION_DAYS}")
    model = raw.get("model")
    if model is not None and (not isinstance(model, str) or len(model) > 255):
        raise ValueError("model must be a model name")
    settings: Dict[str, Any] = {"enabled": bool(raw.get("enabled", True)), "retention_days": days}
    if remember:
        settings["remember"] = remember
    if model and model.strip():
        settings["model"] = model.strip()
    return settings


def parse_settings(tool_config: Any) -> Optional[Settings]:
    """The agent's memory settings, or None when memory is off or they are not valid."""
    if isinstance(tool_config, str):
        try:
            tool_config = json.loads(tool_config or "{}")
        except (json.JSONDecodeError, TypeError):
            return None
    raw = tool_config.get(SETTINGS_KEY) if isinstance(tool_config, dict) else None
    if not isinstance(raw, dict) or raw.get("enabled") is False:
        return None
    try:
        stored = validated(raw)
    except ValueError:
        return None
    return Settings(stored.get("remember"), stored["retention_days"], stored.get("model"))


def is_person(tag: Any) -> bool:
    """Whether a run's end-user tag names a person: an id: tag, never an ip: one."""
    from .end_users import TAG_PATTERN
    return isinstance(tag, str) and tag.startswith("id:") and bool(TAG_PATTERN.match(tag))


def via_of(person: str, user_id: Optional[str]) -> Tuple[str, Optional[str]]:
    """How the person came, from the session's user id: a widget's visitor (widget_<key>_…),
    the session's user themselves (their own tag), else a user an app's token named.
    Blocking: the end-user key is read from the database once."""
    from .end_users import tag
    match = re.match(r"widget_(\d+)_", user_id or "")
    if match:
        return VIA_WIDGET, match.group(1)
    if user_id and tag(None, "", user_id, None) == person:
        return VIA_USER, None
    return VIA_APP, user_id


def refusal(content: Any) -> Optional[str]:
    """Why a memory's text may not be stored, or None."""
    if not isinstance(content, str) or not content.strip():
        return "empty"
    if len(content.strip()) > MAX_CONTENT:
        return f"longer than {MAX_CONTENT} characters"
    if _STATED_SECRET.search(content) or any(p.search(content) for p in _SECRETS):
        return "looks like a secret"
    return None


def expires(now: datetime, settings: Settings) -> datetime:
    return now + timedelta(days=settings.retention_days)


def memories_of(session: Any, workspace_id: int, agent_name: str, person: str,
                now: Optional[datetime] = None) -> List[PersonMemory]:
    """A person's memories that haven't expired, the most recently updated first."""
    query = session.query(PersonMemory).filter(
        PersonMemory.workspace_id == workspace_id, PersonMemory.agent_name == agent_name,
        PersonMemory.person == person)
    if now is not None:
        query = query.filter(PersonMemory.expires_at > now)
    return query.order_by(PersonMemory.updated_at.desc(), PersonMemory.id.desc()).all()


def delete_expired(session: Any, now: datetime) -> int:
    """Deletes the memories past their expires_at. Returns how many."""
    count = (session.query(PersonMemory).filter(PersonMemory.expires_at <= now)
             .delete(synchronize_session=False))
    session.commit()
    return count or 0


def embed(session: Any, memories: List[PersonMemory]) -> None:
    """Gives the memories a vector of KNOWLEDGE_EMBEDDING_MODEL when one is set and theirs
    is of another model or missing. With it off, vectors already stored stay, unused. A
    memory that can't be embedded keeps none, and is found by keyword. Does not commit."""
    from . import knowledge_store
    model = knowledge_store.default_embedding_model()
    stale = [m for m in memories if model and m.embedding_model != model]
    if not stale:
        return
    blobs = knowledge_store._embed([m.content for m in stale], model,
                                   stale[0].workspace_id, stale[0].project_id)
    for memory, blob in zip(stale, blobs or [None] * len(stale)):
        memory.embedding = blob
        memory.embedding_model = model if blob else None
        memory.dimensions = len(blob) // 4 if blob else None

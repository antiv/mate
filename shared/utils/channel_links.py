"""
Chat accounts linked to MATE users (#587, 2.2; V077 channel_links).

Telegram names a person only by a number, so a click on Approve in Telegram can't be
matched to a MATE user by email, as Slack's is. A MATE user gets a one-time code in
the account menu (new_code) and sends `/link <code>` to the bot in a private chat;
redeem then links that Telegram account to them. The code is good for CODE_MINUTES,
once, and only its sha256 is stored. A new code replaces the user's unused one; a
Telegram account is linked to one MATE user, the last that it sent a code of.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

CODE_MINUTES = 10
CODE_LENGTH = 8
# No 0/O, 1/I/L: a code is read off a screen and typed
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PLATFORMS = ("telegram",)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def _session() -> Any:
    from .database_client import get_database_client
    db = get_database_client()
    return db.get_session() if db else None


def new_code(user_id: str, platform: str) -> Tuple[str, datetime]:
    """A one-time code for the user to send to the platform's bot, and when it expires.
    RuntimeError without a database. Blocking."""
    from .models import ChannelLink
    code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
    expires = _now() + timedelta(minutes=CODE_MINUTES)
    session = _session()
    if session is None:
        raise RuntimeError("no database")
    try:
        session.query(ChannelLink).filter(ChannelLink.user_id == user_id, ChannelLink.platform == platform,
                                          ChannelLink.external_id.is_(None)).delete(synchronize_session=False)
        session.add(ChannelLink(platform=platform, user_id=user_id, code_hash=_hash(code),
                                code_expires_at=expires, created_at=_now()))
        session.commit()
        return code, expires
    finally:
        session.close()


def redeem(platform: str, external_id: str, code: str) -> Optional[str]:
    """Link the platform account to the user whose unused, unexpired code this is.
    Returns the MATE user id, None for a wrong or expired code. Blocking."""
    from .models import ChannelLink
    if not code or not external_id:
        return None
    session = _session()
    if session is None:
        return None
    try:
        row = session.query(ChannelLink).filter(
            ChannelLink.platform == platform, ChannelLink.code_hash == _hash(code),
            ChannelLink.external_id.is_(None)).first()
        if row is None:
            return None
        if row.code_expires_at is None or row.code_expires_at < _now():
            session.delete(row)
            session.commit()
            return None
        session.query(ChannelLink).filter(ChannelLink.platform == platform,
                                          ChannelLink.external_id == external_id).delete(synchronize_session=False)
        row.external_id, row.code_hash, row.code_expires_at, row.linked_at = external_id, None, None, _now()
        session.commit()
        return row.user_id
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def user_of(platform: str, external_id: Optional[str]) -> Optional[str]:
    """The MATE user the platform account is linked to, else None. Blocking."""
    from .models import ChannelLink
    if not external_id:
        return None
    session = _session()
    if session is None:
        return None
    try:
        row = session.query(ChannelLink.user_id).filter(ChannelLink.platform == platform,
                                                        ChannelLink.external_id == str(external_id)).first()
        return row[0] if row else None
    finally:
        session.close()


def links_of(user_id: str) -> List[Dict[str, Any]]:
    """The user's linked accounts. Blocking."""
    from .models import ChannelLink
    session = _session()
    if session is None:
        return []
    try:
        rows = session.query(ChannelLink).filter(ChannelLink.user_id == user_id,
                                                 ChannelLink.external_id.isnot(None)).order_by(ChannelLink.id).all()
        return [{"id": r.id, "platform": r.platform, "external_id": r.external_id,
                 "linked_at": r.linked_at.isoformat() if r.linked_at else None} for r in rows]
    finally:
        session.close()


def unlink(user_id: str, link_id: Optional[int] = None, platform: Optional[str] = None,
           external_id: Optional[str] = None) -> bool:
    """Remove one of the user's links, by its id or by the account. Blocking."""
    from .models import ChannelLink
    session = _session()
    if session is None:
        return False
    try:
        query = session.query(ChannelLink).filter(ChannelLink.user_id == user_id,
                                                  ChannelLink.external_id.isnot(None))
        if link_id is not None:
            query = query.filter(ChannelLink.id == link_id)
        else:
            query = query.filter(ChannelLink.platform == platform, ChannelLink.external_id == str(external_id))
        removed = query.delete(synchronize_session=False)
        session.commit()
        return bool(removed)
    finally:
        session.close()

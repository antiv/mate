"""
Who a run is for, counted on the usage log without keeping who it is (#498, part 10).

The auth server works out a run's end user and hands the agent server only a tag:

- "id:<hmac>" for a value: what the caller names (OpenAI's `user`, X-MATE-End-User),
  else what the entry point knows (the widget's visitor, the run's user id);
- "ip:<hmac>" for the client's IP address, the last resort.

The tag travels on RunConfig.custom_metadata under METADATA_KEY, and both runtimes copy
it into token_usage_logs.end_user. The value itself never leaves the auth server.

The HMAC keys are random and kept in system_settings. A value's key stays, so one
person counts once over any period. The IP's key is made for each UTC day and the
previous day's is deleted, so an IP counts one visitor for one day and can't be
followed longer. A named value is keyed with the caller that names it, so two apps that
both name a user "42" count two people.

The value is what the caller says: it counts users and never authorizes anything.
"""

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

# Key under RunConfig.custom_metadata; the auth server always replaces a caller's own
METADATA_KEY = "mate_end_user"

VALUE_KEY_SETTING = "end_user_key"
IP_KEY_PREFIX = "end_user_ip_key:"

TAG_PATTERN = re.compile(r"^(id|ip):[0-9a-f]{32}$")
MAX_VALUE_LENGTH = 512
ANONYMOUS = {"anonymous"}

_value_key: Optional[bytes] = None
_ip_key: Optional[Tuple[str, bytes]] = None


def _stored_key(setting_key: str, drop_prefix: Optional[str] = None) -> Optional[bytes]:
    """The key stored under setting_key, made the first time. Two processes making it at
    once both end up with the one that was stored first. With drop_prefix, the other
    keys under that prefix are deleted when it is made. None without a database."""
    from .database_client import get_database_client
    from .models import SystemSetting
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        return None
    try:
        row = session.get(SystemSetting, setting_key)
        if row is None:
            session.add(SystemSetting(setting_key=setting_key, value=secrets.token_hex(32),
                                      updated_by="system"))
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
            row = session.get(SystemSetting, setting_key)
            if drop_prefix:
                (session.query(SystemSetting)
                 .filter(SystemSetting.setting_key.like(f"{drop_prefix}%"),
                         SystemSetting.setting_key != setting_key)
                 .delete(synchronize_session=False))
                session.commit()
        return bytes.fromhex(row.value) if row and row.value else None
    except Exception as e:
        session.rollback()
        logger.warning("Could not read the end-user key %s: %s", setting_key, e)
        return None
    finally:
        session.close()


def _key_for_values() -> Optional[bytes]:
    global _value_key
    if _value_key is None:
        _value_key = _stored_key(VALUE_KEY_SETTING)
    return _value_key


def _key_for_ips(day: str) -> Optional[bytes]:
    global _ip_key
    if _ip_key is None or _ip_key[0] != day:
        key = _stored_key(IP_KEY_PREFIX + day, drop_prefix=IP_KEY_PREFIX)
        if key is None:
            return None
        _ip_key = (day, key)
    return _ip_key[1]


def _digest(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _clean(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()[:MAX_VALUE_LENGTH]
    return value if value and value not in ANONYMOUS else None


def tag(named: Optional[str], caller: str, known: Optional[str], ip: Optional[str]) -> Optional[str]:
    """The run's end-user tag, or None when there is nothing to count it by or no key.

    named: what the caller says its user is, keyed with `caller`;
    known: what the entry point knows, such as the widget's visitor or the run's user id;
    ip: the client's address. Blocking: the keys are read from the database once.
    """
    named, known, ip = _clean(named), _clean(known), _clean(ip)
    if named or known:
        key = _key_for_values()
        text = f"{caller}\n{named}" if named else f"\n{known}"
        return f"id:{_digest(key, text)}" if key else None
    if ip:
        key = _key_for_ips(datetime.now(timezone.utc).date().isoformat())
        return f"ip:{_digest(key, ip)}" if key else None
    return None


def of_metadata(metadata: Any) -> Optional[str]:
    """The tag on a run's custom_metadata, when it is one the auth server made."""
    if not isinstance(metadata, dict):
        return None
    value = metadata.get(METADATA_KEY)
    return value if isinstance(value, str) and TAG_PATTERN.match(value) else None


def stamp(payload: Dict[str, Any], value: Optional[str]) -> None:
    """Puts the tag on a run request, in place of anything the caller put there."""
    stamp_metadata(payload, METADATA_KEY, value)


def stamp_metadata(payload: Dict[str, Any], name: str, value: Optional[str]) -> None:
    """Sets `name` on a run request's custom_metadata, in place of anything the caller
    put there, under each spelling of custom_metadata the request uses."""
    keys = [k for k in ("custom_metadata", "customMetadata") if k in payload] or ["custom_metadata"]
    for key in keys:
        metadata = payload.get(key)
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        metadata.pop(name, None)
        if value:
            metadata[name] = value
        if metadata or key in payload:
            payload[key] = metadata

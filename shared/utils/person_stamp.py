"""
The person stamp (#672, 1.3): the auth server's word, on a run request, that this signed-in
person is there. Only a run with one uses the accounts people connected
(documents/design/tools-as-the-user.md, "Who the person is").

A run's user_id isn't that word: an administrator may run an agent under any id, and an app
names its users as it likes. server/person_stamp.py decides who gets a stamp.

It names the person, the agent and the conversation, holds for five minutes and is signed
with a key made from MATE_SECRET_KEY, since the agent server's own port has no sign-in. Both
runtimes read it once, when the run starts, and keep the person in current() for the run and
its subtasks.
"""

import base64
import hashlib
import hmac
import json
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Dict, Optional

from .end_users import stamp_metadata

METADATA_KEY = "mate_person"
SECONDS = 300


@dataclass(frozen=True)
class Person:
    """Who a run may act as, and where: the agent it was sent to, and MATE's own address
    (None when MATE doesn't know it), which a link to connect an account needs."""
    user_id: str
    app_name: str
    base: Optional[str] = None


_CURRENT: ContextVar[Optional[Person]] = ContextVar("mate_person", default=None)


def current() -> Optional[Person]:
    """The person of the run this code runs in, or None when nobody is there."""
    return _CURRENT.get()


def set_current(person: Optional[Person]) -> None:
    _CURRENT.set(person)


def _signature(body: str) -> Optional[str]:
    secret = os.getenv("MATE_SECRET_KEY", "").strip()
    if not secret:
        return None
    key = hashlib.sha256(f"mate-person:{secret}".encode("utf-8")).digest()
    return hmac.new(key, body.encode("utf-8"), hashlib.sha256).hexdigest()


def make(person: Person, session_id: str) -> Optional[str]:
    """The stamp, or None without MATE_SECRET_KEY: no account can be connected then."""
    claims = {"user": person.user_id, "app": person.app_name, "session": session_id, "base": person.base,
              "expires": int(time.time()) + SECONDS}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode("utf-8")).decode("ascii")
    signature = _signature(body)
    return f"{body}.{signature}" if signature else None


def stamp(payload: Dict[str, Any], value: Optional[str]) -> None:
    """Puts the stamp on a run request, in place of anything the caller put there."""
    stamp_metadata(payload, METADATA_KEY, value)


def of_run(metadata: Any, user_id: Any, app_name: Any, session_id: Any) -> Optional[Person]:
    """The person of a run, from its custom_metadata. None unless the stamp is the auth
    server's, still holds and was made for this person, agent and conversation."""
    value = metadata.get(METADATA_KEY) if isinstance(metadata, dict) else None
    if not isinstance(value, str) or not value.isascii():
        return None
    body, _, signature = value.partition(".")
    expected = _signature(body)
    if expected is None or not hmac.compare_digest(signature, expected):
        return None
    claims = json.loads(base64.urlsafe_b64decode(body))
    if claims["expires"] < time.time() or (claims["user"], claims["app"], claims["session"]) != (
            user_id, app_name, session_id):
        return None
    return Person(claims["user"], claims["app"], claims["base"])

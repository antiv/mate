"""
Which run requests get the person stamp (shared/utils/person_stamp.py, #672, 1.3): those a
signed-in person sent themselves, from the dashboard or from an app they signed in to.

An app can also start runs by itself, on a schedule, with the same token as its chat, so it
says which one this is: "unattended": false beside new_message for a message the person sent.
Without the field nobody is taken to be there: an app older than the field doesn't send it.
"""

import json
from typing import Any, Optional

from server.auth import _app_user, _get_session_user
from server.connection_routes import own_address
from server.run_body import run_field
from shared.utils.person_stamp import Person, make, stamp

UNATTENDED = "unattended"


class UnattendedNotBoolean(ValueError):
    """`unattended` is something other than true or false."""


def _person_there(request: Any, unattended: Optional[bool]) -> Optional[str]:
    """The person who sent the request themselves, or None. Basic auth, a personal access
    token and the administrator's bearer token are scripts."""
    if unattended:
        return None
    user_id = _get_session_user(request)
    if user_id:
        return user_id
    return _app_user(request) if unattended is False else None


def stamp_person(body: bytes, request: Any) -> bytes:
    """The proxy's run request with the person stamp in place of the caller's own, and
    without `unattended`. A body that isn't a JSON object is returned as it came. Raises
    UnattendedNotBoolean, and ConflictingFieldError for a field given two ways. Blocking."""
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    if not isinstance(payload, dict):
        return body
    unattended = payload.pop(UNATTENDED, None)
    if unattended is not None and not isinstance(unattended, bool):
        raise UnattendedNotBoolean()
    person = _person_there(request, unattended)
    app_name, session_id = run_field(payload, "app_name"), run_field(payload, "session_id")
    value = None
    # An administrator may run an agent as someone else, but not in that person's accounts
    if person and run_field(payload, "user_id") == person and isinstance(app_name, str) and isinstance(
            session_id, str):
        value = make(Person(person, app_name, own_address(request)), session_id)
    stamp(payload, value)
    return json.dumps(payload).encode("utf-8")

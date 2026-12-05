"""
A run's end user on the auth server's entry points (#498, part 10): the tag that
shared/utils/end_users.py makes, from what the request says and where it came from.
"""

import json
from typing import Any, Optional

from server.openai_translate import END_USER_HEADER
from server.run_body import run_field
from shared.utils.audit_service import _client_ip
from shared.utils.end_users import stamp, tag


def end_user_tag(request: Any, caller: str, known: Optional[str], named: Optional[str] = None) -> Optional[str]:
    """The tag for a request: `named` or the X-MATE-End-User header, else `known`, else
    the client's IP. Blocking: the keys are read from the database once."""
    if named is None and request is not None:
        named = request.headers.get(END_USER_HEADER)
    return tag(named, caller, known, _client_ip(request))


def stamp_run(body: bytes, caller: str, request: Any) -> bytes:
    """The proxy's run request with the end-user tag in place of the caller's own. A
    body that isn't a JSON object is returned as it came. Raises ConflictingFieldError
    for a user id given two ways. Blocking."""
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    if not isinstance(payload, dict):
        return body
    user_id = run_field(payload, "user_id")
    stamp(payload, end_user_tag(request, caller, user_id if isinstance(user_id, str) else None))
    return json.dumps(payload).encode("utf-8")

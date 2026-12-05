"""
Where a run came from, on the auth server's entry points (#498, part 11): the surface
it put on the run, which shared/utils/response_metrics.py records on the usage log.
"""

import json
from typing import Any

from server.auth import app_client
from shared.utils.response_metrics import APP_PREFIX, stamp


def origin_of(request: Any, surface: str) -> str:
    """`app:<client id>` for a request with a connected app's token, else `surface`.
    Blocking: an app's token is read from the database once a request."""
    client = app_client(request) if request is not None else None
    return f"{APP_PREFIX}{client}" if client else surface


def stamp_run_origin(body: bytes, request: Any) -> bytes:
    """The proxy's run request with its origin in place of the caller's own: the app's,
    else chat. A body that isn't a JSON object is returned as it came. Blocking."""
    try:
        payload = json.loads(body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return body
    if not isinstance(payload, dict):
        return body
    stamp(payload, origin_of(request, "chat"))
    return json.dumps(payload).encode("utf-8")

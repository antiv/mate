"""
The request body, read on the event loop for a plain (def) route.

A route that awaited only `request.json()` and then queried the database held the
event loop for as long as the queries took, and every other request waited, an agent's
reply streaming to a client included. Such a route is a plain function instead, which
FastAPI runs in its thread pool, and takes the body from this dependency:

    def update_thing(request: Request, request_raw: bytes = Depends(raw_body)):
        body = json.loads(request_raw)

json.loads of the raw body is what Request.json() does, so a route's own handling of a
body that isn't JSON stays as it was.
"""

from fastapi import Request


async def raw_body(request: Request) -> bytes:
    """The request's body, as bytes (b"" when there is none)."""
    return await request.body()

"""
The caller's chat accounts linked to MATE (#587, 2.2; shared/utils/channel_links.py),
from the account menu:

    GET    /dashboard/api/channel-links            the caller's linked accounts
    POST   /dashboard/api/channel-links/code       a one-time code to send to the bot
    DELETE /dashboard/api/channel-links/{link_id}  unlink one

A link is the person's, not a workspace's: every member may hold one, and each route
keeps to the caller's own.
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from server.request_context import RequestContext, get_api_request_context
from shared.utils import channel_links

router = APIRouter(prefix="/dashboard/api/channel-links", tags=["Dashboard - Users"])


@router.get("")
def list_channel_links(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    return {"links": channel_links.links_of(ctx.user_id)}


@router.post("/code")
def new_channel_link_code(ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    """A code for /link in a private chat with a Telegram bot of MATE, good for
    channel_links.CODE_MINUTES minutes, once."""
    try:
        code, expires = channel_links.new_code(ctx.user_id, "telegram")
    except RuntimeError:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"code": code, "expires_at": expires.isoformat() + "Z", "minutes": channel_links.CODE_MINUTES}


@router.delete("/{link_id}")
def delete_channel_link(link_id: int, ctx: RequestContext = Depends(get_api_request_context)) -> Dict[str, Any]:
    if not channel_links.unlink(ctx.user_id, link_id=link_id):
        raise HTTPException(status_code=404, detail="Link not found")
    return {"success": True}

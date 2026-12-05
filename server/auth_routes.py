"""
Authentication API routes for MATE auth server.

Handles token generation, revocation, login/logout, and the login page.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from shared.utils.auth_utils import (
    generate_token, verify_token, revoke_token, active_tokens,
    logout_basic_auth, clear_logged_out_status,
)
# The credentials are read from server.auth when used: configure_auth() sets them at startup
from server import auth
from server.auth import (
    verify_credentials, verify_bearer_token, get_auth_user,
    credentials_match,
)
from server.request_body import raw_body

logger = logging.getLogger(__name__)

router = APIRouter()

project_root = Path(__file__).parent.parent


@router.get("/login", tags=["Dashboard - Pages"])
def login_page(request: Request) -> HTMLResponse:
    """Login page for dashboard (no auth required)."""
    from urllib.parse import quote
    from server.oauth_routes import _safe_next, google_enabled, github_enabled
    templates_dir = project_root / "templates"
    templates = Jinja2Templates(directory=str(templates_dir))
    error_map = {
        "auth_failed": "OAuth authentication failed. Please try again.",
        "profile_fetch_failed": "Could not retrieve your profile from the provider.",
        "provider_not_configured": "That sign-in provider is not configured.",
        "not_allowed": "This account is not allowed to sign in. Contact your administrator.",
        "email_not_verified": "Your provider hasn't verified this email address. Verify it there, then sign in again.",
        "unknown_provider": "Unknown OAuth provider.",
    }
    error_key = request.query_params.get("error", "")
    # Single sign-on returns to the page that sent here, such as an invitation's
    next_url = _safe_next(request.query_params.get("redirect", ""))
    sso_next = "" if next_url == "/dashboard" else f"?next={quote(next_url, safe='')}"
    return templates.TemplateResponse(request, "login.html", {
        "request": request,
        "google_enabled": google_enabled(),
        "github_enabled": github_enabled(),
        "oauth_error": error_map.get(error_key, ""),
        "sso_next": sso_next,
    })


@router.post("/auth/token", tags=["Authentication"])
def generate_auth_token(
    request: Request,
    credentials: HTTPBasicCredentials = Depends(verify_credentials),
) -> Dict[str, Any]:
    """Generate a Bearer token for authenticated users."""
    clear_logged_out_status(credentials.username, credentials.password)
    token = generate_token()

    # Populate the encrypted session so the dashboard auth check succeeds
    # whether the client uses the cookie or the Bearer token.
    try:
        request.session["user"] = {
            "user_id": credentials.username,
            "display_name": credentials.username,
            "email": None,
            "provider": "basic",
        }
    except Exception:
        pass  # SessionMiddleware may not be present in all test setups

    try:
        from shared.utils.audit_service import log, ACTION_LOGIN, RESOURCE_AUTH
        log(credentials.username, ACTION_LOGIN, RESOURCE_AUTH, details={"method": "token"}, request=None)
    except Exception as e:
        logger.debug("Audit log login: %s", e)
    logger.debug("Token generated, active_tokens count: %d", len(active_tokens))
    return {"access_token": token, "token_type": "bearer", "username": credentials.username}


@router.post("/auth/revoke", tags=["Authentication"])
def revoke_auth_token(token: str, credentials=Depends(verify_bearer_token)) -> Dict[str, Any]:
    """Revoke a Bearer token."""
    revoke_token(token)
    return {"message": "Token revoked successfully"}


@router.delete("/auth/token", tags=["Authentication"])
def revoke_auth_token_delete(request: Request, username: str = Depends(get_auth_user)) -> Dict[str, Any]:
    """Revoke the current Bearer token."""
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:]
        if token.startswith(auth.APP_TOKEN_PREFIX):
            # An app's token signs the app out, as POST /auth/app/revoke does
            from server import app_tokens
            app_tokens.revoke(token, request=request)
        else:
            revoke_token(token)
        return {"message": "Token revoked successfully"}
    return {"message": "No token to revoke"}


@router.post("/auth/logout", tags=["Authentication"])
def logout(request: Request, request_raw: bytes = Depends(raw_body)) -> JSONResponse:
    """Logout endpoint - clears session, revokes token, invalidates basic auth."""
    import base64

    username = None
    password = None

    # Clear encrypted session (covers both OAuth and basic-auth sessions)
    try:
        session_user = request.session.get("user", {})
        username = username or session_user.get("user_id")
        request.session.clear()
    except Exception:
        pass

    auth_header = request.headers.get("Authorization", "")
    app_token = auth_header.startswith("Bearer " + auth.APP_TOKEN_PREFIX)
    if app_token:
        # An app signs out: its tokens, never the built-in account's sign-in
        from server import app_tokens
        token = auth_header[7:]
        username = username or app_tokens.user_of_access(token)
        logger.debug("Logout: signing an app out")
        app_tokens.revoke(token, request=request)
    elif auth_header.startswith("Bearer "):
        token = auth_header[7:]
        logger.debug("Logout: revoking bearer token")
        revoke_token(token)
    elif auth_header.startswith("Basic "):
        try:
            encoded_credentials = auth_header[6:]
            decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
            u, p = decoded_credentials.split(":", 1)
            if credentials_match(u, p):
                logger.debug("Logout: logging out basic auth for %s", u)
                logout_basic_auth(u, p)
                username = username or u
                password = p
        except Exception as e:
            logger.debug("Logout: error parsing basic auth: %s", e)

    cookies = request.cookies
    token = cookies.get("auth_token")
    if token:
        logger.debug("Logout: revoking cookie token")
        revoke_token(token)

    try:
        body = json.loads(request_raw)
        if not username and "username" in body and "password" in body:
            u = body["username"]
            p = body["password"]
            if credentials_match(u, p):
                logger.debug("Logout: logging out basic auth from body for %s", u)
                logout_basic_auth(u, p)
                username = username or u
    except Exception:
        pass

    if not username and not app_token:
        if token or auth_header.startswith("Bearer "):
            logger.debug("Logout: fallback - marking configured credentials as logged out")
            logout_basic_auth(auth.AUTH_USERNAME, auth.AUTH_PASSWORD)

    try:
        from shared.utils.audit_service import log, ACTION_LOGOUT, RESOURCE_AUTH
        log(username or auth.AUTH_USERNAME, ACTION_LOGOUT, RESOURCE_AUTH, details={"method": "logout"}, request=request)
    except Exception as e:
        logger.debug("Audit log logout: %s", e)

    response = JSONResponse({"message": "Logged out successfully"})
    response.set_cookie("auth_token", "", max_age=0, path="/", httponly=False, samesite="lax")
    response.set_cookie("auth_token", "", max_age=0, path="/dashboard", httponly=False, samesite="lax")
    response.set_cookie("auth_username", "", max_age=0, path="/", httponly=False, samesite="lax")
    response.set_cookie("auth_password", "", max_age=0, path="/", httponly=False, samesite="lax")
    return response

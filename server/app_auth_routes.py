"""
Signing in from an app (#498, MATE Desktop 9.1): the routes of server/app_tokens.py.

    GET  /auth/app/authorize   the system browser opens it; sign-in, then Allow or Deny
    POST /auth/app/authorize   the person's answer: back to the app's loopback address
    POST /auth/app/token       a code or a refresh token for new tokens
    POST /auth/app/revoke      the app signs out

The authorize request is kept in the dashboard session while the person signs in with
the form or single sign-on, so it comes back whole: /login then returns to
/auth/app/authorize with nothing in its query. The answer form carries a nonce from the
same session, and only a signed-in session (not a token) can allow an app.
"""

import json
import logging
import secrets
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, quote, urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from server import app_tokens
from server.app_tokens import AppAuthError
from server.auth import _get_session_user
from server.request_body import raw_body
from shared.utils import audit_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication - Apps"])

templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))

AUTHORIZE_PATH = "/auth/app/authorize"
# The authorize request in the dashboard session, until the person answers it
SESSION_KEY = "app_authorize"
MAX_STATE = 500
# The headers of the consent page and its errors: not framed, not cached
PAGE_HEADERS = {"X-Frame-Options": "DENY", "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer"}


def _page(request: Request, status_code: int = 200, **context: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, "app_authorize.html", {"request": request, **context},
                                      status_code=status_code, headers=PAGE_HEADERS)


def _error_page(request: Request, message: str) -> HTMLResponse:
    """An error shown in the browser: a request whose redirect_uri is not checked is
    never sent anywhere."""
    return _page(request, status_code=400, error=message)


def _session(request: Request) -> Optional[Dict[str, Any]]:
    try:
        return request.session
    except AssertionError:  # no SessionMiddleware
        return None


def _back_to_app(pending: Dict[str, Any], **params: str) -> RedirectResponse:
    """A redirect to the app's loopback address with params and its state."""
    if pending.get("state"):
        params["state"] = pending["state"]
    uri = pending["redirect_uri"]
    separator = "&" if "?" in uri else "?"
    return RedirectResponse(uri + separator + urlencode(params), status_code=303, headers=PAGE_HEADERS)


def _checked_request(query: Dict[str, str]) -> Dict[str, Any]:
    """The authorize request's parameters, checked; ValueError names the first wrong one."""
    client_id = query.get("client_id", "")
    if not app_tokens.valid_client_id(client_id):
        raise ValueError("client_id must be lowercase letters, digits and hyphens")
    redirect_uri = query.get("redirect_uri", "")
    if not app_tokens.valid_redirect(redirect_uri):
        raise ValueError("redirect_uri must be http://127.0.0.1 or http://[::1] with a port")
    if query.get("response_type") != "code":
        raise ValueError("response_type must be code")
    if query.get("code_challenge_method") != "S256":
        raise ValueError("code_challenge_method must be S256")
    challenge = query.get("code_challenge", "")
    if not app_tokens.valid_challenge(challenge):
        raise ValueError("code_challenge must be the base64url SHA-256 of the verifier")
    state = query.get("state", "")
    if len(state) > MAX_STATE:
        raise ValueError(f"state must be at most {MAX_STATE} characters")
    return {"client_id": client_id, "redirect_uri": redirect_uri, "code_challenge": challenge,
            "state": state, "device_name": app_tokens.device_name_of(query.get("device_name"), client_id),
            "nonce": secrets.token_urlsafe(24)}


def _signed_in(request: Request) -> Optional[str]:
    """The person signed in to the dashboard session; never a token's holder."""
    return _get_session_user(request)


@router.get(AUTHORIZE_PATH, include_in_schema=False)
def authorize_page(request: Request):
    """Where an app sends the person: sign in, then allow or deny the app."""
    session = _session(request)
    if session is None:
        return _error_page(request, "Signing in from an app is not available on this server.")
    query = dict(request.query_params)
    if query:
        try:
            session[SESSION_KEY] = _checked_request(query)
        except ValueError as e:
            return _error_page(request, f"The app sent a request this server can't accept: {e}.")
    pending = session.get(SESSION_KEY)
    if not isinstance(pending, dict):
        return _error_page(request, "There is no app waiting to sign in. Start again from the app.")

    user_id = _signed_in(request)
    if not user_id:
        return RedirectResponse(f"/login?redirect={quote(AUTHORIZE_PATH, safe='')}", status_code=303,
                                headers=PAGE_HEADERS)
    from shared.utils.database_client import get_database_client
    db_session = get_database_client().get_session()
    try:
        allowed = app_tokens.user_allowed(db_session, user_id)
    finally:
        db_session.close()
    if not allowed:
        session.pop(SESSION_KEY, None)
        return _back_to_app(pending, error="access_denied",
                            error_description="The account is waiting to be let in")
    return _page(request, user_id=user_id, pending=pending)


@router.post(AUTHORIZE_PATH, include_in_schema=False)
def authorize_answer(request: Request, request_raw: bytes = Depends(raw_body)):
    """Allow: back to the app with a code. Deny: back with access_denied."""
    session = _session(request)
    pending = session.get(SESSION_KEY) if session is not None else None
    form = {k: v[0] for k, v in parse_qs(request_raw.decode("utf-8", "replace")).items()}
    if not isinstance(pending, dict) or not secrets.compare_digest(
            str(form.get("nonce", "")), str(pending.get("nonce", ""))):
        return _error_page(request, "This page has expired. Start again from the app.")
    session.pop(SESSION_KEY, None)
    user_id = _signed_in(request)
    if not user_id:
        return _error_page(request, "You are no longer signed in. Start again from the app.")
    if form.get("decision") != "allow":
        return _back_to_app(pending, error="access_denied")
    code = app_tokens.create_code(user_id, pending["client_id"], pending["device_name"],
                                  pending["redirect_uri"], pending["code_challenge"])
    return _back_to_app(pending, code=code)


def _oauth_error(error: str, description: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status_code,
                        headers={"Cache-Control": "no-store"})


def _params(request: Request, request_raw: bytes) -> Dict[str, Any]:
    """The body as a form (RFC 6749) or JSON."""
    if "application/json" in request.headers.get("content-type", ""):
        body = json.loads(request_raw or b"{}")
        if not isinstance(body, dict):
            raise ValueError("The body must be an object")
        return body
    return {k: v[0] for k, v in parse_qs(request_raw.decode("utf-8", "replace")).items()}


@router.post("/auth/app/token")
def app_token(request: Request, request_raw: bytes = Depends(raw_body)):
    """
    Tokens for an app. grant_type=authorization_code with code, redirect_uri, client_id
    and code_verifier; or grant_type=refresh_token with refresh_token and client_id.
    The answer: access_token, token_type, expires_in, refresh_token. A refresh token
    works once; the answer has the next one.
    """
    try:
        params = _params(request, request_raw)
    except ValueError:
        return _oauth_error("invalid_request", "The body must be a form or a JSON object")
    grant = params.get("grant_type")
    client_id = params.get("client_id", "")
    try:
        if grant == "authorization_code":
            granted = app_tokens.exchange_code(params.get("code", ""), client_id,
                                               params.get("redirect_uri", ""), params.get("code_verifier", ""))
            app_tokens.audit(granted["user_id"], audit_service.ACTION_APP_SIGN_IN, granted, request=request)
            answer = {k: granted[k] for k in ("access_token", "token_type", "expires_in", "refresh_token")}
        elif grant == "refresh_token":
            answer = app_tokens.refresh(params.get("refresh_token", ""), client_id)
        else:
            return _oauth_error("unsupported_grant_type", "grant_type must be authorization_code or refresh_token")
    except AppAuthError as e:
        return _oauth_error(e.error, e.description, 503 if e.error == "server_error" else 400)
    return JSONResponse(answer, headers={"Cache-Control": "no-store"})


@router.post("/auth/app/revoke")
def app_revoke(request: Request, request_raw: bytes = Depends(raw_body)):
    """The app signs out: token is its access or refresh token. Always 200 (RFC 7009)."""
    try:
        params = _params(request, request_raw)
    except ValueError:
        return _oauth_error("invalid_request", "The body must be a form or a JSON object")
    try:
        app_tokens.revoke(params.get("token"), request=request)
    except AppAuthError as e:
        return _oauth_error(e.error, e.description, 503)
    return JSONResponse({}, headers={"Cache-Control": "no-store"})

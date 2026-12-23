"""
Authentication dependencies for MATE auth server.

Provides FastAPI dependency functions for verifying credentials,
bearer tokens, and extracting authenticated users from requests.

Priority order for dashboard routes:
  1. Encrypted session cookie (OAuth users and basic-auth sessions)
  2. Bearer token in Authorization header: an app's access token (server/app_tokens.py),
     which is its person, or a token of POST /auth/token, which is the administrator
  3. HTTP Basic credentials in Authorization header
  4. auth_token cookie (legacy JS-set cookie)
"""

import logging
import base64
import secrets
from typing import Optional
from urllib.parse import quote
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials, HTTPBearer, HTTPAuthorizationCredentials

from shared.utils.auth_utils import (
    verify_token, is_basic_auth_logged_out,
)

logger = logging.getLogger(__name__)

security = HTTPBasic()
bearer_scheme = HTTPBearer()

AUTH_USERNAME: str = ""
AUTH_PASSWORD: str = ""


def credentials_match(username: str, password: str) -> bool:
    """Compare submitted credentials in constant time. An empty password never matches."""
    if not AUTH_PASSWORD or not password:
        return False
    return (
        secrets.compare_digest(str(username or ""), AUTH_USERNAME) and
        secrets.compare_digest(str(password or ""), AUTH_PASSWORD)
    )


def configure_auth(username: str, password: str) -> None:
    """Set the credentials used for authentication checks."""
    global AUTH_USERNAME, AUTH_PASSWORD
    AUTH_USERNAME = username
    AUTH_PASSWORD = password


def _get_session_user(request: Request) -> Optional[str]:
    """Return the user identifier stored in the encrypted session, or None."""
    try:
        user = request.session.get("user")
        if user:
            return user.get("user_id") or user.get("email") or user.get("display_name")
    except Exception:
        pass
    return None


# The prefix of an app's access token (server/app_tokens.ACCESS_PREFIX)
APP_TOKEN_PREFIX = "mate_at_"
_NOT_READ = object()


def _app_user(request: Request) -> Optional[str]:
    """The person whose app sent this request's Bearer access token, or None. Read from
    the database once a request: the authorization middleware, the route's dependency
    and the role check all ask."""
    headers = getattr(request, "headers", None)
    header = headers.get("Authorization", "") if headers is not None else ""
    if not header.startswith("Bearer " + APP_TOKEN_PREFIX):
        return None
    user = getattr(request.state, "app_user", _NOT_READ)
    if user is _NOT_READ:
        from server.app_tokens import AppAuthError, access_of
        try:
            access = access_of(header[7:].strip())
        except AppAuthError:
            access = None
        user, request.state.app_client = access if access else (None, None)
        request.state.app_user = user
    return user


def app_client(request: Request) -> Optional[str]:
    """The client id, such as mate-desktop, of the connected app whose access token
    this request carries, or None. Blocking, as _app_user is."""
    if not _app_user(request):
        return None
    return getattr(request.state, "app_client", None)


def _oauth_user_has_admin_role(user_id: str) -> bool:
    """Check if an OAuth user has the 'admin' role in the database."""
    try:
        from shared.utils.user_service import get_user_service
        user_service = get_user_service()
        roles = user_service.get_user_roles(user_id)
        return "admin" in roles
    except Exception:
        pass
    return False


def _is_session_oauth_user(request: Request) -> bool:
    """Return True if the current session is an OAuth/SSO user WITHOUT admin role.

    Returns False (i.e. treat as admin) when:
    - Not an OAuth session at all (basic-auth / bearer token session)
    - OAuth user whose email/user_id matches AUTH_USERNAME
    - OAuth user who has the 'admin' role in the database

    display_name is deliberately NOT accepted here: it is the provider profile
    name, which the account holder sets freely, so matching it against
    AUTH_USERNAME (default "admin") would hand admin to anyone who renames
    their Google/GitHub profile.  user_id and email are provider-verified.
    """
    try:
        user = request.session.get("user")
        if user and user.get("provider") in ("google", "github", "microsoft", "gitlab"):
            user_id = user.get("user_id", "")
            email = user.get("email", "")

            # Allow admin by AUTH_USERNAME match on a provider-verified identity
            if AUTH_USERNAME and (
                user_id == AUTH_USERNAME or
                email == AUTH_USERNAME
            ):
                return False  # treat as admin

            # Allow admin by DB role — check using the canonical user_id
            canonical_id = user_id or email
            if canonical_id and _oauth_user_has_admin_role(canonical_id):
                return False  # treat as admin

            return True  # regular SSO user
    except Exception:
        pass
    return False


def get_user_role(request: Request) -> str:
    """Return 'admin' for admin users, 'user' for regular SSO/OAuth users.

    Admin = Basic auth, Bearer token, OAuth with AUTH_USERNAME identity,
            or OAuth user who has the 'admin' role in the database.
    User  = OAuth user without admin role.

    An app's access token is its person: admin only for AUTH_USERNAME or a user
    with the admin role.
    """
    if _get_session_user(request) is None:
        app_user = _app_user(request)
        if app_user:
            from server.app_tokens import is_admin
            return "admin" if is_admin(app_user) else "user"
    if _is_session_oauth_user(request):
        return "user"
    return "admin"


def is_admin_user(request: Request) -> bool:
    """Convenience wrapper: True if the current user is an admin."""
    return get_user_role(request) == "admin"


def verify_credentials(credentials: HTTPBasicCredentials = Depends(security)) -> HTTPBasicCredentials:
    """Verify basic auth credentials.

    This does NOT check logged-out status because it is used for explicit
    login attempts.  Logged-out status only prevents automatic
    browser-sent credentials in get_auth_user / get_dashboard_auth_user.
    """
    if credentials_match(credentials.username, credentials.password):
        return credentials
    raise HTTPException(
        status_code=401,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Basic"},
    )


def verify_bearer_token(
        credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)) -> HTTPAuthorizationCredentials:
    """Verify bearer token."""
    if not verify_token(credentials.credentials):
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return credentials


def get_auth_user(request: Request) -> str:
    """Get authenticated user from session, Bearer token, or Basic auth.

    Used for ADK proxy routes and admin docs; triggers browser popup for Basic auth.
    """
    # 1. Encrypted session (OAuth or basic-auth session)
    session_user = _get_session_user(request)
    if session_user:
        return session_user

    auth_header = request.headers.get("Authorization", "")

    # 2. Bearer token: an app's, or the administrator's
    if auth_header.startswith("Bearer "):
        app_user = _app_user(request)
        if app_user:
            return app_user
        token = auth_header[7:]
        if verify_token(token):
            return AUTH_USERNAME
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 3. Basic auth
    if auth_header.startswith("Basic "):
        try:
            encoded_credentials = auth_header[6:]
            decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
            username, password = decoded_credentials.split(":", 1)

            if is_basic_auth_logged_out(username, password):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Session logged out. Please login again.",
                    headers={"WWW-Authenticate": 'Basic realm="MATE"'},
                )

            if credentials_match(username, password):
                return username
        except HTTPException:
            raise
        except Exception:
            pass

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": 'Basic realm="MATE"'},
        )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing authentication credentials",
        headers={"WWW-Authenticate": 'Basic realm="MATE"'},
    )


def get_dashboard_auth_user(request: Request) -> Optional[str]:
    """Get authenticated user for dashboard routes without triggering browser popup.

    Returns a display name / identifier if authenticated, or None if not.
    Checks (in order): encrypted session → Bearer token → Basic auth header → auth_token cookie.
    """
    # 1. Encrypted session (OAuth or basic-auth session)
    session_user = _get_session_user(request)
    if session_user:
        return session_user

    auth_header = request.headers.get("Authorization", "")

    # 2. Bearer token: an app's, or the administrator's
    if auth_header.startswith("Bearer "):
        app_user = _app_user(request)
        if app_user:
            return app_user
        token = auth_header[7:]
        if verify_token(token):
            return AUTH_USERNAME
        logger.debug("Dashboard auth: bearer token invalid")
        return None

    # 3. Basic auth header
    if auth_header.startswith("Basic "):
        try:
            encoded_credentials = auth_header[6:]
            decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
            username, password = decoded_credentials.split(":", 1)

            if is_basic_auth_logged_out(username, password):
                logger.debug("Dashboard auth: basic auth logged out for %s", username)
                return None

            if credentials_match(username, password):
                return username
        except Exception:
            pass

    # 4. Legacy auth_token cookie (JS-set after basic auth login)
    token = request.cookies.get("auth_token")
    if token:
        if verify_token(token):
            return AUTH_USERNAME
        logger.debug("Dashboard auth: cookie token invalid")

    return None


def require_dashboard_auth(request: Request) -> str:
    """Require authentication for dashboard routes.

    Redirects to login page if not authenticated.
    """
    username = get_dashboard_auth_user(request)
    if username is None:
        redirect_url = str(request.url.path)
        if request.url.query:
            redirect_url += "?" + request.url.query
        encoded_redirect = quote(redirect_url, safe="")
        raise HTTPException(
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Location": f"/login?redirect={encoded_redirect}"},
        )
    return username

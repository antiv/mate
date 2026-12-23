import os
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, Optional
from fastapi import Request, HTTPException, Depends, status

from shared.utils.database_client import get_database_client
from shared.utils.models import PersonalAccessToken, User
from shared.utils.auth_utils import verify_token
from shared.utils.client_apps import KEY_PREFIX, AppCaller, anonymous_user, app_of_key
# The credentials are read from server.auth when used: configure_auth() sets them at
# startup, possibly after this module was imported, and a copy taken here would stay empty
from server import auth
from server.auth import is_basic_auth_logged_out

logger = logging.getLogger(__name__)

# Default roles allowed to access the OpenAI API endpoints
DEFAULT_ALLOWED_ROLES = {"admin", "developer"}

def get_allowed_roles() -> set:
    """Retrieve allowed roles from environment variables or use default."""
    env_roles = os.getenv("ALLOWED_API_ROLES")
    if env_roles:
        return {r.strip().lower() for r in env_roles.split(",") if r.strip()}
    return DEFAULT_ALLOWED_ROLES

def roles_allow_api(user_id: str, roles: list) -> bool:
    """True if a user with these roles may use the API: an admin, or a role in ALLOWED_API_ROLES."""
    if user_id == auth.AUTH_USERNAME or "admin" in roles:
        return True
    return any(role in roles for role in get_allowed_roles())


def api_roles(user: User, workspace_id: Optional[int]) -> list:
    """The roles ALLOWED_API_ROLES is matched against: the user's platform roles and
    their agent roles in the workspace (shared/utils/workspaces.py)."""
    from shared.utils.workspaces import agent_roles_in
    session = get_database_client().get_session()
    if not session:
        return user.get_roles()
    try:
        return user.get_roles() + agent_roles_in(session, workspace_id, user.user_id)
    finally:
        session.close()


def dashboard_user_may_hold_token(request: Request) -> bool:
    """True if the signed-in dashboard user may create personal access tokens.

    The same rule get_pat_user applies when a token is used, so a user is not
    offered a token the API would refuse.
    """
    from server.auth import get_dashboard_auth_user, is_admin_user
    from server.request_context import context_for
    from shared.utils.user_service import get_user_service

    user_id = get_dashboard_auth_user(request)
    if not user_id:
        return False
    if is_admin_user(request):
        return True
    try:
        user = get_user_service().get_user_by_id(user_id)
        if user is None:
            return False
        workspace_id = context_for(request, user_id).workspace_id
        return roles_allow_api(user_id, api_roles(user, workspace_id))
    except Exception as exc:  # no workspace to open, or the database failed
        logger.warning("Could not read the roles of %s: %s", user_id, exc)
        return False


def verify_pat_hash(token: str) -> str:
    """Compute the SHA-256 hash of a token string."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def is_platform_admin(user: User) -> bool:
    """True for the built-in account and anyone with the admin role."""
    return user.user_id == auth.AUTH_USERNAME or "admin" in user.get_roles()


def _workspace_of_caller(request: Request, user: User, token_workspace_id: Optional[int]) -> int:
    """A token's own workspace, while its owner may still use it; else the workspace
    the request names or the caller's default (server/request_context.py)."""
    from server.request_context import resolve_workspace
    from shared.utils.workspaces import member_role, workspace_is_open

    platform_admin = is_platform_admin(user)
    if token_workspace_id is None:
        return resolve_workspace(request, user.user_id, platform_admin)[0]
    session = get_database_client().get_session()
    try:
        # Closed as the dashboard is, for a platform administrator's token too
        if not workspace_is_open(session, token_workspace_id):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="The token's workspace is closed")
        if not platform_admin and member_role(session, token_workspace_id, user.user_id) is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                detail="The token's owner is no longer a member of its workspace")
    finally:
        session.close()
    return token_workspace_id


# A client that keeps sending an expired token is counted at most this often
REFUSAL_RECORD_SECONDS = 60


def _record_refusal(session, token_id: int) -> None:
    """Note that an expired token was used: its last_refused_at, and one more in
    refused_count unless one was counted in the last REFUSAL_RECORD_SECONDS, so a client
    retrying in a loop writes once a minute. For the token_refused alert condition."""
    from sqlalchemy import or_
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        session.query(PersonalAccessToken).filter(
            PersonalAccessToken.id == token_id,
            or_(PersonalAccessToken.last_refused_at.is_(None),
                PersonalAccessToken.last_refused_at < now - timedelta(seconds=REFUSAL_RECORD_SECONDS)),
        ).update({PersonalAccessToken.last_refused_at: now,
                  PersonalAccessToken.refused_count: PersonalAccessToken.refused_count + 1},
                 synchronize_session=False)
        session.commit()
    except Exception as e:
        session.rollback()
        logger.warning("Could not record the refusal of expired token %s: %s", token_id, e)


# A plain function, as are the routes and dependencies that query the database: FastAPI
# runs it in its thread pool, so the lookups don't hold the event loop that every other
# request, an agent's reply streaming to a client included, waits on.
def get_pat_user(request: Request) -> User:
    """
    FastAPI dependency to authenticate requests using:
    1. Personal Access Token (PAT) or an app's access token in Authorization Bearer header
    2. Session tokens for local dashboard/widget requests
    3. Basic auth for admin/testing
    
    Verifies that the user has the required roles (e.g. admin or developer), and
    records the request's workspace for pat_workspace(): a token's own, else the
    one X-MATE-Workspace names or the caller's default.
    """
    auth_header = request.headers.get("Authorization", "")
    db = get_database_client()
    session = db.get_session()
    
    if not session:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection failed"
        )
        
    try:
        user_record = None
        token_workspace_id = None
        
        # 1. Bearer Token Authentication
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
            
            # An app's access token (server/app_tokens.py): its person, in the workspace
            # the request names, as on the dashboard
            if token.startswith(auth.APP_TOKEN_PREFIX):
                app_user = auth._app_user(request)
                if not app_user:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid or expired app token",
                        headers={"WWW-Authenticate": "Bearer"}
                    )
                user_record = session.query(User).filter_by(user_id=app_user).first()
                if not user_record:  # the built-in account, with no row yet
                    user_record = User(user_id=app_user, roles='["admin"]')
            # Check if it's an in-memory session token (for dashboard UI calls)
            elif verify_token(token):
                # Return a virtual admin user or lookup auth.AUTH_USERNAME in DB
                user_record = session.query(User).filter_by(user_id=auth.AUTH_USERNAME).first()
                if not user_record:
                    # Create a temporary virtual user object if admin doesn't exist in DB yet
                    user_record = User(user_id=auth.AUTH_USERNAME, roles='["admin"]')
            else:
                # Treat as Personal Access Token (PAT)
                token_hash = verify_pat_hash(token)
                token_record = session.query(PersonalAccessToken).filter_by(token_hash=token_hash).first()
                
                if token_record:
                    # Check expiration
                    if token_record.expires_at and token_record.expires_at.replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
                        _record_refusal(session, token_record.id)
                        raise HTTPException(
                            status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Personal Access Token has expired",
                            headers={"WWW-Authenticate": "Bearer"}
                        )
                    
                    # Update last_used_at
                    token_record.last_used_at = datetime.now(timezone.utc)
                    session.commit()
                    
                    user_record = token_record.user
                    token_workspace_id = token_record.workspace_id
                    logger.debug("Successfully authenticated PAT for user: %s", user_record.user_id)
                else:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Invalid Personal Access Token",
                        headers={"WWW-Authenticate": "Bearer"}
                    )
                    
        # 2. Basic Auth Authentication (e.g. local scripts or testing)
        elif auth_header.startswith("Basic "):
            import base64
            try:
                encoded_credentials = auth_header[6:]
                decoded_credentials = base64.b64decode(encoded_credentials).decode("utf-8")
                username, password = decoded_credentials.split(":", 1)
                
                if is_basic_auth_logged_out(username, password):
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session logged out. Please login again.",
                        headers={"WWW-Authenticate": 'Basic realm="MATE"'}
                    )
                    
                if username == auth.AUTH_USERNAME and password == auth.AUTH_PASSWORD:
                    # Authenticated as main admin
                    user_record = session.query(User).filter_by(user_id=auth.AUTH_USERNAME).first()
                    if not user_record:
                        user_record = User(user_id=auth.AUTH_USERNAME, roles='["admin"]')
            except Exception:
                pass
                
        # 3. Fallback to encrypted cookie session (e.g. if accessing through dashboard page)
        else:
            try:
                session_data = request.session.get("user")
                if session_data:
                    user_id = session_data.get("user_id") or session_data.get("email")
                    if user_id:
                        user_record = session.query(User).filter_by(user_id=user_id).first()
            except Exception:
                pass

        # If no user authenticated, throw 401
        if not user_record:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid authentication credentials",
                headers={"WWW-Authenticate": 'Bearer, Basic realm="MATE"'}
            )
            
        request.state.workspace_id = _workspace_of_caller(request, user_record, token_workspace_id)

        # 4. Role Authorization Check, on the agent roles of the request's workspace
        roles = api_roles(user_record, request.state.workspace_id)
        if not roles_allow_api(user_record.user_id, roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"User roles {roles} are not authorized to use the API (allowed: {list(get_allowed_roles())})"
            )
        return user_record
        
    finally:
        session.close()


def pat_workspace(request: Request, user: User = Depends(get_pat_user)) -> int:
    """FastAPI dependency: the workspace of a request get_pat_user authenticated."""
    return request.state.workspace_id


class ApiCaller(NamedTuple):
    """Who calls /v1: a person, or a client app (app set), whose user_id is that of its
    users with no name (shared/utils/client_apps.py)."""
    user_id: str
    workspace_id: int
    app: Optional[AppCaller] = None


def get_api_caller(request: Request) -> ApiCaller:
    """FastAPI dependency of the /v1 routes, the only ones that take a client app's key.
    Anything else in the Authorization header is get_pat_user's."""
    auth_header = request.headers.get("Authorization", "")
    key = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
    if not key.startswith(KEY_PREFIX):
        user = get_pat_user(request)
        return ApiCaller(user.user_id, pat_workspace(request, user))
    try:
        app = app_of_key(key)
    except RuntimeError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database connection failed")
    if app is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked app key",
                            headers={"WWW-Authenticate": "Bearer"})
    return ApiCaller(anonymous_user(app.app_id), app.workspace_id, app)

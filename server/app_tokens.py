"""
Signing in from an app (#498, 9.1).

OAuth 2.0 for a native app (RFC 8252): the app opens the system browser at
/auth/app/authorize, the person signs in as they do on the dashboard and allows the app,
and the browser goes to the app's loopback address with a code. The app exchanges the
code, with the PKCE verifier (RFC 7636, S256 only), for an access token and a refresh
token (server/app_auth_routes.py).

The tokens are the person's: a request with the access token is the person, with the
roles they have at that moment, in the workspace X-MATE-Workspace names (as on the
dashboard). Not an administrator's token as POST /auth/token's, nor bound to one
workspace as a personal access token.

- Only SHA-256 hashes are stored. A code lives CODE_SECONDS and is used once; an access
  token ACCESS_SECONDS; a refresh token REFRESH_DAYS.
- A refresh replaces both tokens. A refresh token that was already replaced, used again,
  signs the app out: one of the two holders is not the app.
- A token is refused while its person has no user row (the built-in account aside) or
  is pending, and deleting the user deletes their tokens.
- Signing out (POST /auth/app/revoke, or Connected apps in the user menu) deletes the
  row.
"""

import base64
import hashlib
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from server import auth
from shared.utils import audit_service
from shared.utils.database_client import get_database_client
from shared.utils.models import AppAuthorizationCode, AppToken, User

logger = logging.getLogger(__name__)

ACCESS_PREFIX = "mate_at_"
REFRESH_PREFIX = "mate_rt_"
CODE_SECONDS = 120
ACCESS_SECONDS = 3600
REFRESH_DAYS = 30
# The refresh token just replaced, used again within this, is the same app refreshing
# twice at once: refused, but the app stays signed in
REUSE_GRACE_SECONDS = 10
# last_used_at is written at most this often per app
LAST_USED_SECONDS = 60

MAX_DEVICE_NAME = 100
MAX_REDIRECT_URI = 255
_CLIENT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# A private-use scheme is a reverse domain name (RFC 8252 7.1), such as com.example.app
_SCHEME = re.compile(r"[a-z][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+")
# None unless APP_REDIRECT_SCHEMES names them: any app on a phone may claim a scheme, so a
# server allows one only when its admin wants that app. MATE Workroom's phone apps use
# rs.antonijevic.mate.desktop (antiv/mate_workroom#5).
DEFAULT_REDIRECT_SCHEMES = ""
# RFC 7636 4.1: 43-128 unreserved characters
_VERIFIER = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
# A S256 challenge: base64url of 32 bytes, no padding
_CHALLENGE = re.compile(r"[A-Za-z0-9\-_]{43}")


class AppAuthError(Exception):
    """An OAuth error (RFC 6749 5.2): the code and a description safe to show."""

    def __init__(self, error: str, description: str) -> None:
        super().__init__(description)
        self.error = error
        self.description = description


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> datetime:
    """Naive UTC, as the columns hold it."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _session() -> Session:
    db = get_database_client()
    session = db.get_session() if db else None
    if not session:
        raise AppAuthError("server_error", "Database unavailable")
    return session


def _listed(name: str, default: str = "") -> List[str]:
    return [v.strip() for v in os.getenv(name, default).split(",") if v.strip()]


def redirect_schemes() -> List[str]:
    """The private-use schemes a phone app may be sent back on (APP_REDIRECT_SCHEMES),
    each a reverse domain name; others in the setting are ignored."""
    return [s.lower() for s in _listed("APP_REDIRECT_SCHEMES", DEFAULT_REDIRECT_SCHEMES)
            if _SCHEME.fullmatch(s.lower())]


def redirect_urls() -> List[str]:
    """The https addresses an app claims (APP_REDIRECT_URLS): a redirect must be one of
    them, or under one that ends in /."""
    return [u for u in _listed("APP_REDIRECT_URLS") if u.startswith("https://")]


def valid_redirect(uri: str) -> bool:
    """Where an app may be sent back to, with no user info or fragment:

    - a loopback address (RFC 8252 7.3), for a desktop app: http to 127.0.0.1 or [::1] on
      a port. Not "localhost", which a hosts file can point elsewhere;
    - a private-use scheme of APP_REDIRECT_SCHEMES (7.1), for a phone app, as
      com.example.app:/callback;
    - a claimed https address of APP_REDIRECT_URLS (7.2), for a phone app's App Link
      or Universal Link."""
    if not isinstance(uri, str) or len(uri) > MAX_REDIRECT_URI or "#" in uri:
        return False
    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    if "@" in parts.netloc or parts.fragment:
        return False
    if parts.scheme == "http":
        return parts.hostname in ("127.0.0.1", "::1") and port is not None
    if parts.scheme in redirect_schemes():
        # The app's own scheme names no host: com.example.app:/callback
        return not parts.netloc and uri[len(parts.scheme) + 1:].startswith("/")
    if parts.scheme == "https":
        return any(uri == url or (url.endswith("/") and uri.startswith(url)) for url in redirect_urls())
    return False


def valid_client_id(client_id: str) -> bool:
    """The app's name for itself, such as mate-desktop: lowercase letters, digits, hyphens."""
    return isinstance(client_id, str) and bool(_CLIENT_ID.fullmatch(client_id))


def valid_challenge(challenge: str) -> bool:
    return isinstance(challenge, str) and bool(_CHALLENGE.fullmatch(challenge))


def device_name_of(value: Any, client_id: str) -> str:
    """The device as the app names it, for Connected apps: printable, at most
    MAX_DEVICE_NAME characters; the client id when it gives none."""
    text = "".join(c for c in str(value or "") if c.isprintable()).strip()
    return text[:MAX_DEVICE_NAME] or client_id


def user_allowed(session: Session, user_id: str) -> bool:
    """True while the person may use the installation: the built-in account, or a user
    with a row who is not pending (shared/utils/signup_notify.py)."""
    from shared.utils.signup_notify import PENDING
    if auth.AUTH_USERNAME and user_id == auth.AUTH_USERNAME:
        return True
    user = session.query(User).filter_by(user_id=user_id).first()
    return user is not None and PENDING not in user.get_roles()


def is_admin(user_id: str) -> bool:
    """The built-in account or a user with the admin role: a platform administrator."""
    if auth.AUTH_USERNAME and user_id == auth.AUTH_USERNAME:
        return True
    from shared.utils.user_service import get_user_service
    try:
        return "admin" in get_user_service().get_user_roles(user_id)
    except Exception as e:
        logger.warning("Could not read the roles of %s: %s", user_id, e)
        return False


def create_code(user_id: str, client_id: str, device_name: str, redirect_uri: str,
                code_challenge: str) -> str:
    """A new authorization code for the person, after they allowed the app."""
    code = secrets.token_urlsafe(32)
    now = _now()
    session = _session()
    try:
        # Codes nobody exchanged
        session.query(AppAuthorizationCode).filter(AppAuthorizationCode.expires_at < now).delete(
            synchronize_session=False)
        session.add(AppAuthorizationCode(
            code_hash=_hash(code), user_id=user_id, client_id=client_id, device_name=device_name,
            redirect_uri=redirect_uri, code_challenge=code_challenge, created_at=now,
            expires_at=now + timedelta(seconds=CODE_SECONDS)))
        session.commit()
        return code
    finally:
        session.close()


def _new_tokens(now: datetime, family: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Fresh tokens: the token endpoint's answer, and the row's columns for them. The
    refresh token is mate_rt_<family>.<secret>: family is the sign-in's, and is the same
    in every refresh token it is given."""
    access = ACCESS_PREFIX + secrets.token_urlsafe(32)
    refresh_token = f"{REFRESH_PREFIX}{family}.{secrets.token_urlsafe(32)}"
    columns = {"access_hash": _hash(access), "access_expires_at": now + timedelta(seconds=ACCESS_SECONDS),
               "refresh_hash": _hash(refresh_token), "refresh_expires_at": now + timedelta(days=REFRESH_DAYS)}
    return ({"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS,
             "refresh_token": refresh_token}, columns)


def exchange_code(code: str, client_id: str, redirect_uri: str, code_verifier: str) -> Dict[str, Any]:
    """The tokens for a code, once: the code must be unexpired, for this client and
    redirect_uri, and the verifier's S256 must be its challenge. The answer also names
    user_id, device_name and app_id, which the route audits and does not return."""
    if not isinstance(code, str) or not code:
        raise AppAuthError("invalid_request", "code is required")
    now = _now()
    session = _session()
    try:
        row = session.query(AppAuthorizationCode).filter_by(code_hash=_hash(code)).first()
        if row is None:
            raise AppAuthError("invalid_grant", "The code is not valid")
        granted = {"user_id": row.user_id, "client_id": row.client_id, "device_name": row.device_name}
        expired = _naive(row.expires_at) < now
        matches = row.client_id == client_id and row.redirect_uri == redirect_uri
        expected = row.code_challenge
        # Used once: of two exchanges of one code, only the one that deletes it goes on
        if session.query(AppAuthorizationCode).filter_by(id=row.id).delete(synchronize_session=False) != 1:
            session.rollback()
            raise AppAuthError("invalid_grant", "The code is not valid")
        session.commit()
        # A wrong verifier, too, has used the code up
        if not isinstance(code_verifier, str) or not _VERIFIER.fullmatch(code_verifier):
            raise AppAuthError("invalid_grant", "code_verifier must be 43-128 unreserved characters")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode("ascii")).digest()) \
            .rstrip(b"=").decode("ascii")
        if expired or not matches or not secrets.compare_digest(challenge, expected):
            raise AppAuthError("invalid_grant", "The code is not valid")
        if not user_allowed(session, granted["user_id"]):
            raise AppAuthError("invalid_grant", "The user may not sign in")
        # Apps whose refresh token expired
        session.query(AppToken).filter(AppToken.refresh_expires_at < now).delete(synchronize_session=False)
        family = secrets.token_urlsafe(16)
        answer, columns = _new_tokens(now, family)
        token = AppToken(**granted, **columns, refresh_family=family, created_at=now, last_used_at=now)
        session.add(token)
        session.commit()
        return {**answer, **granted, "app_id": token.id}
    finally:
        session.close()


def _family_of(refresh_token: Any) -> Optional[str]:
    """The sign-in a refresh token names, or None for one that isn't a refresh token."""
    if not isinstance(refresh_token, str) or not refresh_token.startswith(REFRESH_PREFIX):
        return None
    family, dot, secret = refresh_token[len(REFRESH_PREFIX):].partition(".")
    return family if family and dot and secret else None


def refresh(refresh_token: str, client_id: str) -> Dict[str, Any]:
    """
    New tokens for a refresh token, which stops working. Any refresh token the sign-in
    was given before, used again, deletes the app's row: the app signs in again, and so
    does whoever had a copy of one. Only the one just replaced, within REUSE_GRACE_SECONDS,
    is refused without that: the same app refreshing twice at once.
    """
    family = _family_of(refresh_token)
    if family is None:
        raise AppAuthError("invalid_grant", "The refresh token is not valid")
    hashed = _hash(refresh_token)
    now = _now()
    session = _session()
    try:
        row = session.query(AppToken).filter_by(refresh_family=family).first()
        if row is None:
            raise AppAuthError("invalid_grant", "The refresh token is not valid")
        if not secrets.compare_digest(hashed, row.refresh_hash):
            just_replaced = (row.previous_refresh_hash is not None
                             and secrets.compare_digest(hashed, row.previous_refresh_hash)
                             and row.refreshed_at is not None
                             and _naive(row.refreshed_at) > now - timedelta(seconds=REUSE_GRACE_SECONDS))
            if not just_replaced:
                app = _described(row)
                logger.warning("A replaced refresh token of app %s (%s) was used again: signed out",
                               app["app_id"], app["user_id"])
                session.delete(row)
                session.commit()
                audit(app["user_id"], audit_service.ACTION_APP_REVOKE, app, {"reason": "refresh token reused"})
            raise AppAuthError("invalid_grant", "The refresh token is not valid")
        if _naive(row.refresh_expires_at) < now or row.client_id != client_id:
            raise AppAuthError("invalid_grant", "The refresh token is not valid")
        if not user_allowed(session, row.user_id):
            raise AppAuthError("invalid_grant", "The user may not sign in")
        tokens, columns = _new_tokens(now, family)
        # Only if no other refresh replaced it meanwhile
        changed = session.query(AppToken).filter_by(id=row.id, refresh_hash=hashed).update(
            {**columns, "previous_refresh_hash": hashed, "refreshed_at": now, "last_used_at": now},
            synchronize_session=False)
        if changed != 1:
            session.rollback()
            raise AppAuthError("invalid_grant", "The refresh token is not valid")
        session.commit()
        return tokens
    finally:
        session.close()


def user_of_access(token: str) -> Optional[str]:
    """The person an unexpired access token is for, while they may sign in; else None."""
    access = access_of(token)
    return access[0] if access else None


def access_of(token: str) -> Optional[Tuple[str, str]]:
    """The person and the app's client id of an unexpired access token, while the person
    may sign in; else None."""
    if not isinstance(token, str) or not token.startswith(ACCESS_PREFIX):
        return None
    now = _now()
    session = _session()
    try:
        row = session.query(AppToken).filter_by(access_hash=_hash(token)).first()
        if row is None or _naive(row.access_expires_at) < now or not user_allowed(session, row.user_id):
            return None
        if row.last_used_at is None or _naive(row.last_used_at) < now - timedelta(seconds=LAST_USED_SECONDS):
            row.last_used_at = now
            session.commit()
        return row.user_id, row.client_id
    finally:
        session.close()


def revoke(token: str, request: Any = None) -> None:
    """Signs the app out by either of its tokens (RFC 7009): its row is deleted. A token
    that is not one is no error."""
    if not isinstance(token, str):
        return
    hashed = _hash(token)
    session = _session()
    try:
        column = AppToken.access_hash if token.startswith(ACCESS_PREFIX) else AppToken.refresh_hash
        row = session.query(AppToken).filter(column == hashed).first()
        if row is not None:
            app = _described(row)
            session.delete(row)
            session.commit()
            audit(app["user_id"], audit_service.ACTION_APP_REVOKE, app, request=request)
    finally:
        session.close()


def apps_of(user_id: str) -> List[Dict[str, Any]]:
    """The person's signed-in apps, last used first, for Connected apps."""
    session = _session()
    try:
        rows = session.query(AppToken).filter_by(user_id=user_id).order_by(
            AppToken.last_used_at.desc(), AppToken.id.desc()).all()
        return [row.to_dict() for row in rows]
    finally:
        session.close()


def sign_out(user_id: str, app_id: int, request: Any = None) -> bool:
    """Signs one of the person's apps out from Connected apps; False when they have no
    app of that id."""
    session = _session()
    try:
        row = session.query(AppToken).filter_by(id=app_id, user_id=user_id).first()
        if row is None:
            return False
        app = _described(row)
        session.delete(row)
        session.commit()
        audit(user_id, audit_service.ACTION_APP_REVOKE, app, {"by": "connected apps"}, request=request)
        return True
    finally:
        session.close()


def delete_for_user(session: Session, user_id: str) -> None:
    """The person's apps and codes, when the user is deleted; committed by the caller."""
    session.query(AppToken).filter_by(user_id=user_id).delete(synchronize_session=False)
    session.query(AppAuthorizationCode).filter_by(user_id=user_id).delete(synchronize_session=False)


def _described(row: AppToken) -> Dict[str, Any]:
    return {"app_id": row.id, "user_id": row.user_id, "client_id": row.client_id,
            "device_name": row.device_name}


def audit(actor: str, action: str, app: Dict[str, Any], details: Optional[Dict[str, Any]] = None,
          request: Any = None) -> None:
    """An app's sign-in or sign-out in the audit log: whose, which app and device."""
    audit_service.log(actor, action, audit_service.RESOURCE_APP, resource_id=str(app["app_id"]),
                      details={"user_id": app["user_id"], "client_id": app["client_id"],
                               "device_name": app["device_name"], **(details or {})},
                      request=request)

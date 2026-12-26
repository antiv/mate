"""
Accounts people connect to an agent's MCP servers (#672, part 1;
documents/design/tools-as-the-user.md): where the MCP SDK's OAuthApp keeps their tokens.

A connection belongs to a person, a root agent and a server's exact address:

    app.auth(server_url, user_id=person, account=account_of(agent_config_id))

The key holds the agent's row id, so a renamed agent keeps its connections, and a new agent
under an old name has none.

Everything is one table, account_connections. The value is encrypted with MATE_SECRET_KEY,
and without a key nothing is stored: other secrets fall back to plain text, a person's
account doesn't. Encrypting a value twice gives two texts, so a write can't name the value
it replaces in SQL: it names the row's revision, which is new with every write.
"""

import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from mcp.client.oauth import StoreKey
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import AccountConnection
from .secret_box import ENV_VAR, key_configured

logger = logging.getLogger(__name__)

TOKENS = "tokens"
_ACCOUNT = re.compile(r"agent-(\d+)")


class ConnectionsUnavailable(RuntimeError):
    """Accounts can't be connected on this installation."""


def account_of(agent_config_id: int) -> str:
    """The SDK's account label for a root agent: its agents_config row."""
    return f"agent-{agent_config_id}"


def agent_of(account: Optional[str]) -> int:
    """The agent of an account label."""
    match = _ACCOUNT.fullmatch(account or "")
    if match is None:
        raise ValueError("A connection needs its agent: pass account=account_of(agent_config_id)")
    return int(match.group(1))


def _session() -> Session:
    from .database_client import get_database_client
    session = get_database_client().get_session()
    if session is None:
        raise ConnectionsUnavailable("The database isn't available")
    return session


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _owner(session: Session, key: StoreKey) -> Dict[str, Any]:
    """The columns that say whose a value is. Nothing for a sign-in in progress."""
    if key.context is None:
        return {}
    from .workspaces import config_workspace
    agent_config_id = agent_of(key.context.account)
    workspace_id = config_workspace(session, agent_config_id)
    if workspace_id is None:
        raise ConnectionsUnavailable("The agent of this connection no longer exists")
    return {"user_id": key.context.user_id, "workspace_id": workspace_id,
            "agent_config_id": agent_config_id, "server_url": key.context.server_url}


class DatabaseOAuthStore:
    """The SDK's OAuthStore on MATE's database, shared by every process of the installation."""

    async def get(self, key: StoreKey, /) -> Optional[str]:
        return await asyncio.to_thread(self._get, key)

    async def compare_and_set(self, key: StoreKey, expected: Optional[str], value: Optional[str],
                              ttl: Optional[int], /) -> bool:
        return await asyncio.to_thread(self._compare_and_set, key, expected, value, ttl)

    def _get(self, key: StoreKey) -> Optional[str]:
        with _session() as session:
            return self._current(self._row(session, key))

    @staticmethod
    def _row(session: Session, key: StoreKey) -> Any:
        return session.execute(select(
            AccountConnection.value, AccountConnection.revision, AccountConnection.expires_at,
        ).where(AccountConnection.store_key == str(key))).first()

    @staticmethod
    def _current(row: Any) -> Optional[str]:
        """The row's value. None when it has expired, or doesn't decrypt with this key."""
        if row is None or (row.expires_at is not None and row.expires_at <= _now()):
            return None
        return row.value

    def _compare_and_set(self, key: StoreKey, expected: Optional[str], value: Optional[str],
                         ttl: Optional[int]) -> bool:
        if value is not None and not key_configured():
            raise ConnectionsUnavailable(f"{ENV_VAR} isn't set, so no account can be connected")
        with _session() as session:
            row = self._row(session, key)
            if self._current(row) != expected:
                return False
            if value is None:
                done = session.execute(delete(AccountConnection).where(
                    AccountConnection.store_key == str(key),
                    AccountConnection.revision == row.revision)).rowcount == 1
                session.commit()
                return done
            written = {"value": value, "revision": uuid.uuid4().hex,
                       "expires_at": None if ttl is None else _now() + timedelta(seconds=ttl)}
            if row is not None:
                done = session.execute(update(AccountConnection).where(
                    AccountConnection.store_key == str(key),
                    AccountConnection.revision == row.revision).values(**written)).rowcount == 1
                session.commit()
                return done
            try:
                session.execute(insert(AccountConnection).values(
                    store_key=str(key), kind=key.kind, created_at=_now(), **_owner(session, key), **written))
                session.commit()
            except IntegrityError:
                session.rollback()  # another process wrote it first
                return False
        self._remove_expired()
        return True

    @staticmethod
    def _remove_expired() -> None:
        """Sign-ins nobody finished, and old registrations. Reading ignores them already."""
        try:
            with _session() as session:
                session.execute(delete(AccountConnection).where(AccountConnection.expires_at <= _now()))
                session.commit()
        except Exception as e:
            logger.warning("Expired sign-ins could not be removed: %s", type(e).__name__)

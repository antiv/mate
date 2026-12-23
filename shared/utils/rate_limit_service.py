"""
Rate limit and budget service.

Enforces per-user, per-agent, per-project and per-workspace limits:
- requests/min (in-memory)
- tokens/hour, tokens/day, tokens/month (from DB)
- US dollars per day and per month (from DB), each measured in its own scope:
  a user's budget against that user's spend, and so on. Calls without a price
  add nothing, unless the budget treats them as over budget (block_unpriced);
  when the spend cannot be read, a block budget refuses the request
- an agent's budgets can include its sub-agents (include_sub_agents)
- max_tokens_per_request (agent only, enforced at callback)
- a workspace's tokens per hour, day and month and its dollars per day and month
  count every agent of the workspace (scope "workspace", scope_id the workspace's
  id); requests per minute and max tokens per request don't apply to it
- a channel integration's requests per minute and tokens per hour, day and month
  (scope "integration", scope_id the integration's id, #587 2.4): what every person
  who writes to its bot or number does together, counted by the user ids its adapter
  gives them, so a public bot that gets spam stops at its own limit. Dollars, max
  tokens per request and sub-agents don't apply to it. Checked when a message comes
  in on the platform (shared/utils/channels.dispatch)
- a client app's (scope "app", scope_id the app's id, #649 1.2), the same limits as an
  integration's: what every user of the app does together, with any of its keys, so a
  misused key stops at the app's own limit. Checked on /v1 (server/openai_routes.py)

Actions: warn (log), throttle (delay), block (429).
"""

import asyncio
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Optional, Dict, Any, List, Tuple

from .database_client import get_database_client
from .models import DEFAULT_WORKSPACE_ID, RateLimitConfig, AgentConfig
from .token_usage_service import get_token_usage_service
from .workspaces import workspace_of_project

logger = logging.getLogger(__name__)

SCOPES = ("user", "agent", "project", "workspace", "integration", "app")
# The scopes that count everyone who comes through them together
GROUP_SCOPES = ("integration", "app")
# The limits a workspace budget can't have: both are per caller or per request
NOT_FOR_WORKSPACE = ("requests_per_minute", "max_tokens_per_request")
# Those an integration's or a client app's can't have: it counts requests and tokens only
NOT_FOR_INTEGRATION = ("max_tokens_per_request", "usd_per_day", "usd_per_month")


def enabled() -> bool:
    """Whether limits are checked (RATE_LIMIT_ENABLED)."""
    return os.getenv("RATE_LIMIT_ENABLED", "false").lower() in ("true", "1", "yes")


def integration_key(integration_id: Any) -> str:
    """The key an integration's requests per minute are counted under."""
    return f"integration:{integration_id}"


def app_key(app_id: Any) -> str:
    """The key a client app's requests per minute are counted under."""
    return f"app:{app_id}"

# In-memory: key -> deque of timestamps (sliding window for requests/min)
_request_timestamps: Dict[str, deque] = {}
_lock = asyncio.Lock()
_sync_lock = threading.Lock()


def _get_redis_client():
    """Optional Redis client for distributed rate limiting."""
    redis_url = os.getenv("REDIS_URL")
    if not redis_url:
        return None
    try:
        import redis.asyncio as redis
        return redis.from_url(redis_url)
    except ImportError:
        logger.debug("redis not installed, using in-memory rate limiting")
        return None


@dataclass
class RateLimitResult:
    allowed: bool
    action: str  # warn, throttle, block
    message: str
    retry_after_seconds: Optional[float] = None


@dataclass
class UsageSnapshot:
    requests_last_min: int
    tokens_last_hour: int
    tokens_last_day: int
    tokens_last_month: int
    tokens_this_request: Optional[int]
    usd_last_day: float = 0.0
    usd_last_month: float = 0.0
    unpriced_calls_day: int = 0
    unpriced_calls_month: int = 0


def _key_count_last_minute_sync(key: str) -> int:
    """Sync count of requests in the last 60s under one key."""
    with _sync_lock:
        timestamps = _request_timestamps.get(key)
        if not timestamps:
            return 0
        _cleanup_old_timestamps(timestamps, 60)
        return len(timestamps)


def _cleanup_old_timestamps(timestamps: deque, window_seconds: int):
    """Remove timestamps older than window."""
    cutoff = time.monotonic() - window_seconds
    while timestamps and timestamps[0] < cutoff:
        timestamps.popleft()


def _request_count_last_minute_sync(user_id: str, agent_name: Optional[str] = None) -> int:
    """Sync count of requests in last 60s for user (and optionally agent)."""
    count = 0
    prefix = f"user:{user_id}"
    match_key = f"{prefix}:agent:{agent_name}" if agent_name else None
    with _sync_lock:
        for key, ts in list(_request_timestamps.items()):
            if match_key and key == match_key:
                _cleanup_old_timestamps(ts, 60)
                count += len(ts)
            elif not match_key and (key == prefix or key.startswith(prefix + ":agent:")):
                _cleanup_old_timestamps(ts, 60)
                count += len(ts)
    return count


async def _request_count_last_minute(key: str) -> int:
    """Count requests in last 60 seconds (in-memory)."""
    async with _lock:
        if key not in _request_timestamps:
            return 0
        ts = _request_timestamps[key]
        _cleanup_old_timestamps(ts, 60)
        return len(ts)


async def _record_request(key: str):
    """Record a request for rate limiting."""
    async with _lock:
        if key not in _request_timestamps:
            _request_timestamps[key] = deque(maxlen=10000)
        _request_timestamps[key].append(time.monotonic())


def _get_config(session, scope: str, scope_id: str,
                workspace_id: int = DEFAULT_WORKSPACE_ID) -> Optional[RateLimitConfig]:
    """The workspace's config for the scope; a user has one in each workspace."""
    return session.query(RateLimitConfig).filter(
        RateLimitConfig.scope == scope,
        RateLimitConfig.scope_id == scope_id,
        RateLimitConfig.workspace_id == workspace_id,
    ).first()


# What upsert_config may set; the scope and the workspace stay as created
_CONFIG_FIELDS = {
    "requests_per_minute", "tokens_per_hour", "tokens_per_day", "tokens_per_month",
    "max_tokens_per_request", "usd_per_day", "usd_per_month", "block_unpriced",
    "include_sub_agents", "action_on_limit", "alert_webhook_url",
}


def _get_agent_project_id(session, agent_name: str) -> Optional[int]:
    """Get project_id for an agent."""
    agent = session.query(AgentConfig).filter(AgentConfig.name == agent_name).first()
    return agent.project_id if agent else None


class RateLimitService:
    """Service for rate limit checks and config."""

    def __init__(self):
        self.db_client = get_database_client()
        self.token_service = get_token_usage_service()
        self._redis = _get_redis_client()

    def _get_session(self):
        if not self.db_client or not self.db_client.is_connected():
            return None
        return self.db_client.get_session()

    def get_configs(self, scope: Optional[str] = None,
                    workspace_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get all rate limit configs, optionally filtered by scope and workspace."""
        session = self._get_session()
        if not session:
            return []
        try:
            q = session.query(RateLimitConfig)
            if workspace_id is not None:
                q = q.filter(RateLimitConfig.workspace_id == workspace_id)
            if scope:
                q = q.filter(RateLimitConfig.scope == scope)
            return [r.to_dict() for r in q.all()]
        finally:
            session.close()

    def get_config(self, scope: str, scope_id: str,
                   workspace_id: int = DEFAULT_WORKSPACE_ID) -> Optional[Dict[str, Any]]:
        """Get config for a scope/scope_id in the workspace."""
        session = self._get_session()
        if not session:
            return None
        try:
            cfg = _get_config(session, scope, scope_id, workspace_id)
            return cfg.to_dict() if cfg else None
        finally:
            session.close()

    def upsert_config(self, scope: str, scope_id: str,
                      workspace_id: int = DEFAULT_WORKSPACE_ID, **kwargs) -> Optional[Dict[str, Any]]:
        """Create or update the workspace's rate limit config."""
        session = self._get_session()
        if not session:
            return None
        try:
            alert_thresholds = kwargs.pop("alert_thresholds", None)
            kwargs = {k: v for k, v in kwargs.items() if k in _CONFIG_FIELDS}
            cfg = _get_config(session, scope, scope_id, workspace_id)
            if cfg:
                for k, v in kwargs.items():
                    setattr(cfg, k, v)
                if alert_thresholds is not None:
                    cfg.set_alert_thresholds(alert_thresholds)
            else:
                cfg = RateLimitConfig(scope=scope, scope_id=scope_id, workspace_id=workspace_id,
                                      **kwargs)
                if alert_thresholds is not None:
                    cfg.set_alert_thresholds(alert_thresholds)
                session.add(cfg)
            session.commit()
            session.refresh(cfg)
            return cfg.to_dict()
        except Exception as e:
            session.rollback()
            logger.error("Failed to upsert rate limit config: %s", e)
            return None
        finally:
            session.close()

    def delete_config(self, scope: str, scope_id: str,
                      workspace_id: int = DEFAULT_WORKSPACE_ID) -> bool:
        """Delete the workspace's rate limit config."""
        session = self._get_session()
        if not session:
            return False
        try:
            cfg = _get_config(session, scope, scope_id, workspace_id)
            if cfg:
                session.delete(cfg)
                session.commit()
                return True
            return False
        except Exception as e:
            session.rollback()
            logger.error("Failed to delete rate limit config: %s", e)
            return False
        finally:
            session.close()

    def get_usage_snapshot(
        self,
        user_id: Optional[str] = None,
        agent_name: Optional[str] = None,
        project_id: Optional[int] = None,
        tokens_this_request: Optional[int] = None,
        include_sub_agents: bool = False,
        workspace_id: Optional[int] = None,
    ) -> UsageSnapshot:
        """Get current usage for user/agent/project, for the Rate Limits page: the tokens of
        the last hour, day and 30 days of each scope given (the largest when more than
        one is), whichever limits the scope has; a user's in `workspace_id` only when it
        is given. check_request_limit counts what it enforces on its own."""
        now = datetime.now(timezone.utc)
        requests_last_min = _request_count_last_minute_sync(user_id or "", agent_name) if user_id else 0
        windows = (now - timedelta(hours=1), now - timedelta(days=1), now - timedelta(days=30))
        counted = []
        if user_id:
            counted.append([self.token_service.get_user_tokens_since(user_id, since, workspace_id)
                            for since in windows])
        if agent_name:
            counted.append([self.token_service.get_agent_tokens_since(
                agent_name, since, include_sub_agents=include_sub_agents) for since in windows])
        if project_id:
            counted.append([self.token_service.get_project_tokens_since(project_id, since)
                            for since in windows])
        tokens_last_hour, tokens_last_day, tokens_last_month = (
            [max(values) for values in zip(*counted)] if counted else [0, 0, 0])

        # Spend of the most specific scope asked for
        scope = (("project", str(project_id)) if project_id else
                 ("agent", agent_name) if agent_name else ("user", user_id) if user_id else None)
        spend_day = spend_month = None
        if scope:
            sub_agents = include_sub_agents and scope[0] == "agent"
            spend_day = self.token_service.get_spend_since(
                *scope, now - timedelta(days=1), include_sub_agents=sub_agents,
                workspace_id=workspace_id)
            spend_month = self.token_service.get_spend_since(
                *scope, now - timedelta(days=30), include_sub_agents=sub_agents,
                workspace_id=workspace_id)
        usd_last_day, unpriced_day = spend_day or (0.0, 0)
        usd_last_month, unpriced_month = spend_month or (0.0, 0)

        return UsageSnapshot(
            requests_last_min=requests_last_min,
            tokens_last_hour=tokens_last_hour,
            tokens_last_day=tokens_last_day,
            tokens_last_month=tokens_last_month,
            tokens_this_request=tokens_this_request,
            usd_last_day=usd_last_day,
            usd_last_month=usd_last_month,
            unpriced_calls_day=unpriced_day,
            unpriced_calls_month=unpriced_month,
        )

    def get_integration_usage(self, integration_id: int, user_prefix: str,
                              workspace_id: int) -> UsageSnapshot:
        """What the people of an integration did together, as its limits count it."""
        hour, day, month = self.token_service.get_user_prefix_tokens_windows(
            user_prefix, workspace_id, datetime.now(timezone.utc))
        return UsageSnapshot(requests_last_min=_key_count_last_minute_sync(integration_key(integration_id)),
                             tokens_last_hour=hour, tokens_last_day=day, tokens_last_month=month,
                             tokens_this_request=None)

    def get_app_usage(self, app_id: int, workspace_id: int) -> UsageSnapshot:
        """What the users of a client app did together, as its limits count it."""
        from .client_apps import user_prefix
        hour, day, month = self.token_service.get_user_prefix_tokens_windows(
            user_prefix(app_id), workspace_id, datetime.now(timezone.utc))
        return UsageSnapshot(requests_last_min=_key_count_last_minute_sync(app_key(app_id)),
                             tokens_last_hour=hour, tokens_last_day=day, tokens_last_month=month,
                             tokens_this_request=None)

    def get_workspace_usage(self, workspace_id: int) -> UsageSnapshot:
        """What every agent of the workspace used and spent, as a workspace budget
        counts it."""
        now = datetime.now(timezone.utc)
        hour, day, month = self.token_service.get_workspace_tokens_windows(workspace_id, now)
        spend_day = self.token_service.get_spend_since("workspace", str(workspace_id),
                                                       now - timedelta(days=1))
        spend_month = self.token_service.get_spend_since("workspace", str(workspace_id),
                                                         now - timedelta(days=30))
        usd_day, unpriced_day = spend_day or (0.0, 0)
        usd_month, unpriced_month = spend_month or (0.0, 0)
        return UsageSnapshot(requests_last_min=0, tokens_last_hour=hour, tokens_last_day=day,
                             tokens_last_month=month, tokens_this_request=None,
                             usd_last_day=usd_day, usd_last_month=usd_month,
                             unpriced_calls_day=unpriced_day, unpriced_calls_month=unpriced_month)

    def _collect_limit_data_sync(
        self,
        user_id: str,
        agent_name: Optional[str],
        project_id: Optional[int],
        auth_username: Optional[str],
        integration_id: Optional[int] = None,
        user_prefix: Optional[str] = None,
        app_id: Optional[int] = None,
    ) -> Optional[Tuple[List[Tuple[str, str, SimpleNamespace]], Tuple[int, int, int]]]:
        """
        Blocking DB work for check_request_limit — run via asyncio.to_thread.
        Returns (configs, (tokens_last_hour, tokens_last_day, tokens_last_month))
        with plain values (no ORM objects), or None when no DB is available.
        """
        session = self._get_session()
        if not session:
            return None

        try:
            # Collect configs for user, agent, project
            configs: List[Tuple[str, str, SimpleNamespace]] = []

            now = datetime.now(timezone.utc)

            # The configs of the agent's workspace; an agent with no config runs in
            # the default one
            if project_id is None and agent_name:
                project_id = _get_agent_project_id(session, agent_name)
            workspace_id = workspace_of_project(session, project_id) or DEFAULT_WORKSPACE_ID

            def _workspace_tokens(cfg: RateLimitConfig, scope: str) -> Optional[Tuple[int, int, int]]:
                """A workspace budget's own (hour, day, month) tokens, when it limits
                tokens; other scopes share the figures computed below."""
                if scope != "workspace" or all(
                        v is None for v in (cfg.tokens_per_hour, cfg.tokens_per_day, cfg.tokens_per_month)):
                    return None
                return self.token_service.get_workspace_tokens_windows(workspace_id, now)

            def _plain(cfg: RateLimitConfig, scope: str) -> SimpleNamespace:
                # A dollar budget is measured in its own scope, so its spend is
                # read here, only when the config has one: (dollars, unpriced
                # calls), or None when it could not be read
                sub_agents = bool(cfg.include_sub_agents) and cfg.scope == "agent"
                spent_day = spent_month = None
                if cfg.usd_per_day is not None:
                    spent_day = self.token_service.get_spend_since(
                        cfg.scope, cfg.scope_id, now - timedelta(days=1),
                        include_sub_agents=sub_agents, workspace_id=workspace_id)
                if cfg.usd_per_month is not None:
                    spent_month = self.token_service.get_spend_since(
                        cfg.scope, cfg.scope_id, now - timedelta(days=30),
                        include_sub_agents=sub_agents, workspace_id=workspace_id)
                return SimpleNamespace(
                    requests_per_minute=cfg.requests_per_minute,
                    tokens_per_hour=cfg.tokens_per_hour,
                    tokens_per_day=cfg.tokens_per_day,
                    tokens_per_month=cfg.tokens_per_month,
                    usd_per_day=cfg.usd_per_day,
                    usd_per_month=cfg.usd_per_month,
                    usd_spent_day=spent_day,
                    usd_spent_month=spent_month,
                    block_unpriced=bool(cfg.block_unpriced),
                    action_on_limit=cfg.action_on_limit,
                    tokens=_workspace_tokens(cfg, scope),
                    requests=None,
                )

            # The integration's or the app's own limit first: it is the one a flood reaches
            group, group_id = ("app", app_id) if app_id is not None else ("integration", integration_id)
            if group_id is not None:
                group_cfg = _get_config(session, group, str(group_id), workspace_id)
                if group_cfg:
                    plain = _plain(group_cfg, group)
                    if user_prefix and any(v is not None for v in (
                            group_cfg.tokens_per_hour, group_cfg.tokens_per_day,
                            group_cfg.tokens_per_month)):
                        plain.tokens = self.token_service.get_user_prefix_tokens_windows(
                            user_prefix, workspace_id, now)
                    else:
                        plain.tokens = (0, 0, 0)
                    configs.append((group, str(group_id), plain))

            user_cfg = _get_config(session, "user", user_id, workspace_id)
            if user_cfg:
                configs.append(("user", user_id, _plain(user_cfg, "user")))

            agent_sub_agents = False
            if agent_name:
                agent_cfg = _get_config(session, "agent", agent_name, workspace_id)
                if agent_cfg:
                    configs.append(("agent", agent_name, _plain(agent_cfg, "agent")))
                    agent_sub_agents = bool(agent_cfg.include_sub_agents)

            if project_id is not None:
                proj_cfg = _get_config(session, "project", str(project_id), workspace_id)
                if proj_cfg:
                    configs.append(("project", str(project_id), _plain(proj_cfg, "project")))

            # Fallback: rate limit by auth user if no user-specific config
            if not configs and auth_username:
                auth_cfg = _get_config(session, "user", auth_username, workspace_id)
                if auth_cfg:
                    configs.append(("user", auth_username, _plain(auth_cfg, "user")))

            # The whole workspace's budget, after the fallback, which it doesn't replace
            workspace_cfg = _get_config(session, "workspace", str(workspace_id), workspace_id)
            if workspace_cfg:
                configs.append(("workspace", str(workspace_id), _plain(workspace_cfg, "workspace")))

            if not configs:
                return ([], (0, 0, 0))

            tokens_last_hour = self.token_service.get_user_tokens_since(
                user_id, now - timedelta(hours=1), workspace_id
            ) if user_id else 0
            tokens_last_day = self.token_service.get_user_tokens_since(
                user_id, now - timedelta(days=1), workspace_id
            ) if user_id else 0
            tokens_last_month = self.token_service.get_user_tokens_since(
                user_id, now - timedelta(days=30), workspace_id
            ) if user_id else 0

            if agent_name:
                tokens_last_day = max(
                    tokens_last_day,
                    self.token_service.get_agent_tokens_since(
                        agent_name, now - timedelta(days=1), include_sub_agents=agent_sub_agents
                    ),
                )
            if project_id:
                tokens_last_month = max(
                    tokens_last_month,
                    self.token_service.get_project_tokens_since(
                        project_id, now - timedelta(days=30)
                    ),
                )

            return (configs, (tokens_last_hour, tokens_last_day, tokens_last_month))
        finally:
            session.close()

    async def check_request_limit(
        self,
        user_id: str,
        agent_name: Optional[str] = None,
        project_id: Optional[int] = None,
        auth_username: Optional[str] = None,
        integration_id: Optional[int] = None,
        user_prefix: Optional[str] = None,
        app_id: Optional[int] = None,
    ) -> Tuple[RateLimitResult, Optional[UsageSnapshot]]:
        """
        Check if request is allowed. Returns (result, usage_snapshot).
        Call _record_request after allowing. A message on a channel integration names
        the integration and the prefix of the user ids its adapter gives; a client app's
        request, the app and the prefix of its users' ids.
        """
        # Blocking DB queries run in a worker thread so they don't stall the event loop
        data = await asyncio.to_thread(
            self._collect_limit_data_sync, user_id, agent_name, project_id, auth_username,
            integration_id, user_prefix, app_id
        )
        if data is None:
            return (
                RateLimitResult(allowed=True, action="warn", message="Rate limit check skipped (no DB)"),
                None,
            )

        configs, (tokens_last_hour, tokens_last_day, tokens_last_month) = data
        if not configs:
            return (
                RateLimitResult(allowed=True, action="warn", message="No rate limits configured"),
                None,
            )

        # Request key for in-memory tracking
        req_key = f"user:{user_id}"
        if agent_name:
            req_key += f":agent:{agent_name}"

        requests_last_min = await _request_count_last_minute(req_key)
        for scope, _, cfg in configs:
            if scope == "integration":
                cfg.requests = await _request_count_last_minute(integration_key(integration_id))
            elif scope == "app":
                cfg.requests = await _request_count_last_minute(app_key(app_id))

        usage = UsageSnapshot(
            requests_last_min=requests_last_min,
            tokens_last_hour=tokens_last_hour,
            tokens_last_day=tokens_last_day,
            tokens_last_month=tokens_last_month,
            tokens_this_request=None,
        )

        # Check each config
        for scope, sid, cfg in configs:
            action = cfg.action_on_limit
            # A workspace budget counts its own tokens; the others share these
            used_hour, used_day, used_month = getattr(cfg, "tokens", None) or (
                usage.tokens_last_hour, usage.tokens_last_day, usage.tokens_last_month)
            budget = {"workspace": "Workspace budget", "integration": "Integration budget",
                      "app": "App budget"}.get(scope, "Token budget")
            # An integration or an app counts every person's requests together
            requests = cfg.requests if cfg.requests is not None else requests_last_min

            # Requests per minute (per caller, integration or app, so never a workspace's)
            if cfg.requests_per_minute is not None and scope != "workspace":
                if requests >= cfg.requests_per_minute:
                    if action == "block":
                        return (
                            RateLimitResult(
                                allowed=False,
                                action="block",
                                message=f"Rate limit exceeded: {requests} requests per minute (limit: {cfg.requests_per_minute})",
                                retry_after_seconds=60.0,
                            ),
                            usage,
                        )
                    if action == "throttle":
                        await asyncio.sleep(60.0 / max(1, cfg.requests_per_minute))
                    logger.warning(
                        "[RATE_LIMIT] %s %s: requests/min %s/%s (action=warn)",
                        scope, sid, requests, cfg.requests_per_minute,
                    )

            # Tokens per hour (user, workspace, integration, app)
            if cfg.tokens_per_hour is not None and scope in ("user", "workspace", *GROUP_SCOPES):
                if used_hour >= cfg.tokens_per_hour:
                    if action == "block":
                        return (
                            RateLimitResult(
                                allowed=False,
                                action="block",
                                message=f"{budget} exceeded: {used_hour} tokens this hour (limit: {cfg.tokens_per_hour})",
                                retry_after_seconds=3600.0,
                            ),
                            usage,
                        )
                    logger.warning(
                        "[RATE_LIMIT] %s %s: tokens/hour %s/%s (action=warn)",
                        scope, sid, used_hour, cfg.tokens_per_hour,
                    )

            # Tokens per day
            if cfg.tokens_per_day is not None:
                if used_day >= cfg.tokens_per_day:
                    if action == "block":
                        return (
                            RateLimitResult(
                                allowed=False,
                                action="block",
                                message=f"{budget} exceeded: {used_day} tokens today (limit: {cfg.tokens_per_day})",
                                retry_after_seconds=86400.0,
                            ),
                            usage,
                        )
                    logger.warning(
                        "[RATE_LIMIT] %s %s: tokens/day %s/%s (action=warn)",
                        scope, sid, used_day, cfg.tokens_per_day,
                    )

            # Tokens per month (project, workspace, integration, app)
            if cfg.tokens_per_month is not None and scope in ("project", "workspace", *GROUP_SCOPES):
                if used_month >= cfg.tokens_per_month:
                    if action == "block":
                        return (
                            RateLimitResult(
                                allowed=False,
                                action="block",
                                message=(f"{scope.capitalize()} budget exceeded: "
                                         f"{used_month} tokens this month (limit: {cfg.tokens_per_month})"),
                                retry_after_seconds=86400.0,
                            ),
                            usage,
                        )
                    logger.warning(
                        "[RATE_LIMIT] %s %s: tokens/month %s/%s (action=warn)",
                        scope, sid, used_month, cfg.tokens_per_month,
                    )

            # US dollars per day and per month, in this config's own scope
            for limit, spent, period in ((cfg.usd_per_day, cfg.usd_spent_day, "in the last 24 hours"),
                                         (cfg.usd_per_month, cfg.usd_spent_month, "in the last 30 days")):
                if limit is None:
                    continue
                if spent is None:
                    # The spend could not be read: a block budget fails closed
                    if action == "block":
                        return (
                            RateLimitResult(
                                allowed=False,
                                action="block",
                                message=f"Budget check failed: spend {period} could not be read",
                                retry_after_seconds=60.0,
                            ),
                            usage,
                        )
                    logger.warning(
                        "[RATE_LIMIT] %s %s: spend %s could not be read (action=%s)",
                        scope, sid, period, action,
                    )
                    continue
                usd, unpriced = spent
                label = "Workspace budget" if scope == "workspace" else "Budget"
                if usd >= limit:
                    message = f"{label} exceeded: ${usd:.2f} spent {period} (limit: ${limit:.2f})"
                elif unpriced and cfg.block_unpriced:
                    message = (f"{label} exceeded: {unpriced} calls without a price {period} "
                               f"count as over the ${limit:.2f} budget")
                else:
                    continue
                if action == "block":
                    return (
                        RateLimitResult(
                            allowed=False,
                            action="block",
                            message=message,
                            retry_after_seconds=3600.0,
                        ),
                        usage,
                    )
                logger.warning("[RATE_LIMIT] %s %s: %s (action=warn)", scope, sid, message)

        return (
            RateLimitResult(allowed=True, action="warn", message="OK"),
            usage,
        )

    async def record_request(self, user_id: str, agent_name: Optional[str] = None,
                             integration_id: Optional[int] = None, app_id: Optional[int] = None):
        """Record a request for rate limiting (call after allowing)."""
        key = f"user:{user_id}"
        if agent_name:
            key += f":agent:{agent_name}"
        await _record_request(key)
        if integration_id is not None:
            await _record_request(integration_key(integration_id))
        if app_id is not None:
            await _record_request(app_key(app_id))


_rate_limit_service: Optional[RateLimitService] = None


def get_rate_limit_service() -> RateLimitService:
    global _rate_limit_service
    if _rate_limit_service is None:
        _rate_limit_service = RateLimitService()
    return _rate_limit_service

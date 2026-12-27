"""
Dashboard Server Implementation
Basic dashboard endpoints without complex service dependencies
"""

import asyncio
import csv
import io
import json
import logging
import math
import os
import re
import sys
import shutil
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, Iterator, List, Optional, Set, Tuple
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from fastapi import Body, FastAPI, Request, HTTPException, Depends, Form, File, UploadFile, Query
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from shared.utils import audit_service, config_secrets, connected_accounts, usage_retention
from shared.utils.config_secrets import agent_without_secrets, without_secrets
from ..ai_disclosure import resolve_disclosure, validate_waiver
from shared.utils.agent_folder import copy_template_agent
from shared.utils.path_safety import resolve_within_base
from shared.utils.platform_only import features_added, has_code_folder, is_agent_name
from shared.utils.models import DEFAULT_WORKSPACE_ID
from shared.utils.utils import ModelContext
from shared.utils.workspaces import (
    agent_names_of, agent_workspace_for, agents_of_other_workspaces, agents_outside, caller_access,
    config_workspace, graph_node_names,
    in_projects_of, is_reserved_user_id, project_in_workspace, roles_allow, rows_of, store_workspace,
    test_case_workspace, version_workspace, workspace_of_project,
)
from server.request_context import RequestContext, get_request_context

logger = logging.getLogger(__name__)


def sanitize_agent_text(text: Optional[str]) -> Optional[str]:
    """
    Sanitizes agent descriptions and instructions by:
    1. Cleaning double/excessive backslash escapes before single and double quotes.
    2. Normalizing Unicode characters (arrows, em-dashes, curly quotes) to prevent DB encoding issues.
    """
    if not text:
        return text
    import re
    # 1. Clean escaped single and double quotes
    text = re.sub(r'\\+\'', "'", text)
    text = re.sub(r'\\+"', '"', text)
    # 2. Normalize common UTF-8 punctuation that can cause database encoding issues
    text = text.replace('→', '->')
    text = text.replace('←', '<-')
    text = text.replace('—', '-')
    text = text.replace('–', '-')
    text = text.replace('…', '...')
    text = text.replace('‘', "'").replace('’', "'")
    text = text.replace('“', '"').replace('”', '"')
    return text


# Defined with the other secret handling in shared.utils.utils, so tool code that
# returns configs to a model can mask them without importing the dashboard
from shared.utils.utils import STORED_SECRET_SENTINEL, mask_api_key, mask_config_secrets  # noqa: F401
from server.request_body import raw_body


# What a clone's suffix may hold: an agent name's characters
_CLONE_SUFFIX = re.compile(r"^[A-Za-z0-9_]+$")


def make_name_substituter(name_map: Dict[str, str]):
    """Build a substituter that rewrites agent names in strings, lists and dicts.

    Renaming has to be a single pass with word boundaries, not a loop of
    ``str.replace``. Sequential replacement rewrites text that a previous
    replacement produced, and it has no notion of a whole word — so with agents
    ``support`` and ``support_billing``, mapping ``support`` first also rewrites
    the middle of ``support_billing`` and yields ``support_acme_billing``.
    Whether that happens depends on dict order, which makes it intermittent.

    Longest names are tried first so ``support_billing`` wins over ``support``
    where both could match at the same position.
    """
    names = [n for n in name_map if n]
    if not names:
        return lambda obj: obj

    pattern = re.compile(
        r"\b(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\b"
    )

    def substitute(obj):
        if isinstance(obj, str):
            return pattern.sub(lambda m: name_map[m.group(0)], obj)
        if isinstance(obj, list):
            return [substitute(x) for x in obj]
        if isinstance(obj, dict):
            return {k: substitute(v) for k, v in obj.items()}
        return obj

    return substitute


class DashboardServer:
    """Dashboard Server with basic endpoint registration"""
    
    def __init__(self, app: FastAPI, project_root: Path):
        self.app = app
        self.project_root = project_root
        
        # Get ADK configuration for server control
        from shared.utils.utils import get_adk_config
        adk_config = get_adk_config()
        self.adk_host = adk_config["adk_host"]
        self.adk_port = adk_config["adk_port"]
        self.session_service_uri = adk_config["session_service_uri"]
        self._adk_engine = None  # _adk_session_engine(), for _adk_engine_uri
        self._adk_engine_uri = None
        self._adk_engine_lock = threading.Lock()
        
        # Initialize database services
        self._initialize_services()
        
        # Initialize templates and static files
        self._setup_templates_and_static()
        
        # Initialize template service
        from shared.utils.template_service import TemplateService
        self.template_service = TemplateService(project_root)
        
        # Register all dashboard endpoints
        self._register_endpoints()
    
    def _initialize_services(self):
        """Initialize database and other services."""
        try:
            from shared.utils.database_client import get_database_client
            from shared.utils.user_service import UserService
            from shared.utils.token_usage_service import TokenUsageService
            from shared.utils.models import (
                AgentConfig, AgentConfigVersion, Project, User, TokenUsageLog,
                GuardrailLog, AuditLog, TestCase, EvalResult, AgentTrigger,
                FileSearchStore, AgentFileSearchStore, FileSearchDocument,
                MemoryBlock, WidgetApiKey, WizardSession, AlertRule
            )

            self.db_client = get_database_client()
            self.user_service = UserService()
            self.token_service = TokenUsageService()
            self.AgentConfig = AgentConfig
            self.AgentConfigVersion = AgentConfigVersion
            self.Project = Project
            self.User = User
            self.TokenUsageLog = TokenUsageLog
            self.GuardrailLog = GuardrailLog
            self.AuditLog = AuditLog
            self.TestCase = TestCase
            self.EvalResult = EvalResult
            self.AgentTrigger = AgentTrigger
            self.AlertRule = AlertRule
            self.FileSearchStore = FileSearchStore
            self.AgentFileSearchStore = AgentFileSearchStore
            self.FileSearchDocument = FileSearchDocument
            self.MemoryBlock = MemoryBlock
            self.WidgetApiKey = WidgetApiKey
            self.WizardSession = WizardSession
            
            print("✅ Dashboard database services initialized successfully")
        except Exception as e:
            print(f"⚠️  Dashboard database services initialization error: {e}")
            # Set defaults if services fail to initialize
            self.db_client = None
            self.user_service = None
            self.token_service = None
    

    @staticmethod
    def _fill_daily_gaps(rows: List[Any], start_date: Any, days: int) -> List[Dict[str, Any]]:
        """Expand grouped daily rows into one entry per day, zeroes included.

        GROUP BY date only returns days that have traffic. Charts plot points at
        even spacing, so omitting quiet days makes the x-axis stop being a
        timeline: a month with three busy days is drawn as three adjacent points
        and reads as continuous activity. Two charts over different windows then
        compress their gaps differently and appear to disagree about the same data.
        """
        from datetime import timedelta

        # func.date() gives a str on SQLite and a date on PostgreSQL/MySQL.
        by_date = {str(row.date): row for row in rows}
        series = []
        for offset in range(days):
            day = (start_date + timedelta(days=offset)).date().isoformat()
            row = by_date.get(day)
            series.append({
                'date': day,
                'requests': row.requests if row else 0,
                'tokens': (row.total_tokens or 0) if row else 0,
            })
        return series

    def _get_usage_stats(self, days: int = 7,
                         origins: Optional[tuple] = None,
                         user_id: Optional[str] = None,
                         workspace_id: Optional[int] = None) -> Dict[str, Any]:
        """Get usage statistics from database.

        `origins` narrows the latency panel only; None keeps the interactive default.
        `user_id` narrows every panel to that user's own traffic (what a non-admin
        sees); None is everyone's. `workspace_id` narrows every panel to that
        workspace's; None is every workspace's.
        """
        if not self.db_client:
            return {
                "total_requests": 0,
                "total_prompt_tokens": 0,
                "total_response_tokens": 0,
                "unique_users": 1,
                "unique_agents": 0,
                "top_agents": [],
                "daily_usage": [],
                "hourly_usage": [0] * 24,
                "database_info": {"type": "SQLITE", "filename": "my_agent_data.db"}
            }
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        try:
            from sqlalchemy import and_, func
            from datetime import datetime, timedelta, timezone

            # Rows are written with datetime.now(timezone.utc) and stored naive, so the
            # window has to be computed in UTC as well. Naive local time silently
            # shifts it by the host's offset — on a UTC+2 server a 7-day window drops
            # the oldest two hours of traffic.
            now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
            end_date = now_utc
            # Snap the start to midnight so the oldest bucket is a whole day. With a
            # mid-day start the first day was always a partial one, which rendered as
            # a dip at the left edge of every chart and read as a trend that was not
            # there. Anchoring at now - (days - 1) keeps exactly `days` buckets,
            # the last being today so far.
            start_date = (now_utc - timedelta(days=days - 1)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            # Ratings outlive the usage log: without this, answers whose calls are deleted
            # would count as free in the cost per helpful answer
            start_date = max(start_date, usage_retention.kept_since() or start_date)

            # These panels report successful LLM traffic and sit next to token sums, so
            # they must exclude the zero-token rows written for failures (status='ERROR')
            # and RBAC denials (status='ACCESS_DENIED'), which would inflate every count.
            succeeded = self.TokenUsageLog.status == 'SUCCESS'
            if user_id is not None:
                succeeded = and_(succeeded, self.TokenUsageLog.user_id == user_id)
            succeeded = and_(succeeded, *rows_of(self.TokenUsageLog, workspace_id))

            # Get token usage statistics
            stats = session.query(
                func.count(self.TokenUsageLog.id).label('total_requests'),
                func.sum(self.TokenUsageLog.prompt_tokens).label('total_prompt_tokens'),
                func.sum(self.TokenUsageLog.response_tokens).label('total_response_tokens'),
                func.count(func.distinct(self.TokenUsageLog.user_id)).label('unique_users'),
                func.count(func.distinct(self.TokenUsageLog.agent_name)).label('unique_agents')
            ).filter(
                succeeded,
                self.TokenUsageLog.timestamp >= start_date,
                self.TokenUsageLog.timestamp <= end_date
            ).first()

            # Get top agents
            top_agents = session.query(
                self.TokenUsageLog.agent_name,
                func.count(self.TokenUsageLog.id).label('request_count'),
                func.max(self.TokenUsageLog.timestamp).label('last_used')
            ).filter(
                succeeded,
                self.TokenUsageLog.timestamp >= start_date,
                self.TokenUsageLog.timestamp <= end_date
            ).group_by(self.TokenUsageLog.agent_name).order_by(func.count(self.TokenUsageLog.id).desc()).limit(5).all()

            # Get daily usage
            daily_usage = session.query(
                func.date(self.TokenUsageLog.timestamp).label('date'),
                func.count(self.TokenUsageLog.id).label('requests'),
                func.sum(self.TokenUsageLog.prompt_tokens + self.TokenUsageLog.response_tokens).label('total_tokens')
            ).filter(
                succeeded,
                self.TokenUsageLog.timestamp >= start_date,
                self.TokenUsageLog.timestamp <= end_date
            ).group_by(func.date(self.TokenUsageLog.timestamp)).order_by(func.date(self.TokenUsageLog.timestamp)).all()

            # Get hourly usage
            hourly_usage = session.query(
                func.extract('hour', self.TokenUsageLog.timestamp).label('hour'),
                func.count(self.TokenUsageLog.id).label('requests')
            ).filter(
                succeeded,
                self.TokenUsageLog.timestamp >= start_date,
                self.TokenUsageLog.timestamp <= end_date
            ).group_by(func.extract('hour', self.TokenUsageLog.timestamp)).order_by(func.extract('hour', self.TokenUsageLog.timestamp)).all()
            
            # Create hourly data array (24 hours, 0-23)
            hourly_data = [0] * 24
            for hour_stat in hourly_usage:
                hour = int(hour_stat.hour)
                hourly_data[hour] = hour_stat.requests
            
            # Latency and success rate live in agent_responses, not here: this table
            # records per-LLM-call cost with no duration, and its rows are already
            # filtered to successes, so a success rate is not derivable from them.
            perf = self._get_agent_perf(
                session, [a.agent_name for a in top_agents], start_date, end_date, user_id,
                workspace_id)

            result = {
                'total_requests': stats.total_requests or 0,
                'total_prompt_tokens': stats.total_prompt_tokens or 0,
                'total_response_tokens': stats.total_response_tokens or 0,
                'unique_users': stats.unique_users or 0,
                'unique_agents': stats.unique_agents or 0,
                'top_agents': [self._agent_row(agent, perf, end_date) for agent in top_agents],
                'daily_usage': self._fill_daily_gaps(daily_usage, start_date, days),
                'hourly_usage': hourly_data,
                'database_info': self._get_database_info()
            }
            result.update(self._get_quality_stats(session, start_date, end_date, origins, user_id,
                                                  workspace_id))
            try:
                result['cost'] = self._get_cost_stats(session, start_date, end_date, user_id,
                                                      workspace_id)
            except Exception as e:
                # Like the quality panels: a failure here must not blank the page
                logger.warning(f"Cost stats failed: {e}")
                session.rollback()
                result['cost'] = None
            try:
                result['end_users'] = self._get_end_user_stats(session, start_date, end_date, user_id,
                                                                workspace_id)
            except Exception as e:
                logger.warning(f"End-user stats failed: {e}")
                session.rollback()
                result['end_users'] = None
            try:
                result['by_origin'] = self._get_origin_stats(session, start_date, end_date, user_id,
                                                              workspace_id)
            except Exception as e:
                logger.warning(f"Origin stats failed: {e}")
                session.rollback()
                result['by_origin'] = None
            return result
        except Exception as e:
            print(f"Error getting usage stats: {e}")
            return {"error": str(e)}
        finally:
            session.close()
    
    @staticmethod
    def _percentile(sorted_values: List[int], fraction: float) -> int:
        """Nearest-rank percentile.

        Computed in Python rather than SQL because SQLite has no PERCENTILE_CONT and
        the samples here are small enough that pulling the durations costs nothing.
        """
        if not sorted_values:
            return 0
        index = max(0, math.ceil(fraction * len(sorted_values)) - 1)
        return int(sorted_values[min(index, len(sorted_values) - 1)])

    @staticmethod
    def _format_relative(moment: Optional[datetime], now: datetime) -> Optional[str]:
        """"3h ago" for a timestamp. Same vocabulary as the dashboard's JS clocks."""
        if not moment:
            return None
        minutes = int((now - moment).total_seconds() // 60)
        if minutes < 1:
            return 'just now'
        if minutes < 60:
            return f'{minutes}m ago'
        if minutes < 1440:
            return f'{minutes // 60}h ago'
        return f'{minutes // 1440}d ago'

    @staticmethod
    def _format_duration_ms(duration_ms: Optional[int]) -> Optional[str]:
        """Milliseconds under a second, seconds above it. None stays None: a missing
        measurement must reach the template as absent, not as a zero."""
        if duration_ms is None:
            return None
        if duration_ms < 1000:
            return f'{int(duration_ms)}ms'
        return f'{duration_ms / 1000:.1f}s'

    def _get_agent_perf(self, session, agent_names: List[str],
                        start_date: datetime, end_date: datetime,
                        user_id: Optional[str] = None,
                        workspace_id: Optional[int] = None) -> Dict[str, dict]:
        """Mean duration and success rate per agent, from agent_responses.

        Separate from the token panels for the same reason as _get_quality_stats:
        this reads a newer table, and its absence must leave the page standing.
        Agents with no rows here are simply missing from the result, so callers
        report "no data" rather than inventing a number.

        No origin filter: the request count these sit beside counts every origin,
        and narrowing only some columns would put inconsistent figures on one row.
        """
        names = [n for n in agent_names if n]
        if not names:
            return {}
        try:
            from sqlalchemy import case, func

            from shared.utils.models import AgentResponse

            mine = (AgentResponse.user_id == user_id,) if user_id is not None else ()
            mine += rows_of(AgentResponse, workspace_id)
            rows = session.query(
                AgentResponse.agent_name,
                func.count(AgentResponse.id).label('invocations'),
                func.sum(case((AgentResponse.status == 'SUCCESS', 1), else_=0)).label('successes'),
                func.avg(AgentResponse.duration_ms).label('avg_ms'),
                # COUNT over the column skips NULLs, so this is how many invocations
                # actually closed. Unfinished ones still count against success rate.
                func.count(AgentResponse.duration_ms).label('timed'),
            ).filter(
                AgentResponse.started_at >= start_date,
                AgentResponse.started_at <= end_date,
                AgentResponse.agent_name.in_(names),
                *mine,
            ).group_by(AgentResponse.agent_name).all()

            perf = {}
            for row in rows:
                invocations = int(row.invocations or 0)
                perf[row.agent_name] = {
                    'invocations': invocations,
                    'avg_ms': int(round(row.avg_ms)) if row.timed and row.avg_ms is not None else None,
                    'success_pct': round(100.0 * int(row.successes or 0) / invocations, 1)
                    if invocations else None,
                }
            return perf
        except Exception as e:
            logger.warning("Agent performance stats failed: %s", e)
            return {}

    @classmethod
    def _agent_row(cls, agent, perf: Dict[str, dict], now: datetime) -> Dict[str, Any]:
        """One row of the agent performance table, with absent metrics left as None."""
        metrics = perf.get(agent.agent_name, {})
        avg_ms = metrics.get('avg_ms')
        last_used = getattr(agent, 'last_used', None)
        return {
            'agent': agent.agent_name,
            'requests': agent.request_count,
            'last_used': last_used.isoformat() if last_used else None,
            'last_used_label': cls._format_relative(last_used, now),
            'avg_response_ms': avg_ms,
            'avg_response_label': cls._format_duration_ms(avg_ms),
            'success_rate_pct': metrics.get('success_pct'),
            'invocations': metrics.get('invocations', 0),
        }

    # Latency a customer would recognise: what someone waited on, not what a
    # scheduled job took. The rest stays in the table and is reachable by filter.
    # 'app' stands for every connected app's origin, app:<client id>.
    INTERACTIVE_ORIGINS = ('chat', 'api', 'widget', 'app')

    # What the latency panel's dropdown offers. 'interactive' is the default because
    # it answers "how long did a person wait"; the others are for diagnosing
    # background work that would otherwise be invisible.
    ORIGIN_FILTERS = {
        'interactive': INTERACTIVE_ORIGINS,
        'chat': ('chat',),
        'api': ('api',),
        'widget': ('widget',),
        'app': ('app',),
        'trigger': ('trigger',),
        'slack': ('slack',),
        'telegram': ('telegram',),
        'whatsapp': ('whatsapp',),
        'eval': ('eval',),
        'mcp': ('mcp',),
        'a2a': ('a2a',),
        'all': ('chat', 'api', 'widget', 'app', 'trigger', 'slack', 'telegram', 'whatsapp', 'eval', 'mcp',
                'a2a'),
    }

    @staticmethod
    def _origin_in(column, origins: tuple):
        """A filter on an origin column: 'app' covers every app:<client id>."""
        from sqlalchemy import or_
        plain = [o for o in origins if o != 'app']
        if 'app' not in origins:
            return column.in_(plain)
        return or_(column.in_(plain), column.like('app:%'))

    @classmethod
    def resolve_origins(cls, origin: Optional[str]) -> tuple:
        """Map a filter name to the origins it covers.

        An unknown value falls back to interactive rather than erroring: this arrives
        from a query string, and a typo should not blank the panel.
        """
        return cls.ORIGIN_FILTERS.get((origin or '').strip().lower(),
                                      cls.INTERACTIVE_ORIGINS)

    def _get_end_user_stats(self, session, start_date, end_date,
                            user_id: Optional[str] = None,
                            workspace_id: Optional[int] = None) -> Dict[str, Any]:
        """How many people the period's successful calls were for, in all and per agent,
        and how many of them were counted by IP address.

        A row's end_user is an HMAC tag (shared/utils/end_users.py). An IP's key is made
        each day, so an address counts once a day: over several days it counts once for
        each day it came. Rows without a tag are not counted.
        """
        from sqlalchemy import case, func

        log = self.TokenUsageLog
        by_ip = func.count(func.distinct(case((log.end_user.like('ip:%'), log.end_user))))
        people = func.count(func.distinct(log.end_user))
        in_period = (log.status == 'SUCCESS', log.timestamp >= start_date, log.timestamp <= end_date,
                     log.end_user.isnot(None))
        if user_id is not None:
            in_period += (log.user_id == user_id,)
        in_period += rows_of(log, workspace_id)

        total, total_by_ip = session.query(people, by_ip).filter(*in_period).one()
        per_agent = (session.query(log.agent_name, people, by_ip).filter(*in_period)
                     .group_by(log.agent_name).order_by(people.desc(), log.agent_name).all())
        return {
            "total": int(total or 0),
            "by_ip": int(total_by_ip or 0),
            "per_agent": [{"agent": agent or "unknown", "end_users": int(n or 0), "by_ip": int(ip or 0)}
                          for agent, n, ip in per_agent],
        }

    def _get_origin_stats(self, session, start_date, end_date,
                          user_id: Optional[str] = None,
                          workspace_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """The period's successful calls by where their run came from (V067,
        shared/utils/response_metrics.run_origin): calls, tokens and cost. Rows written
        before origins were recorded are None."""
        from sqlalchemy import func

        log = self.TokenUsageLog
        tokens = func.sum(func.coalesce(log.prompt_tokens, 0) + func.coalesce(log.response_tokens, 0))
        in_period = (log.status == 'SUCCESS', log.timestamp >= start_date, log.timestamp <= end_date)
        if user_id is not None:
            in_period += (log.user_id == user_id,)
        in_period += rows_of(log, workspace_id)
        rows = (session.query(log.origin, func.count(log.id), tokens, func.sum(log.cost_usd))
                .filter(*in_period).group_by(log.origin).order_by(tokens.desc()).all())
        return [{"origin": origin, "calls": int(calls or 0), "tokens": int(total or 0),
                 "cost_usd": float(cost) if cost is not None else None}
                for origin, calls, total, cost in rows]

    def _get_cost_stats(self, session, start_date, end_date,
                        user_id: Optional[str] = None,
                        workspace_id: Optional[int] = None) -> Dict[str, Any]:
        """What the period's successful calls cost in US dollars, by agent and project.

        A call whose model has no known price has no cost (NULL), so totals cover
        priced calls only; the share of tokens without a price says how much of the
        traffic the totals leave out. See shared/utils/model_pricing.py.
        """
        from sqlalchemy import case, func

        log = self.TokenUsageLog
        tokens = func.coalesce(log.prompt_tokens, 0) + func.coalesce(log.response_tokens, 0)
        unpriced = log.cost_usd.is_(None)
        in_period = (log.status == 'SUCCESS', log.timestamp >= start_date, log.timestamp <= end_date)
        if user_id is not None:
            in_period += (log.user_id == user_id,)
        in_period += rows_of(log, workspace_id)

        totals = session.query(
            func.sum(log.cost_usd),
            func.sum(case((log.is_fallback.is_(True), log.cost_usd), else_=0)),
            func.sum(case((log.is_fallback.is_(True), 1), else_=0)),
            func.sum(case((unpriced, 1), else_=0)),
            func.sum(case((unpriced, tokens), else_=0)),
            func.sum(tokens),
        ).filter(*in_period).one()
        total_tokens = int(totals[5] or 0)

        by_agent = session.query(
            log.agent_name,
            func.count(log.id),
            func.sum(log.cost_usd),
            func.sum(case((unpriced, 1), else_=0)),
            func.sum(case((log.is_fallback.is_(True), log.cost_usd), else_=0)),
        ).filter(*in_period).group_by(log.agent_name).all()

        agent_rows = [
            {"agent": agent or "unknown", "calls": int(calls or 0), "cost_usd": float(cost or 0),
             "unpriced_calls": int(unpriced_calls or 0), "fallback_cost_usd": float(fallback_cost or 0)}
            for agent, calls, cost, unpriced_calls, fallback_cost in by_agent
        ]

        # By the project on the row (V044), so a call stays with the project it was
        # made in when its agent is renamed, moved or deleted
        by_project_rows = session.query(
            log.project_id,
            func.count(log.id),
            func.sum(log.cost_usd),
            func.sum(case((unpriced, 1), else_=0)),
        ).filter(*in_period).group_by(log.project_id).all()
        project_names = dict(session.query(self.Project.id, self.Project.name).all())
        project_totals: Dict[Any, Dict[str, Any]] = {}
        for project_id, calls, cost, unpriced_calls in by_project_rows:
            name = project_names.get(project_id)
            if name is None:
                project_id = None  # no project, or one deleted since
            project = project_totals.setdefault(project_id, {
                "project": name or "No project", "calls": 0, "cost_usd": 0.0, "unpriced_calls": 0})
            project["calls"] += int(calls or 0)
            project["cost_usd"] += float(cost or 0)
            project["unpriced_calls"] += int(unpriced_calls or 0)

        by_cost = lambda r: (-r["cost_usd"], -r["calls"])  # noqa: E731
        return {
            "total_usd": float(totals[0] or 0),
            "fallback_usd": float(totals[1] or 0),
            "fallback_calls": int(totals[2] or 0),
            "unpriced_calls": int(totals[3] or 0),
            "unpriced_tokens_pct": round(100 * int(totals[4] or 0) / total_tokens, 1) if total_tokens else 0.0,
            "by_agent": sorted(agent_rows, key=by_cost),
            "by_project": sorted(project_totals.values(), key=by_cost),
        }

    # Below this many rated answers an agent's cost per helpful answer is greyed out:
    # one 👍 more or less moves it by too much to compare agents on
    MIN_RATED_FOR_COST = 10

    def _rated_answer_costs(self, session, start_date, end_date, rated_mine: tuple) -> Dict[str, Any]:
        """Per agent, the cost of the answers rated in the period.

        A rating names its invocation (message_id), which is the request_id of every
        token row the answer wrote, sub-agents it handed to included. Calls without a
        price add no cost and are counted, as in the Cost panel.
        """
        from sqlalchemy import and_, case, func
        from shared.utils.models import ResponseFeedback

        log = self.TokenUsageLog
        rows = session.query(
            ResponseFeedback.agent_name,
            func.sum(log.cost_usd),
            func.count(log.id),
            func.sum(case((log.cost_usd.is_(None), 1), else_=0)),
        ).join(log, and_(log.request_id == ResponseFeedback.message_id,
                         log.session_id == ResponseFeedback.session_id)).filter(
            ResponseFeedback.created_at >= start_date,
            ResponseFeedback.created_at <= end_date,
            *rated_mine,
        ).group_by(ResponseFeedback.agent_name).all()
        return {agent or 'unknown': {'cost_usd': float(cost or 0), 'calls': int(calls or 0),
                                     'unpriced_calls': int(unpriced or 0)}
                for agent, cost, calls, unpriced in rows}

    def _cost_per_helpful_answer(self, up: int, down: int, cost: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """What one 👍 answer cost: the cost of every rated answer, 👎 ones included,
        over the number rated 👍. None when no answer was rated 👍 or none has a cost."""
        cost = cost or {'cost_usd': 0.0, 'calls': 0, 'unpriced_calls': 0}
        priced = cost['calls'] - cost['unpriced_calls']
        return {
            'rated_cost_usd': cost['cost_usd'],
            'rated_unpriced_calls': cost['unpriced_calls'],
            'cost_per_up_usd': cost['cost_usd'] / up if up and priced else None,
            'cost_per_up_tentative': (up + down) < self.MIN_RATED_FOR_COST,
        }

    def _get_quality_stats(self, session, start_date, end_date,
                           origins: Optional[tuple] = None,
                           user_id: Optional[str] = None,
                           workspace_id: Optional[int] = None) -> Dict[str, Any]:
        """Satisfaction, response latency and tokens per conversation.

        Kept apart from the token panels above: these read agent_responses and
        response_feedback, and a failure in any of them must not blank the whole
        usage page.

        `origins` narrows the latency panel only. Satisfaction keeps the interactive
        denominator whatever is selected: response_feedback has no origin column, and
        ratings only ever come from the widget and the workroom — showing chat
        ratings over a trigger denominator would be a meaningless ratio.
        """
        from sqlalchemy import func, select

        empty = {
            'satisfaction': {'up': 0, 'down': 0, 'rated': 0, 'rate_pct': None,
                             'responses': 0, 'per_agent': []},
            'latency': {'origins': list(origins or self.INTERACTIVE_ORIGINS),
                        'p50_ms': 0, 'p95_ms': 0, 'samples': 0, 'unfinished': 0},
            'conversations': {'count': 0, 'avg_tokens': 0, 'median_tokens': 0},
        }
        try:
            from shared.utils.models import AgentResponse, ResponseFeedback
        except Exception as e:
            logger.warning("Quality stats unavailable: %s", e)
            return empty

        stats = {}
        # A user's own traffic: agent_responses carries user_id, ratings only the
        # session they were given in, so those are matched on the user's sessions.
        mine = (AgentResponse.user_id == user_id,) if user_id is not None else ()
        rated_mine = (ResponseFeedback.session_id.in_(
            select(AgentResponse.session_id).where(*mine)),) if user_id is not None else ()
        tokens_mine = (self.TokenUsageLog.user_id == user_id,) if user_id is not None else ()
        # The workspace's: ratings by the project they were given in
        mine += rows_of(AgentResponse, workspace_id)
        rated_mine += in_projects_of(ResponseFeedback.project_id, workspace_id)
        tokens_mine += rows_of(self.TokenUsageLog, workspace_id)

        # --- Satisfaction -------------------------------------------------
        try:
            rows = session.query(
                ResponseFeedback.agent_name,
                ResponseFeedback.rating,
                func.count(ResponseFeedback.id).label('n'),
            ).filter(
                ResponseFeedback.created_at >= start_date,
                ResponseFeedback.created_at <= end_date,
                *rated_mine,
            ).group_by(ResponseFeedback.agent_name, ResponseFeedback.rating).all()

            per_agent = {}
            total_up = total_down = 0
            for agent_name, rating, n in rows:
                bucket = per_agent.setdefault(agent_name or 'unknown', {'up': 0, 'down': 0})
                bucket[rating] = bucket.get(rating, 0) + int(n or 0)
                if rating == 'up':
                    total_up += int(n or 0)
                else:
                    total_down += int(n or 0)

            # The denominator that matters is how many responses could have been
            # rated — a 100% score over three ratings is not a satisfaction rate.
            responses = session.query(func.count(AgentResponse.id)).filter(
                AgentResponse.started_at >= start_date,
                AgentResponse.started_at <= end_date,
                AgentResponse.origin.in_(self.INTERACTIVE_ORIGINS),
                *mine,
            ).scalar() or 0

            costs = self._rated_answer_costs(session, start_date, end_date, rated_mine)
            rated = total_up + total_down
            stats['satisfaction'] = {
                'up': total_up,
                'down': total_down,
                'rated': rated,
                'rate_pct': round(100.0 * total_up / rated, 1) if rated else None,
                'responses': int(responses),
                'per_agent': sorted(
                    [{'agent': a,
                      'up': v['up'],
                      'down': v['down'],
                      'rated': v['up'] + v['down'],
                      'rate_pct': round(100.0 * v['up'] / (v['up'] + v['down']), 1)
                      if (v['up'] + v['down']) else None,
                      **self._cost_per_helpful_answer(v['up'], v['down'], costs.get(a))}
                     for a, v in per_agent.items()],
                    key=lambda r: r['rated'], reverse=True)[:10],
            }
        except Exception as e:
            logger.warning("Satisfaction stats failed: %s", e)
            stats['satisfaction'] = empty['satisfaction']

        # --- Latency ------------------------------------------------------
        selected_origins = tuple(origins or self.INTERACTIVE_ORIGINS)
        try:
            durations = [
                int(r[0]) for r in session.query(AgentResponse.duration_ms).filter(
                    AgentResponse.started_at >= start_date,
                    AgentResponse.started_at <= end_date,
                    AgentResponse.duration_ms.isnot(None),
                    self._origin_in(AgentResponse.origin, selected_origins),
                    *mine,
                ).all() if r[0] is not None
            ]
            durations.sort()
            # Invocations that never closed: ADK skips its after-run hook on failure,
            # so these are errors or hangs. Counting them as zero would flatter p95.
            unfinished = session.query(func.count(AgentResponse.id)).filter(
                AgentResponse.started_at >= start_date,
                AgentResponse.started_at <= end_date,
                AgentResponse.duration_ms.is_(None),
                self._origin_in(AgentResponse.origin, selected_origins),
                *mine,
            ).scalar() or 0

            stats['latency'] = {
                'origins': list(selected_origins),
                'p50_ms': self._percentile(durations, 0.50),
                'p95_ms': self._percentile(durations, 0.95),
                'samples': len(durations),
                'unfinished': int(unfinished),
            }
        except Exception as e:
            logger.warning("Latency stats failed: %s", e)
            stats['latency'] = empty['latency']

        # --- Tokens per conversation ---------------------------------------
        try:
            per_session = [
                int(r[0] or 0) for r in session.query(
                    func.sum(
                        func.coalesce(self.TokenUsageLog.prompt_tokens, 0) +
                        func.coalesce(self.TokenUsageLog.response_tokens, 0)
                    )
                ).filter(
                    self.TokenUsageLog.status == 'SUCCESS',
                    self.TokenUsageLog.timestamp >= start_date,
                    self.TokenUsageLog.timestamp <= end_date,
                    self.TokenUsageLog.session_id.isnot(None),
                    *tokens_mine,
                ).group_by(self.TokenUsageLog.session_id).all()
            ]
            per_session.sort()
            stats['conversations'] = {
                'count': len(per_session),
                'avg_tokens': int(sum(per_session) / len(per_session)) if per_session else 0,
                'median_tokens': self._percentile(per_session, 0.50),
            }
        except Exception as e:
            logger.warning("Conversation stats failed: %s", e)
            stats['conversations'] = empty['conversations']

        return stats

    def _get_database_info(self) -> dict:
        """Get database connection information."""
        from shared.utils import settings
        return settings.database_info()
    
    def _get_all_users(self) -> List[Dict[str, Any]]:
        """Get all users from database."""
        if not self.db_client:
            return []
        
        session = self.db_client.get_session()
        if not session:
            return []
        
        try:
            users = session.query(self.User).all()
            return [user.to_dict() for user in users]
        except Exception as e:
            print(f"Error getting users: {e}")
            return []
        finally:
            session.close()
    
    def _get_all_projects(self, workspace_id: int) -> List[Dict[str, Any]]:
        """The workspace's projects."""
        if not self.db_client:
            return []
        
        session = self.db_client.get_session()
        if not session:
            return []
        
        try:
            projects = session.query(self.Project).filter(
                self.Project.workspace_id == workspace_id).order_by(self.Project.name.asc()).all()
            return [project.to_dict() for project in projects]
        except Exception as exc:
            print(f"Error getting projects: {exc}")
            return []
        finally:
            session.close()

    def _is_waiting(self, user_id: str) -> bool:
        """Whether the user is a sign-up nobody has let in yet."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return False
        try:
            user = session.query(self.User).filter_by(user_id=user_id).first()
            return user is not None and "pending" in user.get_roles()
        finally:
            session.close()

    def _chat_agents(self, ctx: RequestContext, configs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Those of the workspace's agent configs the caller may chat with: the root
        agents (no parent_agents) their roles allow. The RBAC check refuses the others
        at the model call anyway."""
        project_ids = {p["id"] for p in self._get_all_projects(ctx.workspace_id)}
        access = self._caller_access(ctx)
        return [c for c in configs
                if c.get("name") and not c.get("parent_agents") and c.get("project_id") in project_ids
                and roles_allow(access, c.get("allowed_for_roles"))]

    def _recent_sessions(self, user_id: str, app_names: Set[str], limit: int = 20) -> List[Dict[str, Any]]:
        """The user's latest sessions with the apps, of both runtimes, newest first:
        [{id, app_name, title, updated_at}]; title is "" without one. Events aren't read."""
        if not app_names:
            return []
        found: List[Dict[str, Any]] = []

        def add(session_id: str, app_name: str, state: Any, updated: Any) -> None:
            if isinstance(state, str):
                try:
                    state = json.loads(state)
                except ValueError:
                    state = None
            title = state.get("_title") if isinstance(state, dict) else None
            found.append({"id": session_id, "app_name": app_name,
                          "title": title if isinstance(title, str) else "",
                          "updated_at": updated.isoformat() if hasattr(updated, "isoformat")
                          else str(updated or "").replace(" ", "T")})

        try:
            from sqlalchemy import bindparam, text
            engine = self._adk_session_engine()
            with engine.connect() as conn:
                for row in conn.execute(
                        text("SELECT id, app_name, state, update_time FROM sessions "
                             "WHERE user_id = :uid AND app_name IN :apps ORDER BY update_time DESC LIMIT :n")
                        .bindparams(bindparam("apps", expanding=True)),
                        {"uid": user_id, "apps": sorted(app_names), "n": limit}):
                    add(*row)
        except Exception as e:
            logger.debug("Recent ADK sessions left out: %s", e)

        session = self.db_client.get_session() if self.db_client else None
        if session:
            try:
                from shared.utils.models import LangGraphSession as lg
                for row in (session.query(lg.id, lg.app_name, lg.state, lg.updated_at)
                            .filter(lg.user_id == user_id, lg.app_name.in_(app_names))
                            .order_by(lg.updated_at.desc()).limit(limit)):
                    add(*row)
            except Exception as e:
                logger.debug("Recent LangGraph sessions left out: %s", e)
            finally:
                session.close()
        return sorted(found, key=lambda s: s["updated_at"], reverse=True)[:limit]

    def _palette(self, ctx: RequestContext) -> Dict[str, Any]:
        """What the command palette jumps to besides the pages: the agents of the workspace,
        to their page for an admin and to the Work Room for a member who may chat with
        them, and the caller's own recent sessions with the agents they may chat with."""
        from urllib.parse import quote
        configs = self._get_all_agent_configs(workspace_id=ctx.workspace_id)
        chat = self._chat_agents(ctx, configs)
        is_admin = ctx.is_admin
        agents = [{
            "name": c["name"],
            "description": c.get("description") or "",
            "project": (c.get("project") or {}).get("name") or "",
            "url": (f"/dashboard/agents/{quote(c['name'], safe='')}" if is_admin
                    else f"/dashboard/workroom?agent={quote(c['name'], safe='')}"),
        } for c in sorted(configs if is_admin else chat, key=lambda c: c["name"].lower())]
        sessions = [{
            "agent": s["app_name"], "title": s["title"], "updated_at": s["updated_at"],
            "url": (f"/dashboard/workroom?agent={quote(s['app_name'], safe='')}"
                    f"&session={quote(s['id'], safe='')}"),
        } for s in self._recent_sessions(ctx.user_id, {c["name"] for c in chat})]
        return {"agents": agents, "sessions": sessions}

    def _agent_page(self, request: Request, ctx: RequestContext, configs: List[Dict[str, Any]],
                    agent: Optional[Dict[str, Any]], source: Optional[Dict[str, Any]]) -> HTMLResponse:
        """The agent page: editing `agent`, or a new agent (a copy of `source` when given)."""
        from shared.utils.workspaces import roles_in_use
        session = self.db_client.get_session() if self.db_client else None
        try:
            roles = roles_in_use(session, ctx.workspace_id) if session else []
        finally:
            if session:
                session.close()
        project_param = request.query_params.get("project_id", "")
        name = agent["name"] if agent else None
        # The apps the agent runs in: its root agents (an app is a root agent), for
        # the Sessions tab
        parents_of = {c["name"]: c.get("parent_agents") or [] for c in configs}
        apps, seen, stack = set(), set(), [name] if name else []
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            above = [p for p in parents_of.get(current, []) if p in parents_of]
            if above:
                stack.extend(above)
            else:
                apps.add(current)
        return self.templates.TemplateResponse(request, "dashboard/agent_page.html", {
            "request": request,
            "page_title": name or "New agent",
            "username": ctx.user_id,
            "is_admin": True,
            "agent": agent,
            "source": source,
            "projects": self._get_all_projects(ctx.workspace_id),
            "default_project_id": int(project_param) if project_param.isdigit() else None,
            # For the parent agents picker
            "agent_names": sorted(c["name"] for c in configs if c["name"] != name),
            "roles": roles,
            "back_to_visual": request.query_params.get("back") == "visual",
            "apps": sorted(apps),
        })

    def _create_project(self, name: str, description: Optional[str], workspace_id: int) -> Dict[str, Any]:
        """Create a new project in the workspace."""
        if not self.db_client:
            raise HTTPException(status_code=500, detail="Database connection failed")
        
        session = self.db_client.get_session()
        if not session:
            raise HTTPException(status_code=500, detail="Database connection failed")
        
        try:
            project = self.Project(name=name.strip(), description=(description or "").strip() or None,
                                   workspace_id=workspace_id)
            session.add(project)
            session.commit()
            session.refresh(project)
            return project.to_dict()
        except IntegrityError:
            session.rollback()
            raise HTTPException(status_code=400, detail="Project name must be unique")
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to create project: {exc}")
        finally:
            session.close()
    
    def _update_project(self, project_id: int, name: str, description: Optional[str],
                        workspace_id: int) -> Dict[str, Any]:
        """Update a project of the workspace."""
        if not self.db_client:
            raise HTTPException(status_code=500, detail="Database connection failed")
        
        session = self.db_client.get_session()
        if not session:
            raise HTTPException(status_code=500, detail="Database connection failed")
        
        try:
            project = project_in_workspace(session, workspace_id, project_id)
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")
            
            project.name = name.strip()
            project.description = (description or "").strip() or None
            session.commit()
            session.refresh(project)
            return project.to_dict()
        except IntegrityError:
            session.rollback()
            raise HTTPException(status_code=400, detail="Project name must be unique")
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to update project: {exc}")
        finally:
            session.close()
    
    def _delete_project(self, project_id: int, workspace_id: int) -> Dict[str, Any]:
        """Delete a project of the workspace and associated agents, stores, triggers,
        memory blocks, keys, integrations, rate limits and eval test cases."""
        if not self.db_client:
            raise HTTPException(status_code=500, detail="Database connection failed")

        session = self.db_client.get_session()
        if not session:
            raise HTTPException(status_code=500, detail="Database connection failed")

        try:
            project = project_in_workspace(session, workspace_id, project_id)
            if not project:
                raise HTTPException(status_code=404, detail="Project not found")

            # 1. Delete Agent Config Versions and Agent Configs in dependency order
            project_agents = session.query(
                self.AgentConfig.id, self.AgentConfig.name
            ).filter(self.AgentConfig.project_id == project_id).all()
            agent_ids = [a.id for a in project_agents]
            # Captured before the agents go: alert rules reference them by name
            agent_names = [a.name for a in project_agents]
            if agent_ids:
                # The accounts people connected to them, before their rows go
                connected_accounts.end_of_agents(session, agent_ids)
                session.query(self.AgentConfigVersion).filter(
                    self.AgentConfigVersion.agent_config_id.in_(agent_ids)
                ).delete(synchronize_session=False)
                session.query(self.AgentConfig).filter(
                    self.AgentConfig.id.in_(agent_ids)
                ).delete(synchronize_session=False)

            # 2. Delete Agent File Search Stores, Documents, and File Search Stores in dependency order
            store_ids = [s.id for s in session.query(self.FileSearchStore.id).filter(
                self.FileSearchStore.project_id == project_id
            ).all()]
            if store_ids:
                session.query(self.AgentFileSearchStore).filter(
                    self.AgentFileSearchStore.store_id.in_(store_ids)
                ).delete(synchronize_session=False)
                session.query(self.FileSearchDocument).filter(
                    self.FileSearchDocument.store_id.in_(store_ids)
                ).delete(synchronize_session=False)
                session.query(self.FileSearchStore).filter(
                    self.FileSearchStore.id.in_(store_ids)
                ).delete(synchronize_session=False)

            # 3. Delete Memory Blocks and their history
            session.query(self.MemoryBlock).filter(
                self.MemoryBlock.project_id == project_id
            ).delete(synchronize_session=False)
            from shared.utils.models import MemoryBlockVersion
            session.query(MemoryBlockVersion).filter(
                MemoryBlockVersion.project_id == project_id
            ).delete(synchronize_session=False)

            # 3b. Delete knowledge sources, their documents and chunks
            from shared.utils.knowledge_store import delete_project_knowledge
            delete_project_knowledge(session, project_id)

            # 4. Delete Widget API Keys
            session.query(self.WidgetApiKey).filter(
                self.WidgetApiKey.project_id == project_id
            ).delete(synchronize_session=False)

            # 5. Delete Agent Triggers
            session.query(self.AgentTrigger).filter(
                self.AgentTrigger.project_id == project_id
            ).delete(synchronize_session=False)

            # 5b. Delete Alert Rules — scoped by (scope, scope_id) strings, so there is
            # no foreign key to cascade and they would otherwise be orphaned
            session.query(self.AlertRule).filter(
                self.AlertRule.scope == 'project',
                self.AlertRule.scope_id == str(project_id)
            ).delete(synchronize_session=False)

            # 5c. Rows tied to the project by id, which would otherwise be left behind.
            # (The ORM's foreign key on channel_integrations, which migrated databases
            # don't have, also refused the delete.)
            from shared.utils.models import ChannelIntegration, RateLimitConfig
            integration_ids = [str(i) for (i,) in session.query(ChannelIntegration.id).filter(
                ChannelIntegration.project_id == project_id)]
            if integration_ids:
                session.query(RateLimitConfig).filter(
                    RateLimitConfig.scope == 'integration',
                    RateLimitConfig.scope_id.in_(integration_ids)
                ).delete(synchronize_session=False)
            session.query(ChannelIntegration).filter(
                ChannelIntegration.project_id == project_id
            ).delete(synchronize_session=False)
            session.query(RateLimitConfig).filter(
                RateLimitConfig.scope == 'project',
                RateLimitConfig.scope_id == str(project_id)
            ).delete(synchronize_session=False)
            # 5d. Rows tied to its agents by name, which a new agent of the same name
            # would inherit: links, budgets, test cases, credentials, conversations
            from shared.utils.agent_cleanup import delete_agent_rows, purge_langgraph_checkpoints
            removed = delete_agent_rows(session, agent_names)

            # 6. Disassociate public wizard sessions (set trial_project_id to NULL)
            session.query(self.WizardSession).filter(
                self.WizardSession.trial_project_id == project_id
            ).update({self.WizardSession.trial_project_id: None}, synchronize_session=False)

            # 7. Delete the Project itself
            session.delete(project)
            session.commit()
            purge_langgraph_checkpoints(removed["langgraph_threads"])
            connected_accounts.after_change()
            return {"success": True}
        except HTTPException:
            session.rollback()
            raise
        except Exception as exc:
            session.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to delete project: {exc}")
        finally:
            session.close()
    
    def _caller_access(self, ctx: RequestContext) -> Optional[Tuple[bool, List[str]]]:
        """caller_access() for the signed-in caller in the current workspace."""
        if ctx.is_platform_admin:
            return True, []
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return None
        try:
            user = session.query(self.User).filter(self.User.user_id == ctx.user_id).first()
            return caller_access(session, user, ctx.workspace_id) if user else None
        finally:
            session.close()

    def _eval_answered_by(self, runs: Dict[int, List[Dict[str, Any]]], agent_name: str,
                          configured_model: Optional[str]) -> Dict[int, Tuple[Optional[str], Optional[str]]]:
        """The model and group that answered each eval run, by test case id, read in a
        session opened after the runs so that it sees the rows they wrote."""
        from shared.utils.eval_playground import answered_by
        if not runs:
            return {}
        session = self.db_client.get_session()
        try:
            return {tc_id: answered_by(session, events, agent_name, configured_model)
                    for tc_id, events in runs.items()}
        except Exception as e:
            logger.warning("Could not tell which model answered the evals of %s: %s", agent_name, e)
            return {tc_id: (None, None) for tc_id in runs}
        finally:
            session.close()

    def _require_in_workspace(self, ctx: RequestContext, *, agent_name: Optional[str] = None,
                              config_id: Optional[int] = None, project_id: Optional[int] = None,
                              version_id: Optional[int] = None, store_name: Optional[str] = None,
                              test_case_id: Optional[int] = None) -> None:
        """404 unless each row named belongs to the caller's workspace, so the answer
        doesn't confirm that another workspace's row exists. An agent name with no
        config (a hardcoded agent) belongs to the installation: it is reached from the
        default workspace, by a platform administrator (agent_workspace_for)."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            found = []
            if agent_name is not None:
                found.append(("Agent", agent_workspace_for(session, agent_name, ctx.is_platform_admin)))
            if config_id is not None:
                found.append(("Agent", config_workspace(session, config_id)))
            if project_id is not None:
                found.append(("Project", workspace_of_project(session, project_id)))
            if version_id is not None:
                found.append(("Version", version_workspace(session, version_id)))
            if store_name is not None:
                found.append(("Store", store_workspace(session, store_name)))
            if test_case_id is not None:
                found.append(("Test case", test_case_workspace(session, test_case_id)))
        finally:
            session.close()
        for what, workspace_id in found:
            if workspace_id != ctx.workspace_id:
                raise HTTPException(status_code=404, detail=f"{what} not found")

    def _require_usable_agent(self, ctx: RequestContext, agent_name: str) -> None:
        """404 unless the agent is one of the caller's workspace that their roles allow,
        as the Work Room offers them."""
        self._require_in_workspace(ctx, agent_name=agent_name)
        config = next((a for a in self._get_all_agent_configs(workspace_id=ctx.workspace_id)
                       if a.get("name") == agent_name), None)
        if config is not None and not roles_allow(self._caller_access(ctx), config.get("allowed_for_roles")):
            raise HTTPException(status_code=404, detail="Agent not found")

    @staticmethod
    def _body_project_id(value: Any) -> int:
        """A project id from a request body: 400 when it isn't a whole number."""
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            value = None
        try:
            return int(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="project_id must be a project's id")

    def _view_workspace(self, ctx: RequestContext, all_workspaces: bool) -> Optional[int]:
        """The workspace a log view reads: the current one, or None for every workspace
        when a platform administrator asks for all of them (all_workspaces=true). 403
        for anyone else who asks."""
        if not all_workspaces:
            return ctx.workspace_id
        if not ctx.is_platform_admin:
            raise HTTPException(status_code=403, detail="Platform administrator access required")
        return None

    def _audit_query(self, session: Any, view: Optional[int], *, actor: Optional[str], action: Optional[str],
                     resource_type: Optional[str], resource_id: Optional[str], date_from: Optional[str],
                     date_to: Optional[str], q: Optional[str]) -> Any:
        """The audit log rows the list and the export filter alike: the view's, the exact
        fields given, the dates (ISO; one that doesn't parse is ignored), and q's words."""
        from datetime import datetime as dt

        from shared.utils.list_query import search
        log = self.AuditLog
        query = session.query(log).filter(*rows_of(log, view))
        for column, value in ((log.actor, actor), (log.action, action), (log.resource_type, resource_type),
                              (log.resource_id, resource_id)):
            if value:
                query = query.filter(column == value)
        for value, after in ((date_from, True), (date_to, False)):
            if not value:
                continue
            try:
                when = dt.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            query = query.filter(log.timestamp >= when if after else log.timestamp <= when)
        return search(query, q, [log.actor, log.action, log.resource_type, log.resource_id,
                                 log.ip_address, log.details])

    def _with_workspaces(self, rows: List[Dict[str, Any]], workspace_ids: List[Optional[int]],
                         view: Optional[int]) -> List[Dict[str, Any]]:
        """In the all-workspaces view (view None), each row with its workspace's id and
        name; a log row with no workspace is the default workspace's (rows_of)."""
        if view is not None:
            return rows
        ids = [workspace_id or DEFAULT_WORKSPACE_ID for workspace_id in workspace_ids]
        session = self.db_client.get_session() if self.db_client else None
        names: Dict[int, str] = {}
        if session:
            from shared.utils.models import Workspace
            try:
                names = dict(session.query(Workspace.id, Workspace.name).filter(Workspace.id.in_(set(ids))))
            finally:
                session.close()
        for row, workspace_id in zip(rows, ids):
            row["workspace_id"] = workspace_id
            row["workspace"] = names.get(workspace_id, f"#{workspace_id}")
        return rows

    def _require_scope_in_workspace(self, ctx: RequestContext, scope: str, scope_id: str) -> None:
        """404 unless a budget's or an alert rule's agent or project is the workspace's.
        A user scope names a person, who may belong to several workspaces; a rule on
        them counts only what they do in this one."""
        if scope == "agent":
            self._require_in_workspace(ctx, agent_name=scope_id)
        elif scope == "project":
            if not scope_id.isdigit():
                raise HTTPException(status_code=404, detail="Project not found")
            self._require_in_workspace(ctx, project_id=int(scope_id))
        elif scope == "integration":
            self._workspace_integration_row(ctx, scope_id)
        elif scope == "app":
            self._require_client_app(ctx, scope_id)

    def _require_client_app(self, ctx: RequestContext, app_id: Any) -> None:
        """404 unless the client app is the workspace's."""
        from shared.utils.models import ClientApp
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=500, detail="Database unavailable")
        try:
            if not str(app_id).isdigit() or not session.query(ClientApp.id).filter(
                    ClientApp.id == int(app_id), ClientApp.workspace_id == ctx.workspace_id).first():
                raise HTTPException(status_code=404, detail="App not found")
        finally:
            session.close()

    def _client_app_usage(self, ctx: RequestContext, app_id: int) -> Any:
        """What the users of the workspace's client app did together (blocking)."""
        from shared.utils.rate_limit_service import get_rate_limit_service
        self._require_client_app(ctx, app_id)
        return get_rate_limit_service().get_app_usage(app_id, ctx.workspace_id)

    def _workspace_integration_row(self, ctx: RequestContext, integration_id: Any) -> Any:
        """The channel integration, detached, if it is the workspace's; 404 otherwise."""
        from shared.utils.models import ChannelIntegration
        from shared.utils.workspaces import in_projects_of
        if not str(integration_id).isdigit():
            raise HTTPException(status_code=404, detail="Integration not found")
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=500, detail="Database unavailable")
        try:
            integration = session.query(ChannelIntegration).filter(
                ChannelIntegration.id == int(integration_id),
                *in_projects_of(ChannelIntegration.project_id, ctx.workspace_id)).first()
            if integration is None:
                raise HTTPException(status_code=404, detail="Integration not found")
            session.expunge(integration)
            return integration
        finally:
            session.close()

    def _integration_usage(self, ctx: RequestContext, integration_id: int) -> Any:
        """What the people of the workspace's integration did together (blocking)."""
        from shared.utils.channels import adapter_for
        from shared.utils.rate_limit_service import get_rate_limit_service
        integration = self._workspace_integration_row(ctx, integration_id)
        adapter = adapter_for(integration.platform)
        prefix = adapter.user_id({"agent_name": integration.agent_name, "team_id": integration.team_id}, "") \
            if adapter else ""
        return get_rate_limit_service().get_integration_usage(integration.id, prefix, ctx.workspace_id)

    def _workspace_trigger(self, session: Session, ctx: RequestContext, trigger_id: int) -> Any:
        """The trigger, if its project is the caller's workspace's; 404 otherwise."""
        trigger = session.query(self.AgentTrigger).filter(
            self.AgentTrigger.id == trigger_id,
            *in_projects_of(self.AgentTrigger.project_id, ctx.workspace_id)).first()
        if not trigger:
            raise HTTPException(status_code=404, detail="Trigger not found")
        return trigger

    def _name_unavailable(self, session: Session, name: str, workspace_id: Optional[int],
                          platform_admin: bool) -> bool:
        """True if a new agent may not take this name, though no agent has it: it has a
        folder in agents/ (unless the caller is a platform administrator), or, for an
        agent outside the default workspace, rows are left under it
        (agent_cleanup.left_behind), which the agent would inherit."""
        if not platform_admin and has_code_folder(self.project_root / "agents", name):
            return True
        if workspace_id not in (None, DEFAULT_WORKSPACE_ID):
            from shared.utils.agent_cleanup import left_behind
            return left_behind(session, name)
        return False

    def _free_agent_name(self, base: str) -> str:
        """base, or base_2, base_3, ...: the first that no agent has, with no folder in
        agents/ and no rows left under it. Stricter than _check_agent_names, which lets a
        platform administrator or the default workspace take such a name: nobody chose
        this one, and the agent would run the folder's code or inherit the rows."""
        from itertools import count
        from shared.utils.agent_cleanup import left_behind
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            name = base
            for number in count(2):
                if not (session.query(self.AgentConfig.id).filter(self.AgentConfig.name == name).first()
                        or has_code_folder(self.project_root / "agents", name)
                        or left_behind(session, name)):
                    return name
                name = f"{base}_{number}"
        finally:
            session.close()

    def _check_agent_names(self, ctx: RequestContext, name: str, parents: List[str],
                           config_id: Optional[int] = None) -> None:
        """D1: an agent name is unique across the installation, and parent_agents name
        agents of the same workspace. 409 or 400; neither says which workspace. For a
        caller who is no platform administrator, a name with a folder in agents/ is
        taken too: the agent would run that folder's code (platform_only.py). So is,
        outside the default workspace, a name with rows left under it (_name_unavailable).

        A new name must be one ADK accepts (is_agent_name), 400 otherwise: the name
        becomes a folder under agents/ and a LIKE pattern. An agent keeps the name it has."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            current = session.query(self.AgentConfig.name).filter(
                self.AgentConfig.id == config_id).scalar() if config_id else None
            if name != current and not is_agent_name(name):
                raise HTTPException(status_code=400, detail=(
                    "An agent name starts with a letter or an underscore and holds only "
                    "letters, digits and underscores"))
            taken = session.query(self.AgentConfig.id).filter(
                self.AgentConfig.name == name, self.AgentConfig.id != config_id).first()
            if not taken and name != current:
                taken = self._name_unavailable(session, name, ctx.workspace_id, ctx.is_platform_admin)
            outside = agents_outside(session, ctx.workspace_id, parents,
                                     is_platform_admin=ctx.is_platform_admin)
        finally:
            session.close()
        if taken:
            raise HTTPException(status_code=409, detail="This name is taken")
        if outside:
            raise HTTPException(status_code=400,
                                detail=f"Not an agent of this workspace: {', '.join(outside)}")

    @staticmethod
    def _keep_hidden_values(config: Dict[str, Any], stored: Optional[Dict[str, Any]]) -> None:
        """Put back what a masked config hides (config_secrets.py); 400 when it can't be."""
        try:
            config_secrets.require_config(config, stored)
        except config_secrets.HiddenValue as e:
            raise HTTPException(status_code=400, detail=str(e))

    def _refuse_graph_nodes_outside(self, ctx: RequestContext, config: Dict[str, Any],
                                    stored: Optional[Dict[str, Any]] = None) -> None:
        """400 when a graph agent's planner_config names an agent of another workspace as a
        node: the graph would run it (agent_manager's resolve_node refuses it too)."""
        agent_type = (config.get("type") or (stored or {}).get("type") or "").lower()
        if agent_type != "graph":
            return
        names = graph_node_names(config.get("planner_config"))
        if not names:
            return
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            outside = agents_of_other_workspaces(session, ctx.workspace_id, names)
        finally:
            session.close()
        if outside:
            raise HTTPException(status_code=400,
                                detail=f"Not an agent of this workspace: {', '.join(outside)}")

    @staticmethod
    def _refuse_bad_approval_config(config: Dict[str, Any]) -> None:
        """400 when the tool_config's require_confirmation doesn't validate (approval_config.py)."""
        from shared.utils.approval_config import validate
        errors = validate(config.get("tool_config"))
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))

    @staticmethod
    def _refuse_bad_mcp_auth(config: Dict[str, Any]) -> None:
        """400 when an MCP server people sign in to (connected_accounts.py) doesn't validate."""
        errors = connected_accounts.settings_errors(config.get("mcp_servers_config"))
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))

    @staticmethod
    def _refuse_bad_memory_settings(config: Dict[str, Any]) -> None:
        """400 when the tool_config's memory settings (person_memory.py) or conversation
        settings (conversation_retention.py) don't validate."""
        from shared.utils import conversation_retention, person_memory
        errors = (person_memory.settings_errors(config.get("tool_config"))
                  + conversation_retention.settings_errors(config.get("tool_config")))
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))

    def _due_conversations(self, session: Session, kept: List[Any]) -> int:
        """How many conversations the next retention passes delete with these times
        (conversation_retention.Kept). 503 when a session database doesn't answer: a
        count that is missing must not read as none."""
        from datetime import timezone
        from shared.utils.conversation_retention import Store
        kept = [k for k in kept if k.days]
        if not kept:
            return 0
        try:
            store = Store(session, self._adk_session_engine(), datetime.now(timezone.utc))
            return sum(store.count(k.app_name, k.days) for k in kept)
        except Exception as e:
            logger.error("Conversations due could not be counted: %s", e)
            raise HTTPException(status_code=503, detail="The conversations could not be counted; try again")

    @contextmanager
    def _conversation_store(self) -> Iterator[Any]:
        """Both runtimes' conversations (conversation_retention.Store). 503 when a session
        database doesn't answer: one that is missing must not read as empty."""
        from datetime import timezone
        from shared.utils.conversation_retention import Store
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            yield Store(session, self._adk_session_engine(), datetime.now(timezone.utc))
        except SQLAlchemyError as e:
            logger.error("Conversations could not be read: %s", type(e).__name__)
            raise HTTPException(status_code=503, detail="The conversations could not be read; try again")
        finally:
            session.close()

    @staticmethod
    def _agents_with_conversations(ctx: RequestContext, store: Any, view: Optional[int]) -> List[str]:
        """The agents with conversations in the workspace, or in every one for None."""
        names = store.app_names()
        outside = agents_outside(store.session, view, names,
                                 is_platform_admin=ctx.is_platform_admin) if view is not None else []
        return [name for name in names if name not in outside]

    @staticmethod
    def _ask_to_confirm(due: int, to: str = "save") -> JSONResponse:
        noun = "conversation is" if due == 1 else "conversations are"
        return JSONResponse(status_code=409, content={
            "detail": f"{due} {noun} older than that and would be deleted for good. Confirm to {to}.",
            "conversations_to_delete": due})

    def _confirm_retention(self, ctx: RequestContext, config_id: Optional[int], config_data: Dict[str, Any],
                           confirm: Optional[bool]) -> Optional[JSONResponse]:
        """Before an agent is saved: a 409 that says how many conversations its time would
        delete, unless confirm is true; else None, with the time marked as confirmed in
        config_data. A save that neither changes the time nor asks (confirm is None)
        leaves one that waits for a confirmation as it is."""
        from shared.utils import conversation_retention as retention
        setting = retention.setting_of(config_data.get("tool_config"))
        session = self.db_client.get_session()
        try:
            default = retention.workspace_default(session, ctx.workspace_id)
            agent = session.get(self.AgentConfig, config_id) if config_id is not None else None
            now = retention.days_in_force(agent, default) if agent else default
            wanted = retention.days_of(setting, default)
            # A new agent may take the name of one whose conversations are still there
            name = agent.name if agent else config_data["name"]
            due = 0
            if retention.is_shorter(wanted, now) and not confirm:
                due = self._due_conversations(session, [retention.Kept(name, wanted, ctx.workspace_id)])
            if due and agent and confirm is None and retention.setting_of(agent.tool_config) == setting:
                return None
        finally:
            session.close()
        if due:
            return self._ask_to_confirm(due)
        config_data["conversation_retention_confirmed"] = None if setting is None else str(setting)
        return None

    def _refuse_unknown_skills(self, ctx: RequestContext, config: Dict[str, Any]) -> None:
        """400 when the tool_config's skills is not a list of names of the workspace's skills."""
        from shared.utils import skills
        from shared.utils.tools import skill_tools
        errors = skill_tools.validate(config.get("tool_config"))
        if errors:
            raise HTTPException(status_code=400, detail="; ".join(errors))
        names = skill_tools.skill_names(config.get("tool_config"))
        session = self.db_client.get_session() if names and self.db_client else None
        if not session:
            return
        try:
            unknown = skills.missing(session, ctx.workspace_id, names)
        finally:
            session.close()
        if unknown:
            raise HTTPException(status_code=400, detail=f"skills: the workspace has no skill named {', '.join(unknown)}")

    def _decides_by_role(self, ctx: RequestContext) -> bool:
        """Whether a member who is no admin decides some of the workspace's approval
        requests by an agent role (approval_service.decides_by_role)."""
        from shared.utils.approval_service import decides_by_role
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return False
        try:
            return decides_by_role(session, ctx.workspace_id, ctx.user_id)
        finally:
            session.close()

    def _refuse_bad_group(self, config: Dict[str, Any], stored: Optional[Dict[str, Any]] = None) -> None:
        """400 when the model group the config names can't be used (model_groups.py)."""
        from shared.utils.model_groups import save_refusal
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return
        try:
            refusal = save_refusal(session, config, stored)
        finally:
            session.close()
        if refusal:
            raise HTTPException(status_code=400, detail=refusal)

    def _refuse_platform_only(self, ctx: RequestContext, config: Dict[str, Any],
                              before: Optional[Dict[str, Any]] = None) -> None:
        """403 when a caller who is no platform administrator gives an agent a feature
        that runs code on the server or reads its environment, which it didn't have
        (shared/utils/platform_only.py)."""
        if ctx.is_platform_admin:
            return
        added = features_added(config, before)
        if added:
            raise HTTPException(status_code=403, detail=(
                f"Only a platform administrator can give an agent {', '.join(sorted(added))}"))

    def _is_hardcoded(self, agent_name: str) -> bool:
        """True for an agent with no config, or one whose config is marked hardcoded."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            hardcoded = session.query(self.AgentConfig.hardcoded).filter(
                self.AgentConfig.name == agent_name).first()
            return hardcoded is None or bool(hardcoded[0])
        finally:
            session.close()

    def _version_snapshot(self, config_id: int, version_id: int) -> Dict[str, Any]:
        """The config a version of the agent holds; {} for no such version."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            version = session.query(self.AgentConfigVersion).filter(
                self.AgentConfigVersion.id == version_id,
                self.AgentConfigVersion.agent_config_id == config_id).first()
            return version.get_snapshot() if version else {}
        finally:
            session.close()

    def _agent_config_dict(self, config_id: int) -> Optional[Dict[str, Any]]:
        """The agent config's columns, the key unmasked, or None."""
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            raise HTTPException(status_code=503, detail="Database unavailable")
        try:
            config = session.query(self.AgentConfig).filter(self.AgentConfig.id == config_id).first()
            return config.to_dict() if config else None
        finally:
            session.close()

    def _get_all_agent_configs(self, project_id: Optional[int] = None,
                               workspace_id: Optional[int] = None) -> List[Dict[str, Any]]:
        """Get agent configurations from database, optionally filtered by project and
        workspace."""
        if not self.db_client:
            return []
        
        session = self.db_client.get_session()
        if not session:
            return []
        
        try:
            query = session.query(self.AgentConfig)
            if workspace_id is not None:
                query = query.join(self.Project, self.AgentConfig.project_id == self.Project.id).filter(
                    self.Project.workspace_id == workspace_id)
            if project_id is not None:
                query = query.filter(self.AgentConfig.project_id == project_id)
            configs = query.all()
            result = []
            for config in configs:
                # Pages embed this list and the API returns it, to any signed-in user
                config_dict = mask_config_secrets(config.to_dict())
                # Always use the database object's ID directly to ensure it's correct
                # This prevents any issues where to_dict() might return wrong ID
                db_id = config.id
                config_dict['id'] = db_id
                
                # Verify the ID is valid (should be an integer)
                if not isinstance(db_id, int):
                    print(f"Warning: Agent '{config_dict.get('name', 'unknown')}' has non-integer ID: {db_id} (type: {type(db_id)})")
                    # Try to convert to int if it's a numeric string
                    try:
                        config_dict['id'] = int(db_id)
                    except (ValueError, TypeError):
                        print(f"Error: Agent '{config_dict.get('name')}' has invalid ID: {db_id}. Cannot convert to integer.")
                        # Skip this config or use a fallback?
                        continue
                
                # Ensure project metadata is serialized for the frontend
                project = config.project.to_dict() if getattr(config, "project", None) else None
                config_dict['project'] = project
                # Normalize parent agents to list
                if isinstance(config_dict.get('parent_agents'), str):
                    try:
                        config_dict['parent_agents'] = json.loads(config_dict['parent_agents']) if config_dict['parent_agents'] else []
                    except json.JSONDecodeError:
                        pass
                result.append(config_dict)
            return result
        except Exception as e:
            print(f"Error getting agent configs: {e}")
            import traceback
            traceback.print_exc()
            return []
        finally:
            session.close()
    
    def _get_schema_migrations(self) -> List[Dict[str, Any]]:
        """Get all schema migrations."""
        if not self.db_client:
            return []
        
        session = self.db_client.get_session()
        if not session:
            return []
        
        try:
            from sqlalchemy import text
            # Query the schema_migrations table directly with explicit column names
            result = session.execute(text("""
                SELECT id, version, name, applied_at, checksum 
                FROM schema_migrations 
                ORDER BY version
            """))
            migrations = []
            for row in result:
                migrations.append({
                    'id': row[0],
                    'version': row[1],
                    'name': row[2],
                    'applied_at': str(row[3]) if row[3] else None,
                    'checksum': row[4] or ""
                })
            return migrations
        except Exception as e:
            print(f"Error getting schema migrations: {e}")
            return []
        finally:
            session.close()
    
    # The most rows GET /dashboard/api/usage/logs/export answers, the newest of the period
    USAGE_EXPORT_MAX_ROWS = 10000
    USAGE_EXPORT_COLUMNS = ("timestamp", "request_id", "user_id", "origin", "agent_name", "model_name",
                            "model_group", "prompt_tokens", "response_tokens", "cost_usd", "status")

    def _visible_usage_logs(self, ctx: RequestContext, view: Optional[int], hours: int, limit: int,
                            page: int = 1, agent_name: Optional[str] = None) -> Dict[str, Any]:
        """The token usage logs the caller may see, as the Raw Data table and its export
        show them alike: a member's own, everyone's for an admin, of the `view`'s
        workspace (_view_workspace)."""
        result = self._get_token_usage_logs(hours, limit, page,
                                            user_id=None if ctx.is_admin else ctx.user_id,
                                            workspace_id=view, agent_name=agent_name)
        if "logs" in result:
            self._with_workspaces(result["logs"], [log["workspace_id"] for log in result["logs"]], view)
        return result

    @staticmethod
    def _csv_cell(value: Any) -> Any:
        """A CSV cell a spreadsheet shows as it is: a text that it would run as a formula
        gets a ' in front. Numbers stay numbers, and None is an empty cell."""
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
            return f"'{value}"
        return value

    # The longest period whose usage is also given by the hour
    USAGE_BY_HOUR_MAX_HOURS = 24 * 31

    def _get_token_usage_logs(self, hours: int = 24, limit: int = 100, page: int = 1,
                              user_id: Optional[str] = None,
                              workspace_id: Optional[int] = None,
                              agent_name: Optional[str] = None) -> Dict[str, Any]:
        """Get paginated token usage logs, only `user_id`'s, `workspace_id`'s and
        `agent_name`'s when they are given. With `agent_name`, also what the agent
        page's Usage tab shows of the whole period: `by_model`, its calls, tokens and
        cost per model, and on the first page of a period up to USAGE_BY_HOUR_MAX_HOURS
        `by_hour`, the tokens and cost per model and hour, in UTC as they are stored."""
        if not self.db_client:
            return {"error": "Database connection failed"}
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        try:
            from sqlalchemy import func
            from datetime import datetime, timedelta
            
            # Calculate time threshold
            time_threshold = datetime.now() - timedelta(hours=hours)
            
            in_window = [self.TokenUsageLog.timestamp >= time_threshold]
            if user_id is not None:
                in_window.append(self.TokenUsageLog.user_id == user_id)
            if agent_name is not None:
                in_window.append(self.TokenUsageLog.agent_name == agent_name)
            in_window.extend(rows_of(self.TokenUsageLog, workspace_id))

            # Get total count
            total_count = session.query(func.count(self.TokenUsageLog.id)).filter(
                *in_window
            ).scalar()
            
            # Calculate pagination
            total_pages = (total_count + limit - 1) // limit  # Ceiling division
            offset = (page - 1) * limit
            
            # Get paginated logs
            logs = session.query(self.TokenUsageLog).filter(
                *in_window
            ).order_by(
                self.TokenUsageLog.timestamp.desc()
            ).offset(offset).limit(limit).all()
            
            by_model = by_hour = None
            if agent_name is not None:
                usage = self.TokenUsageLog
                if page == 1 and hours <= self.USAGE_BY_HOUR_MAX_HOURS:
                    day, hour = func.date(usage.timestamp), func.extract('hour', usage.timestamp)
                    # func.date() gives a str on SQLite and a date on PostgreSQL/MySQL
                    by_hour = [{
                        "date": str(row.day),
                        "hour": int(row.hour),
                        "model_name": row.model_name,
                        "prompt_tokens": int(row.prompt_tokens or 0),
                        "response_tokens": int(row.response_tokens or 0),
                        "cost_usd": float(row.cost_usd) if row.cost_usd is not None else None,
                    } for row in session.query(
                        day.label("day"), hour.label("hour"), usage.model_name,
                        func.sum(usage.prompt_tokens).label("prompt_tokens"),
                        func.sum(usage.response_tokens).label("response_tokens"),
                        func.sum(usage.cost_usd).label("cost_usd"),
                    ).filter(*in_window).group_by(day, hour, usage.model_name).order_by(day, hour).all()]
                by_model = [{
                    "model_name": row.model_name,
                    "calls": row.calls,
                    "prompt_tokens": int(row.prompt_tokens or 0),
                    "response_tokens": int(row.response_tokens or 0),
                    "cost_usd": float(row.cost_usd) if row.cost_usd is not None else None,
                } for row in session.query(
                    usage.model_name, func.count(usage.id).label("calls"),
                    func.sum(usage.prompt_tokens).label("prompt_tokens"),
                    func.sum(usage.response_tokens).label("response_tokens"),
                    func.sum(usage.cost_usd).label("cost_usd"),
                ).filter(*in_window).group_by(usage.model_name).order_by(func.count(usage.id).desc()).all()]

            result = {
                "logs": [{
                    'id': log.id,
                    'request_id': log.request_id,
                    'session_id': log.session_id,
                    'user_id': log.user_id,
                    'agent_name': log.agent_name,
                    'model_name': log.model_name,
                    'prompt_tokens': log.prompt_tokens,
                    'response_tokens': log.response_tokens,
                    'thoughts_tokens': log.thoughts_tokens,
                    'tool_use_tokens': log.tool_use_tokens,
                    'status': log.status,
                    'error_description': log.error_description,
                    'timestamp': log.timestamp.isoformat() if log.timestamp else None,
                    'cost_usd': log.cost_usd,
                    'model_group': log.model_group,
                    'origin': log.origin,
                    'workspace_id': log.workspace_id,
                } for log in logs],
                "total_records": total_count,
                "current_page": page,
                "total_pages": total_pages,
                "page_size": limit
            }
            if by_model is not None:
                result["by_model"] = by_model
            if by_hour is not None:
                result["by_hour"] = by_hour
            return result
        except Exception as e:
            print(f"Error getting usage logs: {e}")
            return {"error": str(e)}
        finally:
            session.close()

    def _traces_in_workspace(self, session: Session, spans: List[Dict[str, Any]],
                             workspace_id: Optional[int], is_platform_admin: bool) -> Set[str]:
        """The ids of the traces among `spans` that are the workspace's. A trace whose
        spans record a workspace (mate.workspace.id, set when a model call starts) is
        that workspace's, whatever names it holds: a name may have passed to another
        workspace since, and a runtime sub-agent's has no config. A trace that records
        none is the default workspace's, unless it names an agent of another one:
        traces from before 2.0, of hardcoded agents, and of turns that never reached a
        model. One that names an agent with no config is a platform administrator's
        only (agents_outside). None keeps every trace."""
        from shared.utils.tracing.genai_attributes import MATE_WORKSPACE_ID
        from shared.utils.tracing.replay import AGENT_ATTRS
        named: Dict[str, Set[str]] = {}
        recorded: Dict[str, Set[str]] = {}
        for span in spans:
            agents = named.setdefault(span["trace_id"], set())
            agents.update(str(span["attributes"][key]) for key in AGENT_ATTRS
                          if span["attributes"].get(key))
            if span["attributes"].get(MATE_WORKSPACE_ID) is not None:
                recorded.setdefault(span["trace_id"], set()).add(
                    str(span["attributes"][MATE_WORKSPACE_ID]))
        if workspace_id is None:
            return set(named)
        unrecorded = {trace: agents for trace, agents in named.items() if trace not in recorded}
        keep = {trace for trace, workspaces in recorded.items() if workspaces == {str(workspace_id)}}
        if workspace_id == DEFAULT_WORKSPACE_ID and unrecorded:
            outside = set(agents_outside(session, workspace_id,
                                         sorted(set().union(*unrecorded.values())),
                                         is_platform_admin=is_platform_admin))
            keep |= {trace for trace, agents in unrecorded.items() if not agents & outside}
        return keep

    def _get_traces(self, hours: int = 24, limit: int = 50, trace_id: Optional[str] = None,
                    workspace_id: Optional[int] = None,
                    is_platform_admin: bool = False,
                    agent_name: Optional[str] = None) -> Dict[str, Any]:
        """Get traces from trace_spans table. Returns list of traces with span trees,
        only `workspace_id`'s when it is given, and only those with a span of
        `agent_name` when that is (the agent page's Traces tab)."""
        if not self.db_client:
            return {"traces": [], "error": "Database connection failed"}

        session = self.db_client.get_session()
        if not session:
            return {"traces": [], "error": "Database connection failed"}

        try:
            from sqlalchemy import text
            from datetime import datetime, timedelta

            time_threshold = datetime.now() - timedelta(hours=hours)

            def _parse_attrs(attrs):
                if not attrs:
                    return {}
                if isinstance(attrs, dict):  # PostgreSQL's driver returns JSONB already parsed
                    return attrs
                try:
                    return json.loads(attrs)
                except (json.JSONDecodeError, TypeError):
                    return {}

            def _in_workspace(rows: List[Any]) -> List[Any]:
                if workspace_id is None:
                    return rows
                keep = self._traces_in_workspace(session, [
                    {"trace_id": r[0], "attributes": _parse_attrs(r[8])} for r in rows], workspace_id,
                    is_platform_admin)
                return [r for r in rows if r[0] in keep]

            if trace_id:
                rows = session.execute(
                    text("""
                        SELECT trace_id, span_id, parent_span_id, name, kind, start_time, end_time, duration_ms, attributes, status, error_message
                        FROM trace_spans WHERE trace_id = :tid AND start_time >= :threshold
                        ORDER BY start_time ASC
                    """),
                    {"tid": trace_id, "threshold": time_threshold},
                ).fetchall()
                rows = _in_workspace(rows)
            else:
                # Fetch all spans in time range, group by trace_id, take top N traces by most recent
                rows = session.execute(
                    text("""
                        SELECT trace_id, span_id, parent_span_id, name, kind, start_time, end_time, duration_ms, attributes, status, error_message
                        FROM trace_spans
                        WHERE start_time >= :threshold
                        ORDER BY start_time DESC
                    """),
                    {"threshold": time_threshold},
                ).fetchall()
                rows = _in_workspace(rows)
                if agent_name:
                    from shared.utils.tracing.replay import AGENT_ATTRS
                    named = {r[0] for r in rows
                             if any(_parse_attrs(r[8]).get(key) == agent_name for key in AGENT_ATTRS)}
                    rows = [r for r in rows if r[0] in named]
                # Build trace_id -> max(start_time) to sort traces, keep top N
                trace_max_time = {}
                for r in rows:
                    tid, _, _, _, _, st, _, _, _, _, _ = r
                    if tid not in trace_max_time or (st and (not trace_max_time[tid] or st > trace_max_time[tid])):
                        trace_max_time[tid] = st
                sorted_traces = sorted(
                    trace_max_time.keys(),
                    key=lambda t: trace_max_time[t] if trace_max_time[t] else time_threshold,
                    reverse=True,
                )[:limit]
                keep = set(sorted_traces)
                rows = [r for r in rows if r[0] in keep]

            # Group by trace_id and build span list
            def _ts(val):
                if val is None:
                    return None
                if hasattr(val, "isoformat"):
                    return val.isoformat()
                return str(val)

            traces = {}
            for row in rows:
                tid, sid, pid, name, kind, st, et, dur, attrs, status, err = row
                span_data = {
                    "span_id": sid,
                    "parent_span_id": pid,
                    "name": name,
                    "kind": kind,
                    "start_time": _ts(st),
                    "end_time": _ts(et),
                    "duration_ms": dur,
                    "attributes": _parse_attrs(attrs),
                    "status": status,
                    "error_message": err,
                }
                if tid not in traces:
                    traces[tid] = {"trace_id": tid, "spans": [], "latest_start": None}
                traces[tid]["spans"].append(span_data)
                if st:
                    prev = traces[tid]["latest_start"]
                    traces[tid]["latest_start"] = st if prev is None else (st if st > prev else prev)

            # Compute root span and total duration per trace, sort by latest activity
            result = []
            for tid, data in traces.items():
                spans = data["spans"]
                root = next((s for s in spans if not s["parent_span_id"]), spans[0] if spans else None)
                total_dur = max((s["duration_ms"] or 0) for s in spans) if spans else 0
                result.append({
                    "trace_id": tid,
                    "root_name": root["name"] if root else "unknown",
                    "root_duration_ms": root.get("duration_ms") if root else 0,
                    "total_duration_ms": total_dur,
                    "span_count": len(spans),
                    "spans": spans,
                    "_latest_start": data["latest_start"],
                })
            result.sort(key=lambda t: (t["_latest_start"] or time_threshold), reverse=True)
            for t in result:
                t.pop("_latest_start", None)
            return {"traces": result}
        except Exception as e:
            logger.warning("Error getting traces (trace_spans table may not exist): %s", e)
            return {"traces": [], "error": str(e)}
        finally:
            session.close()

    # Session ids are generated (uuids); anything else is refused before it reaches LIKE.
    _REPLAY_SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

    @staticmethod
    def _span_attributes_as_text(session) -> str:
        """SQL for trace_spans.attributes as text: JSONB on PostgreSQL and JSON on MySQL take no LIKE."""
        dialect = session.get_bind().dialect.name
        if dialect == "postgresql":
            return "CAST(attributes AS TEXT)"
        if dialect == "mysql":
            return "CAST(attributes AS CHAR)"
        return "attributes"

    def _replay_spans(self, session, where: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Spans matching `where`, as the dicts shared.utils.tracing.replay works on.

        `where` is a fixed SQL fragment from this class; `{attributes_text}` in it is
        replaced with the attributes column as text. Values only go in as bind params.
        """
        from sqlalchemy import text, bindparam
        where = where.format(attributes_text=self._span_attributes_as_text(session))
        query = text(
            "SELECT trace_id, span_id, parent_span_id, name, start_time, end_time, attributes, status, error_message "
            f"FROM trace_spans WHERE {where}"
        )
        if "tids" in params:
            query = query.bindparams(bindparam("tids", expanding=True))
        spans = []
        for tid, sid, pid, name, st, et, attrs, status, err in session.execute(query, params).fetchall():
            # PostgreSQL's driver returns JSONB already parsed; SQLite returns text
            try:
                parsed = attrs if isinstance(attrs, dict) else (json.loads(attrs) if attrs else {})
            except (json.JSONDecodeError, TypeError):
                parsed = {}
            spans.append({
                "trace_id": tid, "span_id": sid, "parent_span_id": pid, "name": name,
                "start_time": st, "end_time": et, "attributes": parsed if isinstance(parsed, dict) else {},
                "status": status, "error_message": err,
            })
        return spans

    def _list_replay_sessions(self, hours: int = 24, limit: int = 50,
                              project_id: Optional[int] = None,
                              workspace_id: Optional[int] = None,
                              is_platform_admin: bool = False) -> Dict[str, Any]:
        """Sessions with traced turns in the last `hours`, most recent first.

        With `project_id`, only sessions in which an agent of that project ran, so the
        Visual Builder offers only what it can draw. With `workspace_id`, only the
        workspace's traces.
        """
        from datetime import timedelta
        from shared.utils.tracing.replay import AGENT_ATTRS, session_of, to_datetime
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return {"sessions": [], "error": "Database connection failed"}
        try:
            project_agents = None
            if project_id is not None:
                from sqlalchemy import text
                project_agents = {row[0] for row in session.execute(
                    text("SELECT name FROM agents_config WHERE project_id = :pid"), {"pid": project_id})}
            # The workspace check needs the spans that record a workspace too: the
            # inference span carries mate.workspace.id, not the conversation id
            spans = self._replay_spans(
                session, "start_time >= :threshold AND ({attributes_text} LIKE :pat "
                         "OR {attributes_text} LIKE :workspace)",
                {"threshold": datetime.now() - timedelta(hours=hours), "pat": "%gen_ai.conversation.id%",
                 "workspace": "%mate.workspace.id%"},
            )
            if workspace_id is not None:
                keep = self._traces_in_workspace(session, spans, workspace_id, is_platform_admin)
                spans = [s for s in spans if s["trace_id"] in keep]
            found: Dict[str, Dict[str, Any]] = {}
            for s in spans:
                sid = session_of(s)
                if not sid:
                    continue
                entry = found.setdefault(sid, {"session_id": sid, "traces": set(), "agents": set(), "last": None})
                entry["traces"].add(s["trace_id"])
                for key in AGENT_ATTRS:
                    if s["attributes"].get(key):
                        entry["agents"].add(str(s["attributes"][key]))
                st = to_datetime(s["start_time"])
                if st and (entry["last"] is None or st > entry["last"]):
                    entry["last"] = st
            if project_agents is not None:
                found = {sid: e for sid, e in found.items() if e["agents"] & project_agents}
            ordered = sorted(found.values(), key=lambda e: e["last"].timestamp() if e["last"] else 0,
                             reverse=True)[:limit]
            return {"sessions": [{
                "session_id": e["session_id"],
                "turns": len(e["traces"]),
                "agents": sorted(e["agents"]),
                "last_activity": e["last"].isoformat() if e["last"] else None,
            } for e in ordered]}
        except Exception as e:
            logger.warning("Error listing replay sessions (trace_spans table may not exist): %s", e)
            return {"sessions": [], "error": "Could not read traces; see the server log"}
        finally:
            session.close()

    def _replay_agent_configs(self, session, agents: Dict[str, Any]) -> Dict[str, Any]:
        """Per agent in a replay: its config id, to open its version history, and its
        latest version, to tell a run on an older one."""
        from sqlalchemy import func
        names = list(agents)
        if not names:
            return {}
        rows = session.query(self.AgentConfig.name, self.AgentConfig.id).filter(
            self.AgentConfig.name.in_(names)).all()
        ids = {name: config_id for name, config_id in rows}
        latest = dict(session.query(
            self.AgentConfigVersion.agent_config_id, func.max(self.AgentConfigVersion.version_number),
        ).filter(self.AgentConfigVersion.agent_config_id.in_(list(ids.values()) or [-1]))
            .group_by(self.AgentConfigVersion.agent_config_id).all())
        return {name: {"config_id": config_id, "latest_version": latest.get(config_id)}
                for name, config_id in ids.items()}

    def _get_session_replay(self, session_id: str, hours: int = 168,
                            workspace_id: Optional[int] = None,
                            is_platform_admin: bool = False) -> Dict[str, Any]:
        """Every traced turn of one session, built into a replay timeline; only the
        workspace's turns when `workspace_id` is given."""
        from datetime import timedelta
        from shared.utils.tracing.replay import build_replay, session_of
        if not self._REPLAY_SESSION_ID.match(session_id or ""):
            raise HTTPException(status_code=400, detail="Invalid session id")
        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return {"session_id": session_id, "turns": [], "error": "Database connection failed"}
        try:
            # LIKE narrows the scan; the exact match is checked on the parsed attributes.
            candidates = self._replay_spans(
                session, "start_time >= :threshold AND {attributes_text} LIKE :pat",
                {"threshold": datetime.now() - timedelta(hours=hours), "pat": f"%{session_id}%"},
            )
            trace_ids = sorted({s["trace_id"] for s in candidates if session_of(s) == session_id})
            if not trace_ids:
                return {"session_id": session_id, "turns": []}
            spans = self._replay_spans(session, "trace_id IN :tids", {"tids": trace_ids})
            if workspace_id is not None:
                keep = self._traces_in_workspace(session, spans, workspace_id, is_platform_admin)
                spans = [s for s in spans if s["trace_id"] in keep]
                if not spans:
                    return {"session_id": session_id, "turns": []}
            replay = build_replay(session_id, spans)
            try:
                replay["agent_configs"] = self._replay_agent_configs(session, replay["timeline"]["agents"])
            except Exception as e:
                # The replay still plays without the links to version history
                logger.warning("Could not read the replayed agents' versions: %s", e)
                replay["agent_configs"] = {}
            return replay
        except HTTPException:
            raise
        except Exception as e:
            logger.warning("Error building session replay: %s", e)
            return {"session_id": session_id, "turns": [], "error": "Could not read traces; see the server log"}
        finally:
            session.close()

    def _create_user(self, user_id: str, roles: List[str]) -> bool:
        """Create a new user."""
        if not self.db_client:
            return False
        
        session = self.db_client.get_session()
        if not session:
            return False
        
        try:
            import json
            user = self.User(user_id=user_id, roles=json.dumps(roles))
            session.add(user)
            session.commit()
            return True
        except Exception as e:
            print(f"Error creating user: {e}")
            session.rollback()
            return False
        finally:
            session.close()
    
    def _update_user(self, user_id: str, roles: List[str], profile_data: Optional[str] = None) -> bool:
        """Update user roles and profile data."""
        if not self.user_service:
            return False
        
        try:
            # Update roles
            roles_success = self.user_service.update_user_roles(user_id, roles)
            
            # Update profile data if provided
            if profile_data is not None:
                profile_success = self.user_service.update_user_profile(user_id, profile_data)
                return roles_success and profile_success
            
            return roles_success
        except Exception as e:
            print(f"Error updating user: {e}")
            return False
    
    def _delete_user(self, user_id: str) -> bool:
        """Delete a user."""
        if not self.db_client:
            return False
        
        session = self.db_client.get_session()
        if not session:
            return False
        
        try:
            user = session.query(self.User).filter(self.User.user_id == user_id).first()
            if user:
                from server.app_tokens import delete_for_user
                from shared.utils.person_memory import delete_of_user
                # Their apps sign out with them
                delete_for_user(session, user_id)
                # What agents remember of them, and of the people their tokens named
                delete_of_user(session, user_id)
                session.delete(user)
                session.commit()
                connected_accounts.after_change()
                return True
            return False
        except Exception as e:
            print(f"Error deleting user: {e}")
            session.rollback()
            return False
        finally:
            session.close()
    
    def _copy_template_agent(self, agent_name: str) -> Dict[str, Any]:
        """Copy template_agent folder to agents/{agent_name}/ directory."""
        # Outside the try so a traversal attempt surfaces as 403, not a 500.
        agents_dir = self.project_root / "agents"
        dest_path = resolve_within_base(agents_dir, agent_name)
        try:
            template_path = self.project_root / "shared" / "template_agent"

            # Check if template exists
            if not template_path.exists():
                return {
                    "success": False,
                    "message": f"Template agent folder not found at {template_path}",
                    "skipped": False
                }
            
            # Check if destination already exists
            if dest_path.exists():
                return {
                    "success": True,
                    "message": f"Agent folder '{agent_name}' already exists, skipping copy",
                    "skipped": True
                }
            
            # Create agents directory if it doesn't exist
            agents_dir.mkdir(parents=True, exist_ok=True)
            
            # Copy template folder
            copy_template_agent(template_path, dest_path)
            
            return {
                "success": True,
                "message": f"Agent folder '{agent_name}' created successfully from template",
                "skipped": False,
                "path": str(dest_path)
            }
            
        except Exception as e:
            return {
                "success": False,
                "message": f"Error copying template: {str(e)}",
                "skipped": False
            }
    
    def _delete_agent_folder(self, agent_name: str) -> Dict[str, Any]:
        """Delete agent folder from agents/{agent_name}/ directory."""
        # Outside the try so a traversal attempt surfaces as 403, not a 500.
        agents_dir = self.project_root / "agents"
        folder_path = resolve_within_base(agents_dir, agent_name)
        # Only a folder right under agents/: 'x/.' or '../agents/x' is another agent's
        if folder_path.parent != agents_dir.resolve() or folder_path.name != agent_name:
            raise HTTPException(status_code=403, detail="Invalid path")
        try:
            # Check if folder exists
            if not folder_path.exists():
                return {
                    "success": True,
                    "message": f"Agent folder '{agent_name}' does not exist, nothing to delete",
                    "folder_deleted": False,
                    "folder_path": None
                }
            
            # Make sure it's a directory
            if not folder_path.is_dir():
                return {
                    "success": False,
                    "message": f"Path exists but is not a directory: {folder_path}",
                    "folder_deleted": False,
                    "folder_path": str(folder_path),
                    "error": True
                }
            
            # Delete the folder
            shutil.rmtree(folder_path)
            
            return {
                "success": True,
                "message": f"Agent folder '{agent_name}' deleted successfully",
                "folder_deleted": True,
                "folder_path": str(folder_path)
            }
            
        except Exception as e:
            return {
                "success": False,
                "message": f"Error deleting folder: {str(e)}",
                "folder_deleted": False,
                "folder_path": str(folder_path) if 'folder_path' in locals() else None,
                "error": True
            }
    
    def _get_disclosure_waiver(self, config_id: int) -> Optional[str]:
        """The stored disclosure waiver for an agent, before an update overwrites it."""
        if not self.db_client:
            return None
        session = self.db_client.get_session()
        if not session:
            return None
        try:
            config = session.query(self.AgentConfig).filter(
                self.AgentConfig.id == config_id).first()
            return config.ai_disclosure_waiver if config else None
        except Exception as exc:
            logger.warning(f"Could not read the disclosure waiver for agent {config_id}: {exc}")
            return None
        finally:
            session.close()

    def _audit_disclosure_change(self, username: str, agent_name: str,
                                 before: Optional[str], after: Optional[str],
                                 request: Any = None) -> None:
        """Record a change to whether an agent tells people it is an AI."""
        before = (before or "").strip()
        after = (after or "").strip()
        if before == after:
            return
        if after:
            audit_service.log(
                username, audit_service.ACTION_DISCLOSURE_WAIVED,
                audit_service.RESOURCE_AGENT, resource_id=agent_name,
                details={"reason": after}, request=request)
        else:
            audit_service.log(
                username, audit_service.ACTION_DISCLOSURE_RESTORED,
                audit_service.RESOURCE_AGENT, resource_id=agent_name,
                details={"previous_reason": before}, request=request)

    def _create_agent_config(self, config_data: Dict[str, Any], changed_by: str = None) -> bool:
        """Create a new agent configuration."""
        if not self.db_client:
            return False
        
        session = self.db_client.get_session()
        if not session:
            return False
        
        try:
            import json
            # Convert list fields to JSON strings for database storage
            processed_data = config_data.copy()
            # A masked config (an import, a template) has no stored values to go with it
            if processed_data.get('model_api_key') == STORED_SECRET_SENTINEL:
                processed_data['model_api_key'] = None
            config_secrets.restore_config(processed_data, None)
            if 'description' in processed_data:
                processed_data['description'] = sanitize_agent_text(processed_data['description'])
            if 'instruction' in processed_data:
                processed_data['instruction'] = sanitize_agent_text(processed_data['instruction'])
            if 'parent_agents' in processed_data and isinstance(processed_data['parent_agents'], list):
                processed_data['parent_agents'] = json.dumps(processed_data['parent_agents']) if processed_data['parent_agents'] else None
            if 'allowed_for_roles' in processed_data and isinstance(processed_data['allowed_for_roles'], list):
                processed_data['allowed_for_roles'] = json.dumps(processed_data['allowed_for_roles']) if processed_data['allowed_for_roles'] else None
            if 'mcp_servers_config' in processed_data and isinstance(processed_data['mcp_servers_config'], dict):
                processed_data['mcp_servers_config'] = json.dumps(processed_data['mcp_servers_config']) if processed_data['mcp_servers_config'] else None
            if 'tool_config' in processed_data and isinstance(processed_data['tool_config'], dict):
                processed_data['tool_config'] = json.dumps(processed_data['tool_config']) if processed_data['tool_config'] else None
            if 'planner_config' in processed_data and isinstance(processed_data['planner_config'], dict):
                processed_data['planner_config'] = json.dumps(processed_data['planner_config']) if processed_data['planner_config'] else None
            if 'generate_content_config' in processed_data and isinstance(processed_data['generate_content_config'], dict):
                processed_data['generate_content_config'] = json.dumps(processed_data['generate_content_config']) if processed_data['generate_content_config'] else None
            if 'guardrail_config' in processed_data and isinstance(processed_data['guardrail_config'], dict):
                processed_data['guardrail_config'] = json.dumps(processed_data['guardrail_config']) if processed_data['guardrail_config'] else None
            if 'input_schema' in processed_data and isinstance(processed_data['input_schema'], dict):
                processed_data['input_schema'] = json.dumps(processed_data['input_schema']) if processed_data['input_schema'] else None
            if 'output_schema' in processed_data and isinstance(processed_data['output_schema'], dict):
                processed_data['output_schema'] = json.dumps(processed_data['output_schema']) if processed_data['output_schema'] else None
            if 'include_contents' in processed_data and isinstance(processed_data['include_contents'], list):
                processed_data['include_contents'] = json.dumps(processed_data['include_contents']) if processed_data['include_contents'] else None
            project_id = processed_data.get('project_id')
            processed_data['project_id'] = int(project_id) if project_id is not None else 1
            
            config = self.AgentConfig(**processed_data)
            session.add(config)
            session.commit()
            self._snapshot_agent_config(session, config, change_type='create', changed_by=changed_by)
            return True
        except Exception as e:
            print(f"Error creating agent config: {e}")
            session.rollback()
            return False
        finally:
            session.close()
    
    def _update_agent_config(self, config_id: int, config_data: Dict[str, Any], changed_by: str = None) -> bool:
        """Update an agent configuration."""
        if not self.db_client:
            return False
        
        session = self.db_client.get_session()
        if not session:
            return False
        
        # Ensure session is clean
        session.rollback()
        
        try:
            import json
            config = session.query(self.AgentConfig).filter(self.AgentConfig.id == config_id).first()
            if config:
                original_parents = config.get_parent_agents() if hasattr(config, 'get_parent_agents') else []
                original_project_id = config.project_id
                # The children name the agent as it was called before this update
                original_name = config.name
                original_workspace = workspace_of_project(session, original_project_id) or DEFAULT_WORKSPACE_ID
                updated_project_id = config_data.get('project_id', original_project_id)

                for key, value in config_data.items():
                    if hasattr(config, key):
                        # Handle JSON fields specially - convert lists/dicts to JSON strings
                        if key in ['parent_agents', 'allowed_for_roles', 'include_contents'] and isinstance(value, list):
                            setattr(config, key, json.dumps(value) if value else None)
                        elif key in ['mcp_servers_config', 'tool_config', 'planner_config', 'generate_content_config', 'input_schema', 'output_schema', 'guardrail_config'] and isinstance(value, dict):
                            setattr(config, key, json.dumps(value) if value else None)
                        elif key == 'project_id' and value is not None:
                            try:
                                setattr(config, key, int(value))
                            except (TypeError, ValueError):
                                pass
                        else:
                            if key in ['description', 'instruction']:
                                value = sanitize_agent_text(value)
                            setattr(config, key, value)

                session.flush()

                def _propagate_project_to_descendants(parent_name: str, new_project_id: int, visited=None):
                    if visited is None:
                        visited = set()
                    if parent_name in visited:
                        return
                    visited.add(parent_name)

                    # The agent's own workspace only, and a parent named exactly
                    from shared.utils.agent_cleanup import may_name_as_parent
                    child_agents = session.query(self.AgentConfig).filter(
                        self.AgentConfig.parent_agents.isnot(None),
                        may_name_as_parent(parent_name),
                        *in_projects_of(self.AgentConfig.project_id, original_workspace)
                    ).all()

                    for child in child_agents:
                        if parent_name not in child.get_parent_agents():
                            continue
                        child.project_id = new_project_id
                        session.flush()
                        _propagate_project_to_descendants(child.name, new_project_id, visited)

                try:
                    updated_parents = json.loads(config.parent_agents) if config.parent_agents else []
                except json.JSONDecodeError:
                    updated_parents = original_parents

                project_changed = (original_project_id != config.project_id)
                is_root_agent = len(updated_parents) == 0

                if project_changed and is_root_agent:
                    _propagate_project_to_descendants(original_name, config.project_id)

                # The old name is free once this commits: its rows go with the agent
                from shared.utils.agent_cleanup import rename_agent_rows
                rename_agent_rows(session, original_name, config.name)
                session.commit()
                self._snapshot_agent_config(session, config, change_type='update', changed_by=changed_by)
                connected_accounts.after_change()
                return True
            return False
        except Exception as e:
            print(f"Error updating agent config: {e}")
            session.rollback()
            return False
        finally:
            session.close()
    
    def _delete_agent_config(self, config_id: int) -> bool:
        """Delete an agent configuration."""
        if not self.db_client:
            return False
        
        session = self.db_client.get_session()
        if not session:
            return False
        
        try:
            config = session.query(self.AgentConfig).filter(self.AgentConfig.id == config_id).first()
            if config:
                from shared.utils.agent_cleanup import delete_agent_rows, purge_langgraph_checkpoints
                from shared.utils.models import AgentConfigVersion
                removed = delete_agent_rows(session, [config.name])
                session.query(AgentConfigVersion).filter(AgentConfigVersion.agent_config_id == config_id).delete(synchronize_session=False)
                session.delete(config)
                session.commit()
                purge_langgraph_checkpoints(removed["langgraph_threads"])
                connected_accounts.after_change()
                return True
            return False
        except Exception as e:
            print(f"Error deleting agent config: {e}")
            session.rollback()
            return False
        finally:
            session.close()
    
    # ─── Agent Config Versioning ──────────────────────────────────────────

    @staticmethod
    def _build_config_snapshot(config) -> dict:
        """Build a plain dict snapshot of an AgentConfig (no relationships)."""
        from shared.utils.agent_config_identity import config_snapshot
        return config_snapshot(config)

    def _snapshot_agent_config(self, session, config, change_type: str = 'update', changed_by: str = None):
        """Create a versioned snapshot of the given AgentConfig inside an existing session."""
        try:
            from shared.utils.agent_config_identity import add_version
            add_version(session, config, change_type, changed_by)
            session.commit()
        except Exception as e:
            logger.error(f"Error creating config version snapshot: {e}")
            session.rollback()

    def _get_agent_versions(self, agent_config_id: int) -> List[Dict[str, Any]]:
        """Return all version snapshots for an agent, newest first."""
        if not self.db_client:
            return []
        session = self.db_client.get_session()
        if not session:
            return []
        try:
            versions = (
                session.query(self.AgentConfigVersion)
                .filter(self.AgentConfigVersion.agent_config_id == agent_config_id)
                .order_by(self.AgentConfigVersion.version_number.desc())
                .all()
            )
            result = []
            for v in versions:
                d = v.to_dict()
                d['config_snapshot'] = mask_config_secrets(d.get('config_snapshot') or {})
                result.append(d)
            return result
        except Exception as e:
            logger.error(f"Error fetching agent versions: {e}")
            return []
        finally:
            session.close()

    def _rollback_agent_config(self, agent_config_id: int, version_id: int, changed_by: str = None) -> Optional[Dict[str, Any]]:
        """Restore an agent config to the state captured in *version_id*.
        Returns the updated config dict on success, None on failure."""
        if not self.db_client:
            return None
        session = self.db_client.get_session()
        if not session:
            return None
        session.rollback()
        try:
            version = session.query(self.AgentConfigVersion).filter(
                self.AgentConfigVersion.id == version_id,
                self.AgentConfigVersion.agent_config_id == agent_config_id,
            ).first()
            if not version:
                return None

            config = session.query(self.AgentConfig).filter(self.AgentConfig.id == agent_config_id).first()
            if not config:
                return None

            from shared.utils.tools.user_profile_tools import snapshot_with_profile_tools
            snapshot = snapshot_with_profile_tools(session, version.get_snapshot(), version.created_at)
            original_name = config.name
            for key, value in snapshot.items():
                if hasattr(config, key) and key not in ('id', 'project'):
                    setattr(config, key, value)

            # A version with another name renames the agent: its rows go with it
            from shared.utils.agent_cleanup import rename_agent_rows
            session.flush()
            rename_agent_rows(session, original_name, config.name)
            session.commit()
            self._snapshot_agent_config(session, config, change_type='rollback', changed_by=changed_by)
            connected_accounts.after_change()
            return mask_config_secrets(config.to_dict())
        except Exception as e:
            logger.error(f"Error rolling back agent config: {e}")
            session.rollback()
            return None
        finally:
            session.close()

    def _tag_agent_version(self, version_id: int, tag: str) -> bool:
        """Set or clear a tag on a config version."""
        if not self.db_client:
            return False
        session = self.db_client.get_session()
        if not session:
            return False
        session.rollback()
        try:
            version = session.query(self.AgentConfigVersion).filter(
                self.AgentConfigVersion.id == version_id
            ).first()
            if not version:
                return False
            version.tag = tag if tag else None
            session.commit()
            return True
        except Exception as e:
            logger.error(f"Error tagging agent version: {e}")
            session.rollback()
            return False
        finally:
            session.close()

    def _export_agent_configs(self, search: str = None, root_agent: str = None, project_id: Optional[int] = None,
                              workspace_id: Optional[int] = None, for_build: bool = False) -> Dict[str, Any]:
        """Export agent configurations to JSON format with optional filtering. Secrets
        are masked, but for_build the MCP servers' and tools' are not: a standalone agent
        runs with them."""
        if not self.db_client:
            return {"error": "Database connection failed"}
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        try:
            from datetime import datetime
            # Get all configs first
            query = session.query(self.AgentConfig)
            if workspace_id is not None:
                query = query.join(self.Project, self.AgentConfig.project_id == self.Project.id).filter(
                    self.Project.workspace_id == workspace_id)
            if project_id is not None:
                query = query.filter(self.AgentConfig.project_id == project_id)
            all_configs = query.all()
            
            # Apply the same filtering logic as the frontend
            filtered_configs = self._apply_agent_filters(all_configs, search, root_agent)
            
            export_data = {
                "export_info": {
                    "timestamp": datetime.now().isoformat(),
                    "version": "1.0",
                    "total_agents": len(filtered_configs),
                    "filtered": search is not None or root_agent is not None,
                    "search_term": search,
                    "root_agent": root_agent,
                    "project_id": project_id
                },
                "agents": []
            }
            
            memory_blocks_project_ids = set()
            
            for config in filtered_configs:
                agent_data = {
                    "name": config.name,
                    "type": config.type,
                    "model_name": config.model_name,
                    "ai_disclosure": config.ai_disclosure,
                    "ai_disclosure_waiver": config.ai_disclosure_waiver,
                    "model_base_url": config.model_base_url,
                    "model_api_key": mask_api_key(config.model_api_key),
                    "fallback_model": config.fallback_model,
                    "description": config.description,
                    "instruction": config.instruction,
                    "mcp_servers_config": config.mcp_servers_config,
                    "parent_agents": config.get_parent_agents(),
                    "allowed_for_roles": config.allowed_for_roles,
                    "tool_config": config.tool_config,
                    "guardrail_config": config.guardrail_config,
                    "project_id": config.project_id,
                    "disabled": config.disabled,
                    "hardcoded": config.hardcoded
                }
                if not for_build:
                    agent_data = mask_config_secrets(agent_data)
                export_data["agents"].append(agent_data)
                
                if config.tool_config:
                    try:
                        tc = json.loads(config.tool_config) if isinstance(config.tool_config, str) else config.tool_config
                        if self._has_memory_blocks(tc):
                            memory_blocks_project_ids.add(config.project_id)
                    except (json.JSONDecodeError, TypeError):
                        pass
            
            if for_build:
                # A standalone agent has no platform administrator to keep its groups
                from shared.utils.model_groups import group_of
                from shared.utils.models import ModelGroup
                named = {group_of(c.model_name) for c in filtered_configs} - {None}
                export_data["model_groups"] = [
                    {"name": g.name, "label": g.label, "own_servers_only": g.own_servers_only, "models": g.models}
                    for g in session.query(ModelGroup).filter(ModelGroup.name.in_(named))]

            if memory_blocks_project_ids:
                from shared.utils.models import MemoryBlock
                all_blocks = []
                for pid in memory_blocks_project_ids:
                    rows = session.query(MemoryBlock).filter(
                        MemoryBlock.project_id == pid
                    ).all()
                    for row in rows:
                        block = row.to_dict()
                        block["project_id"] = pid
                        all_blocks.append(block)
                if all_blocks:
                    export_data["memory_blocks"] = all_blocks

            # The skills the agents name, whole: an import adds those its workspace lacks
            if filtered_configs:
                from shared.utils.skills import bundle
                from shared.utils.workspaces import workspace_of_project
                bundled = bundle(session, workspace_of_project(session, filtered_configs[0].project_id),
                                 [c.tool_config for c in filtered_configs])
                if bundled:
                    export_data["skills"] = bundled

            # Export triggers for each exported project
            trigger_project_ids = {c.project_id for c in filtered_configs if c.project_id}
            if trigger_project_ids:
                all_triggers = []
                for pid in trigger_project_ids:
                    rows = session.query(self.AgentTrigger).filter(
                        self.AgentTrigger.project_id == pid
                    ).all()
                    all_triggers.extend(r.to_dict() for r in rows)
                if all_triggers:
                    export_data["triggers"] = all_triggers

            # The settings of the knowledge sources they search: never a key or a document
            # (#555, 2.5). A standalone build has no knowledge store to make them in.
            if not for_build:
                from shared.utils.knowledge_carry import definitions
                sources = definitions(session, filtered_configs)
                if sources:
                    export_data["knowledge_sources"] = sources
                # Their channel integrations, without a token or secret (#587, 2.4)
                from shared.utils.integration_carry import definitions as integration_definitions
                integrations = integration_definitions(session, [c.name for c in filtered_configs])
                if integrations:
                    export_data["integrations"] = integrations

            return export_data
        except Exception as e:
            print(f"Error exporting agent configs: {e}")
            return {"error": str(e)}
        finally:
            session.close()
    
    def _apply_agent_filters(self, configs: List, search: str = None, root_agent: str = None) -> List:
        """Apply the same filtering logic as the frontend."""
        filtered_configs = []
        
        # Build hierarchy for root agent filtering
        hierarchy = self._build_agent_hierarchy(configs)
        allowed_agents = None
        
        if root_agent:
            allowed_agents = self._get_all_descendants(root_agent, hierarchy)
        
        for config in configs:
            # Text search filter
            search_matches = True
            if search:
                search_lower = search.lower()
                search_matches = (
                    search_lower in config.name.lower() or
                    search_lower in config.type.lower() or
                    search_lower in (config.model_name or "").lower() or
                    search_lower in (config.description or "").lower() or
                    any(search_lower in parent.lower() for parent in config.get_parent_agents())
                )
            
            # Root agent hierarchy filter
            hierarchy_matches = True
            if allowed_agents is not None:
                hierarchy_matches = config.name in allowed_agents
            
            # Include config if both filters match
            if search_matches and hierarchy_matches:
                filtered_configs.append(config)
        
        return filtered_configs
    
    def _build_agent_hierarchy(self, configs: List) -> Dict[str, List[str]]:
        """Build agent hierarchy map (same logic as frontend)."""
        hierarchy = {}
        for config in configs:
            parents = config.get_parent_agents()
            if parents:
                for parent in parents:
                    if parent not in hierarchy:
                        hierarchy[parent] = []
                    hierarchy[parent].append(config.name)
        return hierarchy
    
    def _get_all_descendants(self, root_agent: str, hierarchy: Dict[str, List[str]]) -> set:
        """Get all descendants of a root agent (same logic as frontend)."""
        descendants = set()
        to_process = [root_agent]
        
        while to_process:
            current = to_process.pop(0)
            if current in hierarchy:
                for child in hierarchy[current]:
                    if child not in descendants:
                        descendants.add(child)
                        to_process.append(child)
        
        # Include the root agent itself
        descendants.add(root_agent)
        return descendants
    
    def _get_adk_status(self) -> Dict[str, Any]:
        """Check if ADK server is running."""
        from shared.utils.server_control_service import ServerControlService
        service = ServerControlService(
            adk_host=self.adk_host,
            adk_port=self.adk_port,
            session_service_uri=self.session_service_uri
        )
        return service.get_adk_status()
    
    def _start_adk_server(self) -> Dict[str, Any]:
        """Start ADK server."""
        from shared.utils.server_control_service import ServerControlService
        service = ServerControlService(
            adk_host=self.adk_host,
            adk_port=self.adk_port,
            session_service_uri=self.session_service_uri
        )
        return service.start_adk_server()
    
    def _stop_adk_server(self) -> Dict[str, Any]:
        """Stop ADK server."""
        from shared.utils.server_control_service import ServerControlService
        service = ServerControlService(
            adk_host=self.adk_host,
            adk_port=self.adk_port,
            session_service_uri=self.session_service_uri
        )
        return service.stop_adk_server()
    
    def _restart_adk_server(self) -> Dict[str, Any]:
        """Restart ADK server."""
        from shared.utils.server_control_service import ServerControlService
        service = ServerControlService(
            adk_host=self.adk_host,
            adk_port=self.adk_port,
            session_service_uri=self.session_service_uri
        )
        return service.restart_adk_server()
    
    def _import_agent_configs(self, import_data: Dict[str, Any], overwrite: bool = False,
                              workspace_id: int = DEFAULT_WORKSPACE_ID,
                              platform_admin: bool = True, changed_by: Optional[str] = None) -> Dict[str, Any]:
        """Import agent configurations from JSON format into the workspace's projects.

        The file's skills (an export's "skills") are added to the workspace when it has
        none of the name; one it has stays, and its agents use it (skills.carry).

        The file's knowledge sources (an export's "knowledge_sources", settings only) are
        made in the projects that lack one of the same kind and name, and the agents'
        source_ids name the project's (knowledge_carry). A site starts its first sync.

        An agent, block or trigger naming a project of another workspace is skipped,
        and so is an agent whose name another workspace uses (D1), overwrite or not.
        Without platform_admin, so is an agent the import would give a platform-only
        feature, or a name with a folder in agents/ (platform_only.py).
        """
        if not self.db_client:
            return {"error": "Database connection failed"}
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        # Ensure session is clean
        from shared.utils.model_groups import save_refusal
        session.rollback()
        
        try:
            import json
            if "agents" not in import_data:
                return {"error": "Invalid import format: missing 'agents' array"}
            
            imported_count = 0
            skipped_count = 0
            errors = []
            projects = {pid for (pid,) in session.query(self.Project.id).filter(
                self.Project.workspace_id == workspace_id)}
            # An agent or block naming no project goes to project 1, as in 1.x; where
            # the workspace doesn't have it, to its oldest project
            no_project = 1 if 1 in projects else min(projects, default=1)
            names = [a.get("name") for a in import_data["agents"] if isinstance(a, dict)]
            existing = {n for (n,) in session.query(self.AgentConfig.name).filter(self.AgentConfig.name.in_(names))}

            from shared.utils import knowledge_carry

            def _source_project(item: Dict[str, Any]) -> Optional[int]:
                try:
                    project_id = int(item.get("project_id") or no_project)
                except (TypeError, ValueError):
                    return None
                return project_id if project_id in projects else None

            carries_knowledge = "knowledge_sources" in import_data
            knowledge = knowledge_carry.make_sources(session, import_data.get("knowledge_sources"),
                                                     _source_project, workspace_id, changed_by)
            new_names = set(names) - existing
            
            for agent_data in import_data["agents"]:
                try:
                    project_id = int(agent_data.get("project_id") or no_project)
                    if project_id not in projects:
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': project {project_id} not found")
                        continue
                    # A parent this file creates is checked as it stands in the file
                    outside = [p for p in agents_outside(session, workspace_id, agent_data.get("parent_agents") or [],
                                                         is_platform_admin=platform_admin)
                               if p not in new_names]
                    if outside:
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': not an agent of this workspace: "
                                      f"{', '.join(outside)}")
                        continue
                    # Check if agent already exists
                    existing_agent = session.query(self.AgentConfig).filter_by(name=agent_data["name"]).first()
                    if existing_agent and existing_agent.project_id not in projects:
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': this name is taken")
                        continue
                    if not existing_agent and not is_agent_name(agent_data.get("name")):
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': not a valid agent name")
                        continue
                    if not existing_agent and self._name_unavailable(
                            session, agent_data.get("name"), workspace_id, platform_admin):
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': this name is taken")
                        continue
                    # A masked key or value keeps the stored one
                    agent_data = dict(agent_data)
                    # Confirmed by a person in the dashboard only (conversation_retention.py)
                    agent_data.pop("conversation_retention_confirmed", None)
                    if carries_knowledge:
                        agent_data["tool_config"] = knowledge_carry.remap(agent_data.get("tool_config"),
                                                                          knowledge["id_map"])
                    if agent_data.get("model_api_key") == STORED_SECRET_SENTINEL:
                        del agent_data["model_api_key"]
                    hidden = config_secrets.restore_config(
                        agent_data, existing_agent.to_dict() if existing_agent else None)
                    refusal = save_refusal(session, agent_data,
                                           existing_agent.to_dict() if existing_agent else None)
                    if refusal:
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}': {refusal}")
                        continue
                    if not platform_admin:
                        added = features_added(agent_data, existing_agent.to_dict() if existing_agent else None)
                        if added:
                            skipped_count += 1
                            errors.append(f"Agent '{agent_data['name']}': only a platform administrator "
                                          f"can give an agent {', '.join(sorted(added))}")
                            continue
                    
                    if existing_agent and not overwrite:
                        skipped_count += 1
                        errors.append(f"Agent '{agent_data['name']}' already exists (use overwrite=true to replace)")
                        continue
                    
                    if existing_agent and overwrite:
                        # Update existing agent
                        for key, value in agent_data.items():
                            if hasattr(existing_agent, key):
                                # Handle parent_agents field specially - convert list to JSON string
                                if key == "parent_agents" and isinstance(value, list):
                                    setattr(existing_agent, key, json.dumps(value) if value else None)
                                elif key == "project_id":
                                    setattr(existing_agent, key, project_id)
                                else:
                                    if key in ["description", "instruction"]:
                                        value = sanitize_agent_text(value)
                                    setattr(existing_agent, key, value)
                        imported_count += 1
                    else:
                        # Create new agent
                        parent_agents = agent_data.get("parent_agents", [])
                        parent_agents_json = json.dumps(parent_agents) if parent_agents else None
                        
                        new_agent = self.AgentConfig(
                            name=agent_data["name"],
                            type=agent_data["type"],
                            model_name=agent_data.get("model_name"),
                            description=sanitize_agent_text(agent_data.get("description")),
                            instruction=sanitize_agent_text(agent_data.get("instruction")),
                            mcp_servers_config=agent_data.get("mcp_servers_config"),
                            parent_agents=parent_agents_json,
                            allowed_for_roles=agent_data.get("allowed_for_roles"),
                            tool_config=agent_data.get("tool_config"),
                            guardrail_config=agent_data.get("guardrail_config"),
                            project_id=project_id,
                            disabled=agent_data.get("disabled", False),
                            hardcoded=agent_data.get("hardcoded", False)
                        )
                        session.add(new_agent)
                        imported_count += 1
                    if hidden:
                        errors.append(f"Agent '{agent_data['name']}': imported without its hidden values, "
                                      f"enter them ({', '.join(hidden)})")

                except Exception as e:
                    errors.append(f"Error importing agent '{agent_data.get('name', 'Unknown')}': {str(e)}")
            
            session.commit()
            
            memory_blocks_imported = 0
            memory_blocks_skipped = 0
            if "memory_blocks" in import_data and import_data["memory_blocks"]:
                try:
                    from shared.utils.memory_blocks_service import block_state, record_block_version
                    from shared.utils.models import MemoryBlock
                    for block_data in import_data["memory_blocks"]:
                        try:
                            block_project_id = int(block_data.get("project_id") or no_project)
                            block_label = block_data.get("label", "").strip()
                            if not block_label:
                                continue
                            if block_project_id not in projects:
                                errors.append(f"Memory block '{block_label}': project {block_project_id} not found")
                                continue
                            
                            existing = session.query(MemoryBlock).filter(
                                MemoryBlock.project_id == block_project_id,
                                MemoryBlock.label == block_label,
                            ).first()
                            
                            if existing:
                                if overwrite:
                                    previous = block_state(existing)
                                    existing.value = block_data.get("value", "")
                                    existing.description = block_data.get("description")
                                    md = block_data.get("metadata")
                                    existing.set_metadata(md if isinstance(md, dict) else None)
                                    if block_state(existing) != previous:
                                        record_block_version(session, existing, "update", "import",
                                                             previous=previous)
                                    memory_blocks_imported += 1
                                else:
                                    memory_blocks_skipped += 1
                            else:
                                new_block = MemoryBlock(
                                    project_id=block_project_id,
                                    label=block_label,
                                    value=block_data.get("value", ""),
                                    description=block_data.get("description"),
                                )
                                md = block_data.get("metadata")
                                if isinstance(md, dict):
                                    new_block.set_metadata(md)
                                session.add(new_block)
                                record_block_version(session, new_block, "create", "import")
                                memory_blocks_imported += 1
                        except Exception as e:
                            errors.append(f"Error importing memory block '{block_data.get('label', 'Unknown')}': {str(e)}")
                    
                    session.commit()
                except Exception as e:
                    session.rollback()
                    errors.append(f"Error importing memory blocks: {str(e)}")

            # Import triggers — start disabled, clear webhook path and fire key (security)
            triggers_imported = 0
            if "triggers" in import_data and import_data["triggers"]:
                try:
                    for tdata in import_data["triggers"]:
                        try:
                            # The trigger's agent decides its project
                            agent = session.query(self.AgentConfig).filter_by(
                                name=tdata.get("agent_name", "")).first()
                            if not agent or agent.project_id not in projects:
                                errors.append(f"Trigger '{tdata.get('name', 'Unknown')}': "
                                              f"agent '{tdata.get('agent_name', '')}' not found")
                                continue
                            trigger = self.AgentTrigger(
                                name=tdata.get("name", "imported_trigger"),
                                description=tdata.get("description"),
                                trigger_type=tdata.get("trigger_type", "cron"),
                                agent_name=tdata.get("agent_name", ""),
                                project_id=agent.project_id,
                                prompt=tdata.get("prompt", ""),
                                cron_expression=tdata.get("cron_expression"),
                                webhook_path=None,    # regenerate — never carry over old path
                                fire_key_hash=None,   # regenerate when user enables the trigger
                                output_type=tdata.get("output_type", "memory_block"),
                                is_enabled=False,     # imported triggers start disabled
                            )
                            output, hidden = config_secrets.restore(
                                "output_config", tdata.get("output_config") or {}, None)
                            trigger.set_output_config(output)
                            if hidden:
                                errors.append(f"Trigger '{trigger.name}': imported without its hidden "
                                              f"values, enter them ({', '.join(hidden)})")
                            session.add(trigger)
                            triggers_imported += 1
                        except Exception as e:
                            errors.append(f"Error importing trigger '{tdata.get('name', 'Unknown')}': {str(e)}")
                    session.commit()
                except Exception as e:
                    session.rollback()
                    errors.append(f"Error importing triggers: {str(e)}")

            # Channel integrations: switched off, waiting for their tokens (#587, 2.4)
            integrations_made: List[str] = []
            if import_data.get("integrations"):
                from shared.utils import integration_carry
                try:
                    for item in import_data["integrations"]:
                        agent_name = item.get("agent_name") if isinstance(item, dict) else None
                        agent = session.query(self.AgentConfig).filter_by(
                            name=agent_name).first() if isinstance(agent_name, str) else None
                        if not agent or agent.project_id not in projects:
                            errors.append(f"Channel integration of '{agent_name}': agent not found")
                            continue
                        made, refused = integration_carry.make(session, item, agent.name, agent.project_id)
                        if refused:
                            errors.append(refused)
                        elif made:
                            integrations_made.append(integration_carry.name_of(item))
                    session.commit()
                except Exception as e:
                    session.rollback()
                    integrations_made = []
                    errors.append(f"Error importing channel integrations: {str(e)}")

            knowledge_carry.start_syncs(session, knowledge["to_sync"])
            result = {
                "success": True,
                "imported_count": imported_count,
                "skipped_count": skipped_count,
                "errors": errors
            }
            if knowledge["made"] or knowledge["skipped"]:
                result["knowledge_sources_made"] = knowledge["made"]
                result["knowledge_notes"] = knowledge_carry.notes(knowledge)
            carried = self._carry_imported_skills(session, workspace_id, import_data, changed_by)
            if carried:
                result["skills"] = carried
            if memory_blocks_imported or memory_blocks_skipped:
                result["memory_blocks_imported"] = memory_blocks_imported
                result["memory_blocks_skipped"] = memory_blocks_skipped
            if triggers_imported:
                result["triggers_imported"] = triggers_imported
            if integrations_made:
                from shared.utils.integration_carry import notes as integration_notes
                result["integrations_made"] = integrations_made
                result["integration_notes"] = integration_notes(integrations_made)
            return result
            
        except Exception as e:
            session.rollback()
            print(f"Error importing agent configs: {e}")
            return {"error": str(e)}
        finally:
            session.close()
    
    def _clone_agent_tree(self, root_name: str, target_project_id: int, suffix: str,
                          include_memory_blocks: bool = False,
                          include_file_search: bool = False,
                          changed_by: str = None,
                          platform_admin: bool = True) -> Dict[str, Any]:
        """Deep-copy a root agent and its sub-agent tree into another project.

        Insert-only by design: the "without corrupting the source" acceptance
        criterion of #19 holds because no source row is ever updated. Agent names
        are globally unique, so every clone gets `name + suffix` (bumped with _2/_3
        on collision), and in-tree name references in text fields follow the rename.
        The suffix is letters, digits and underscores, as an agent name is, so the
        rename can't write anything else into those fields.

        Without platform_admin, a name with a folder in agents/ counts as taken, and a
        clone whose rename changes a platform-only feature of its source (a stdio
        server's arguments, a config holding a ${VAR}) is refused before anything is
        written (platform_only.py).

        Into a project of another workspace (Copy to workspace, #495), no key goes along:
        the agents' model keys and the secrets in their MCP servers and tools are removed,
        and the result lists them under "to_enter". The tree's test cases, triggers and
        channel integrations are copied too, the triggers without their secrets and
        disabled, the integrations without their tokens and switched off. File-search
        stores belong to the source workspace's key and are left out; the result lists
        them, and what the target workspace lacks for the copy to run ("notes").

        Into another project, the knowledge sources the tree searches are copied there
        with their documents and passages, and the clones' source_ids name the copies
        (knowledge_carry, #555 2.5). Into another workspace a Drive or S3 copy has no key.
        """
        suffix = (suffix or "").strip()
        if not suffix:
            return {"error": "suffix is required", "status_code": 400}
        if not _CLONE_SUFFIX.match(suffix):
            return {"error": "suffix may hold only letters, digits and underscores",
                    "status_code": 400}

        if not self.db_client:
            return {"error": "Database connection failed", "status_code": 500}
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed", "status_code": 500}

        try:
            root = session.query(self.AgentConfig).filter(
                self.AgentConfig.name == root_name).first()
            if not root:
                return {"error": f"Agent '{root_name}' not found", "status_code": 404}
            if root.get_parent_agents():
                return {"error": f"'{root_name}' is not a root agent — clone starts from the top of a tree",
                        "status_code": 400}
            target = session.query(self.Project).filter(
                self.Project.id == target_project_id).first()
            if not target:
                return {"error": f"Target project {target_project_id} not found", "status_code": 404}

            # Walk the tree in the source project: one query, then BFS in Python
            from shared.utils.agent_move import agent_tree
            project_agents = session.query(self.AgentConfig).filter(
                self.AgentConfig.project_id == root.project_id).all()
            by_name = {a.name: a for a in project_agents}
            tree_order = agent_tree(project_agents, root.name)

            # New names: suffix everyone, bump on collision against the DB and
            # against names assigned earlier in this very clone.
            target_workspace = workspace_of_project(session, target_project_id)
            source_workspace = workspace_of_project(session, root.project_id)
            across = target_workspace != source_workspace

            def _name_taken(candidate: str) -> bool:
                if self._name_unavailable(session, candidate, target_workspace, platform_admin):
                    return True
                return session.query(self.AgentConfig.id).filter(
                    self.AgentConfig.name == candidate).first() is not None

            name_map: Dict[str, str] = {}
            for old_name in tree_order:
                candidate = f"{old_name}{suffix}"
                bump = 1
                while _name_taken(candidate) or candidate in name_map.values():
                    bump += 1
                    candidate = f"{old_name}{suffix}_{bump}"
                name_map[old_name] = candidate

            # In-tree references inside text fields follow the rename.
            _substitute = make_name_substituter(name_map)

            configs = []
            to_enter: Dict[str, List[str]] = {}
            for old_name in tree_order:
                source = by_name[old_name]
                # Parents outside the cloned tree are dropped: the clone must form
                # its own tree in the target project, not attach to the source one.
                new_parents = [name_map[p] for p in source.get_parent_agents()
                               if p in name_map]
                config_data = {
                    "name": name_map[old_name],
                    "type": source.type,
                    "model_name": source.model_name,
                    "ai_disclosure": source.ai_disclosure,
                    "ai_disclosure_waiver": source.ai_disclosure_waiver,
                    "model_base_url": source.model_base_url,
                    "model_api_key": source.model_api_key,
                    "fallback_model": source.fallback_model,
                    "description": source.description,
                    "instruction": _substitute(source.instruction),
                    "mcp_servers_config": _substitute(source.mcp_servers_config),
                    "parent_agents": new_parents,
                    "allowed_for_roles": source.allowed_for_roles,
                    "tool_config": _substitute(source.tool_config),
                    "max_iterations": source.max_iterations,
                    "planner_config": source.planner_config,
                    "generate_content_config": source.generate_content_config,
                    "input_schema": source.input_schema,
                    "output_schema": source.output_schema,
                    "include_contents": source.include_contents,
                    "guardrail_config": _substitute(source.guardrail_config),
                    "disabled": source.disabled,
                    # A hardcoded agent's behaviour lives in its code folder, which
                    # is not cloned — the copy is fully database-driven.
                    "hardcoded": False,
                    "expose_as_model": source.expose_as_model,
                    "debug_mode": source.debug_mode,
                    "project_id": target_project_id,
                }
                if across:
                    removed = agent_without_secrets(config_data)
                    if removed:
                        to_enter[name_map[old_name]] = removed
                if not platform_admin:
                    # A clone is a new agent: what it copies counts as given, as on create
                    added = features_added(config_data)
                    if added:
                        return {"error": (f"Only a platform administrator can give an agent "
                                          f"{', '.join(sorted(added))}: cloning '{old_name}' "
                                          f"would change it"), "status_code": 403}
                configs.append((old_name, config_data))

            knowledge: Dict[str, Any] = {"copied": [], "to_enter": []}
            if target_project_id != root.project_id:
                from shared.utils import knowledge_carry
                from shared.utils.knowledge_store import KnowledgeLimitError
                used = knowledge_carry.used_sources(session, root.project_id,
                                                    [config.get("tool_config") for _, config in configs])
                if used:
                    try:
                        knowledge_carry.check_copy(session, used, target_project_id)
                    except KnowledgeLimitError as e:
                        return {"error": f"The knowledge sources don't fit in the target project: {e}",
                                "status_code": 400}
                    knowledge = knowledge_carry.copy_used_sources(session, used, target_project_id,
                                                                  target_workspace, changed_by)
                    session.commit()
                    for _, config_data in configs:
                        config_data["tool_config"] = knowledge_carry.remap(config_data["tool_config"],
                                                                           knowledge["id_map"])

            cloned = []
            for old_name, config_data in configs:
                if not self._create_agent_config(config_data, changed_by=changed_by):
                    return {"error": f"Failed to create clone of '{old_name}'",
                            "status_code": 500,
                            "cloned": cloned}
                cloned.append({"old": old_name, "new": name_map[old_name]})

            # Folder for the cloned root only — the ADK entry point, matching what
            # _import_template does for a fresh project.
            self._copy_template_agent(name_map[root.name])

            memory_blocks_copied = (self._copy_memory_blocks(session, root.project_id, target_project_id,
                                                             changed_by)
                                    if include_memory_blocks else 0)

            file_search_assigned = 0
            across_result: Dict[str, Any] = {}
            if across:
                across_result = self._copy_across_workspaces(
                    session, name_map, configs, target_project_id, source_workspace,
                    target_workspace, changed_by, platform_admin)
                across_result["to_enter"] = to_enter
            elif include_file_search:
                from shared.utils.models import AgentFileSearchStore
                assignments = session.query(AgentFileSearchStore).filter(
                    AgentFileSearchStore.agent_name.in_(list(name_map.keys()))).all()
                for assignment in assignments:
                    # The remote store and its documents are shared, not duplicated —
                    # duplicating would mean re-uploading everything to a new store.
                    session.add(AgentFileSearchStore(
                        agent_name=name_map[assignment.agent_name],
                        store_id=assignment.store_id,
                        is_primary=assignment.is_primary))
                    file_search_assigned += 1
                session.commit()

            details = {"target_project_id": target_project_id,
                       "new_root": name_map[root.name],
                       "agents_cloned": len(cloned)}
            if knowledge["copied"]:
                details["knowledge_sources_copied"] = knowledge["copied"]
            if across:
                # An entry in each workspace, so each one's admins see it
                details.update(source_workspace_id=source_workspace, target_workspace_id=target_workspace,
                               keys_removed=sorted(to_enter))
                audit_service.log(actor=changed_by or "unknown",
                                  action=audit_service.ACTION_AGENT_COPY_TO_WORKSPACE,
                                  resource_type="agent", resource_id=root_name, details=details,
                                  project_id=root.project_id)
                audit_service.log(actor=changed_by or "unknown",
                                  action=audit_service.ACTION_AGENT_COPY_TO_WORKSPACE,
                                  resource_type="agent", resource_id=name_map[root.name],
                                  details=details, project_id=target_project_id)
            else:
                audit_service.log(actor=changed_by or "unknown", action=audit_service.ACTION_AGENT_CLONE,
                                  resource_type="agent", resource_id=root_name, details=details)

            # Same hot reload as a template import — this is what makes the
            # clones immediately loadable.
            self._reload_all_agents()

            return {"success": True,
                    "cloned": cloned,
                    "new_root": name_map[root.name],
                    "memory_blocks_copied": memory_blocks_copied,
                    "file_search_assigned": file_search_assigned,
                    "knowledge_sources_copied": knowledge["copied"],
                    "knowledge_to_enter": knowledge["to_enter"],
                    **across_result}
        except Exception:
            session.rollback()
            logger.exception(f"Cloning {root_name} failed")
            return {"error": "The copy failed, and nothing was copied", "status_code": 500}
        finally:
            session.close()

    def _copy_across_workspaces(self, session: Session, name_map: Dict[str, str],
                                configs: List[Tuple[str, Dict[str, Any]]], target_project_id: int,
                                source_workspace: int, target_workspace: int,
                                changed_by: Optional[str], platform_admin: bool) -> Dict[str, Any]:
        """What a copy into another workspace takes beside its agents, which are made by
        now: their test cases, their triggers without secrets and disabled, and their
        channel integrations without tokens and switched off. Returns
        those counted, the file-search stores left out, and notes on what the target
        workspace lacks for the copies to run."""
        from shared.utils.agent_move import target_notes
        from shared.utils.models import AgentFileSearchStore, FileSearchStore, TestCase

        sources = list(name_map)

        test_cases = session.query(TestCase).filter(
            TestCase.agent_name.in_(sources), TestCase.workspace_id == source_workspace).all()
        for case in test_cases:
            # Without its version and results: those stay with the source agent
            session.add(TestCase(agent_name=name_map[case.agent_name], input=case.input,
                                 expected_output=case.expected_output, eval_method=case.eval_method,
                                 judge_model=case.judge_model, threshold=case.threshold,
                                 is_active=case.is_active, created_by=changed_by,
                                 workspace_id=target_workspace))

        triggers_to_enter: Dict[str, List[str]] = {}
        triggers = session.query(self.AgentTrigger).filter(
            self.AgentTrigger.agent_name.in_(sources)).all()
        for trigger in triggers:
            # As an import makes one: disabled, with no webhook address, fire key or
            # signing secret, and no secret where it sends
            output, removed = without_secrets("output_config", trigger.get_output_config())
            copy = self.AgentTrigger(
                name=trigger.name, description=trigger.description,
                trigger_type=trigger.trigger_type, agent_name=name_map[trigger.agent_name],
                project_id=target_project_id, prompt=trigger.prompt,
                cron_expression=trigger.cron_expression, webhook_path=None, fire_key_hash=None,
                output_type=trigger.output_type, is_enabled=False, created_by=changed_by)
            copy.set_output_config(output)
            session.add(copy)
            if removed:
                triggers_to_enter[trigger.name] = removed

        # Their channel integrations, without keys and switched off (#587, 2.4)
        from shared.utils import integration_carry
        from shared.utils.models import ChannelIntegration
        integrations = session.query(ChannelIntegration).filter(
            ChannelIntegration.agent_name.in_(sources)).order_by(ChannelIntegration.id).all()
        for integration in integrations:
            integration_carry.copy(session, integration, name_map[integration.agent_name], target_project_id)

        # A remote store answers to the source workspace's key: it doesn't go along
        left_out = [{"agent": agent, "store": store} for agent, store in session.query(
            AgentFileSearchStore.agent_name, FileSearchStore.display_name).join(
            FileSearchStore, FileSearchStore.id == AgentFileSearchStore.store_id).filter(
            AgentFileSearchStore.agent_name.in_(sources))]
        # The skills they name: the target workspace gets those it lacks
        from shared.utils.skills import carried_notes, carry_between
        skills = carry_between(session, source_workspace, target_workspace,
                               [config.get("tool_config") for _, config in configs], changed_by)
        session.commit()
        self._audit_skills_added(changed_by, target_workspace, skills, "copied with its agents")

        notes = target_notes(session, [config for _, config in configs], target_project_id,
                             target_workspace, platform_admin) + carried_notes(skills)

        result = {"test_cases_copied": len(test_cases), "triggers_copied": len(triggers),
                  "triggers_to_enter": triggers_to_enter, "file_search_left_out": left_out,
                  "integrations_to_enter": [integration_carry.name_of(i) for i in integrations],
                  "notes": notes}
        if skills:
            result["skills"] = skills
        return result

    def _copy_memory_blocks(self, session: Session, source_project_id: int, target_project_id: int,
                            changed_by: Optional[str]) -> int:
        """Copies the source project's memory blocks into the target project, but for the
        labels the target has already. Returns how many it copied."""
        from shared.utils.memory_blocks_service import MemoryBlocksService
        from shared.utils.models import MemoryBlock
        mem_service = MemoryBlocksService(self.db_client)
        existing_labels = {b.label for b in session.query(MemoryBlock).filter(
            MemoryBlock.project_id == target_project_id).all()}
        copied = 0
        for block in session.query(MemoryBlock).filter(
                MemoryBlock.project_id == source_project_id).all():
            if block.label in existing_labels:
                continue
            result = mem_service.create_block(
                project_id=target_project_id, label=block.label,
                value=block.value, description=block.description,
                changed_by=changed_by)
            if result.get("status") == "success":
                copied += 1
        return copied

    def _carry_imported_skills(self, session: Session, workspace_id: int, import_data: Dict[str, Any],
                               changed_by: Optional[str]) -> Optional[Dict[str, Any]]:
        """Adds an import's or a template's skills to the workspace, and commits. With
        missing: names its agents give that neither the file nor the workspace has a
        skill of. None when the file has no skills and its agents name none."""
        from shared.utils import skills
        names = skills.names_in([agent.get("tool_config") for agent in import_data.get("agents") or []
                                 if isinstance(agent, dict)])
        if not names and not import_data.get("skills"):
            return None
        try:
            carried = skills.carry(session, workspace_id, import_data.get("skills"), changed_by)
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"Adding the imported skills failed: {e}")
            return {"error": "The skills were not added: add them on the Skills page"}
        self._audit_skills_added(changed_by, workspace_id, carried, "imported")
        carried["missing"] = skills.missing(session, workspace_id, names)
        carried["notes"] = skills.carried_notes(carried)
        return carried

    @staticmethod
    def _audit_skills_added(user: Optional[str], workspace_id: Optional[int], carried: Optional[Dict[str, Any]],
                            how: str, request: Any = None) -> None:
        """skill.create for each skill carried into a workspace with its agents
        (skills.carry), once committed; takes added_ids out of carried."""
        if not carried:
            return
        for name, skill_id in (carried.pop("added_ids", None) or {}).items():
            audit_service.log(user or "unknown", audit_service.ACTION_SKILL_CREATE, audit_service.RESOURCE_SKILL,
                              resource_id=skill_id, request=request, workspace_id=workspace_id,
                              details={"name": name, "version": 1, "how": how})

    @staticmethod
    def _reload_agents(names: List[str]) -> None:
        """Asks the agent server to build these agents again; one it doesn't reach is
        built anew when it starts. Never raises."""
        if not names:
            return
        try:
            import httpx
            from shared.utils.utils import get_adk_config
            adk_config = get_adk_config()
            with httpx.Client(timeout=5.0) as client:
                for name in names:
                    client.post(f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-agent/{name}")
        except Exception as e:
            logger.info(f"Agents {names} not reloaded: {e}")

    @staticmethod
    def _reload_all_agents() -> bool:
        """Asks the agent server to load every agent again. True if it says it will;
        never raises."""
        try:
            from shared.utils.utils import get_adk_config
            import httpx
            adk_config = get_adk_config()
            adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-all-agents"
            with httpx.Client(timeout=30.0) as client:
                response = client.post(adk_url)
            return response.is_success and response.json().get("success") is True
        except Exception as e:
            logger.error(f"Reloading the agents failed: {e}")
            return False

    @staticmethod
    def _rename_artifacts(names: Dict[str, str]) -> Optional[str]:
        """Asks the agent server, which holds the artifact service, to move the artifacts
        of each agent named to the name it maps to (shared/utils/artifacts/rename.py).
        None when it did, else why not."""
        try:
            from shared.utils.utils import get_adk_config
            import httpx
            adk_config = get_adk_config()
            adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/rename-artifacts"
            with httpx.Client(timeout=120.0) as client:
                response = client.post(adk_url, json={"names": names})
            if response.is_success and response.json().get("success") is True:
                return None
            return f"the agent server answered {response.status_code}"
        except Exception as e:
            return f"the agent server could not be reached ({type(e).__name__})"

    def _commit_move(self, session: Session, result: Dict[str, Any], apply: bool,
                     what: str) -> Optional[Dict[str, Any]]:
        """Ends a move of agent_move's: rolls back a preview, a refusal or a blocked move
        and answers it, else commits and returns None. The agents' artifacts go to the
        archive names before the commit: the agent server holds them, and the move is
        refused (503) when it can't. After the commit the agent server loads every agent
        again, whatever happens next: initialized_agents is process-wide and must not
        keep the agents as they were. result["reloaded"] says whether it did."""
        if "error" in result or not apply or result["blocked"]:
            session.rollback()
            return result
        # A project without agents has no files to keep
        refusal = self._rename_artifacts(result["archive_names"]) if result["archive_names"] else None
        if refusal:
            session.rollback()
            logger.error(f"Move of {what} refused: renaming its artifacts failed, {refusal}")
            return {"error": f"Nothing was moved: {refusal} to keep the agents' files in the "
                             f"source workspace. Try again when it runs.", "status_code": 503}
        session.commit()
        connected_accounts.after_change()
        result["reloaded"] = self._reload_all_agents()
        return None

    def _move_project(self, project_id: int, target_workspace: int, *, apply: bool,
                      changed_by: Optional[str] = None, platform_admin: bool = False,
                      request: Any = None) -> Dict[str, Any]:
        """Move to workspace for a project (#498): what moving it to another workspace does
        (agent_move.move_project), and with apply, does it. Refused, with the same answer
        and "blocked" filled in, when something is in the way. An audit entry goes in each
        workspace."""
        from shared.utils.agent_move import move_project

        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return {"error": "Database connection failed", "status_code": 500}
        try:
            result = move_project(session, project_id, target_workspace, platform_admin=platform_admin,
                                  moved_by=changed_by, apply=apply)
            refusal = self._commit_move(session, result, apply, f"project {project_id}")
            if refusal:
                return refusal
        except Exception:
            session.rollback()
            logger.exception(f"Moving project {project_id} failed")
            return {"error": "The move failed, and nothing was moved", "status_code": 500}
        finally:
            session.close()

        self._audit_skills_added(changed_by, result["target_workspace_id"], result.get("skills"),
                                 f"moved with project {result['project']['name']}", request)
        details = {"project": result["project"]["name"], "agents": result["agents"],
                   "source_workspace_id": result["source_workspace_id"],
                   "target_workspace_id": result["target_workspace_id"],
                   "target_project_id": result["target_project_id"],
                   "keys_removed": sorted(result["to_enter"]),
                   "conversations_archived_as": result["conversations_archived_as"]}
        # An entry in each workspace, about its own project
        for project in (project_id, result["target_project_id"]):
            audit_service.log(actor=changed_by or "unknown",
                              action=audit_service.ACTION_PROJECT_MOVE_TO_WORKSPACE,
                              resource_type=audit_service.RESOURCE_PROJECT, resource_id=project,
                              details={**details, "source_project_id": project_id},
                              project_id=project, request=request)
        return {"success": True, **result}

    def _move_agent_tree(self, root_name: str, target_project_id: int, *, apply: bool,
                         include_memory_blocks: bool = False, changed_by: Optional[str] = None,
                         platform_admin: bool = False, request: Any = None) -> Dict[str, Any]:
        """Move to workspace (#495): what moving a root agent's tree to a project of another
        workspace does (agent_move.move_tree), and with apply, does it. Refused, with the
        same answer and "blocked" filled in, when something is in the way. After a move
        the memory blocks are copied when asked, an audit entry goes in each workspace,
        and the agent server loads every agent again: initialized_agents is
        process-wide and must not keep the tree as it was (_commit_move)."""
        from shared.utils.agent_move import move_tree

        session = self.db_client.get_session() if self.db_client else None
        if not session:
            return {"error": "Database connection failed", "status_code": 500}
        try:
            source_project = session.query(self.AgentConfig.project_id).filter(
                self.AgentConfig.name == root_name).scalar()
            result = move_tree(session, root_name, target_project_id, platform_admin=platform_admin,
                               moved_by=changed_by, apply=apply)
            refusal = self._commit_move(session, result, apply, root_name)
            if refusal:
                return refusal
        except Exception:
            session.rollback()
            logger.exception(f"Moving {root_name} failed")
            return {"error": "The move failed, and nothing was moved", "status_code": 500}
        finally:
            session.close()

        session = self.db_client.get_session()
        try:
            result["memory_blocks_copied"] = (
                self._copy_memory_blocks(session, source_project, target_project_id, changed_by)
                if include_memory_blocks else 0)
        except Exception as e:
            logger.error(f"Copying memory blocks after moving {root_name} failed: {e}")
            result["memory_blocks_copied"] = 0
            result["memory_blocks_error"] = "The memory blocks were not copied: copy them by hand."
        finally:
            session.close()

        self._audit_skills_added(changed_by, result["target_workspace_id"], result.get("skills"),
                                 f"moved with {root_name}", request)
        details = {"agents": result["agents"], "source_workspace_id": result["source_workspace_id"],
                   "target_workspace_id": result["target_workspace_id"],
                   "target_project_id": target_project_id, "keys_removed": sorted(result["to_enter"]),
                   "conversations_archived_as": result["conversations_archived_as"]}
        # An entry in each workspace, so each one's admins see it
        for project_id in (source_project, target_project_id):
            audit_service.log(actor=changed_by or "unknown",
                              action=audit_service.ACTION_AGENT_MOVE_TO_WORKSPACE,
                              resource_type="agent", resource_id=root_name, details=details,
                              project_id=project_id, request=request)
        return {"success": True, **result}

    @staticmethod
    def _with_template_sources(template: Dict[str, Any], id_map: Dict[int, int]) -> Dict[str, Any]:
        """The template with its agents' Knowledge source_ids turned into the project's
        (knowledge_carry, #555 2.5); as it is when it has no knowledge sources. A copy:
        the template service's own stays as it was."""
        if "knowledge_sources" not in template:
            return template
        from shared.utils.knowledge_carry import remap
        return {**template, "agents": [
            dict(agent, tool_config=remap(agent.get("tool_config"), id_map)) if isinstance(agent, dict) else agent
            for agent in template.get("agents") or []]}

    def _import_template(self, template_id: Optional[str] = None, project_name: Optional[str] = None,
                         changed_by: str = None, template_dict: Optional[Dict[str, Any]] = None,
                         substitutions: Optional[Dict[str, Any]] = None,
                         workspace_id: int = DEFAULT_WORKSPACE_ID,
                         platform_admin: bool = True) -> Dict[str, Any]:
        """Import a template: create a project in the workspace, its agents and memory
        blocks. Apply name prefix to avoid collisions.

        Without platform_admin, an agent name the project name would make that has a
        folder in agents/ refuses the import before anything is created
        (platform_only.py): the agent would run that folder's code.

        Either ``template_id`` (loaded from the template library) or a pre-loaded ``template_dict``
        must be provided. ``substitutions`` is an optional map applied to every ``{{KEY}}`` placeholder
        in all string fields before import (used by the public wizard to inject per-prospect values
        such as the website URL or store domain).
        """
        if template_dict is not None:
            template = template_dict
        else:
            template = self.template_service.get_template(template_id)
        if not template:
            return {"error": f"Template not found: {template_id}"}

        # Apply per-prospect substitutions ({{KEY}} placeholders) across all string fields
        if substitutions:
            def _apply_subs(obj):
                if isinstance(obj, str):
                    for k, v in substitutions.items():
                        obj = obj.replace("{{" + k + "}}", str(v))
                    return obj
                if isinstance(obj, list):
                    return [_apply_subs(x) for x in obj]
                if isinstance(obj, dict):
                    return {k: _apply_subs(val) for k, val in obj.items()}
                return obj
            template = _apply_subs(template)

        project_data = template.get("project") or {}
        proj_name = (project_name or project_data.get("name") or "Imported Project").strip()
        if not proj_name:
            return {"error": "Project name is required"}

        slug = self.template_service.slugify_project_name(proj_name)
        template_meta = template.get("template_meta") or {}
        agent_prefix = template_meta.get("agent_prefix") or "tpl"
        replace_with = f"{slug}_" if agent_prefix.endswith("_") else slug

        # Build replacement map: old_agent_name -> new_agent_name
        agents_data = template.get("agents") or []
        name_map = {}
        for a in agents_data:
            old_name = a.get("name", "")
            if old_name:
                new_name = old_name.replace(agent_prefix, replace_with, 1) if agent_prefix in old_name else f"{slug}_{old_name}"
                name_map[old_name] = new_name
        session = self.db_client.get_session() if self.db_client else None
        try:
            # An agent name is unique across the installation (D1), and project names only
            # within a workspace (V048): another workspace may hold this project name and
            # so these agent names. Refused before the project is made, or it would be
            # made empty.
            taken = {name for (name,) in session.query(self.AgentConfig.name).filter(
                self.AgentConfig.name.in_(list(name_map.values())))} if session and name_map else set()
            coded = [n for n in name_map.values()
                     if n in taken or self._name_unavailable(session, n, workspace_id, platform_admin)
                     ] if session else []
        finally:
            if session:
                session.close()
        if coded:
            return {"error": f"This name is taken: {', '.join(sorted(coded))}. "
                             f"Choose another project name.", "status_code": 409}

        # Create project
        try:
            project = self._create_project(proj_name, project_data.get("description"), workspace_id)
        except HTTPException as e:
            return {"error": str(e.detail)}
        
        project_id = project["id"]
        
        # Store template provenance on the project for future sync/upgrade
        try:
            session = self.db_client.get_session()
            proj = session.query(self.Project).filter(self.Project.id == project_id).first()
            if proj:
                proj.template_id = template_id or template_meta.get("id")
                proj.template_version = template_meta.get("version")
                proj.template_prefix = agent_prefix
                session.commit()
            session.close()
        except Exception as e:
            logger.warning(f"Failed to store template provenance for project {project_id}: {e}")

        # The template's knowledge sources, by their settings; the agents name them (#555, 2.5)
        from shared.utils import knowledge_carry
        session = self.db_client.get_session()
        try:
            knowledge = knowledge_carry.make_sources(session, template.get("knowledge_sources"),
                                                     lambda _: project_id, workspace_id, changed_by)
            session.commit()
        finally:
            session.close()
        template = self._with_template_sources(template, knowledge["id_map"])
        agents_data = template.get("agents") or []

        # Resolve the mapped root agent name (entry point for widget keys / ADK)
        root_agent_raw = template_meta.get("root_agent")
        root_agent_name = name_map.get(root_agent_raw, root_agent_raw)

        # Substitute in agent names and parent_agents
        sub_names = make_name_substituter(name_map)
        
        # Create agents in order: root first (no parents), then children
        agents_created = 0
        ordered = sorted(agents_data, key=lambda a: (len(a.get("parent_agents") or []), a.get("name", "")))
        
        for agent_data in ordered:
            old_name = agent_data.get("name", "")
            new_name = name_map.get(old_name, old_name)
            config_data = {
                "name": new_name,
                "type": agent_data.get("type", "llm"),
                "model_name": agent_data.get("model_name"),
                "ai_disclosure": agent_data.get("ai_disclosure"),
                "ai_disclosure_waiver": agent_data.get("ai_disclosure_waiver"),
                "model_base_url": agent_data.get("model_base_url"),
                "model_api_key": agent_data.get("model_api_key"),
                "fallback_model": agent_data.get("fallback_model"),
                "description": agent_data.get("description"),
                "instruction": sub_names(agent_data.get("instruction") or ""),
                "parent_agents": sub_names(agent_data.get("parent_agents") or []),
                "allowed_for_roles": agent_data.get("allowed_for_roles"),
                "tool_config": agent_data.get("tool_config"),
                "mcp_servers_config": agent_data.get("mcp_servers_config"),
                "guardrail_config": agent_data.get("guardrail_config"),
                "project_id": project_id,
                "disabled": agent_data.get("disabled", False),
                "hardcoded": agent_data.get("hardcoded", False),
                "expose_as_model": agent_data.get("expose_as_model", False),
            }
            if isinstance(config_data["allowed_for_roles"], str):
                try:
                    config_data["allowed_for_roles"] = json.loads(config_data["allowed_for_roles"])
                except json.JSONDecodeError:
                    pass
            if self._create_agent_config(config_data, changed_by=changed_by):
                agents_created += 1
                # Create agent folder for root agent only (ADK entry point)
                if not (agent_data.get("parent_agents") or []):
                    self._copy_template_agent(new_name)
        
        # Create memory blocks
        memory_blocks_created = 0
        from shared.utils.memory_blocks_service import MemoryBlocksService
        mem_service = MemoryBlocksService(self.db_client)
        for block in template.get("memory_blocks") or []:
            label = sub_names(block.get("label", "").strip())
            if not label:
                continue
            value = sub_names(block.get("value", ""))
            desc = block.get("description")
            result = mem_service.create_block(project_id=project_id, label=label, value=value, description=desc,
                                              changed_by=changed_by)
            if result.get("status") == "success":
                memory_blocks_created += 1

        # The template's skills, before the agents load: the workspace gets those it lacks
        skills_carried = None
        session = self.db_client.get_session()
        try:
            skills_carried = self._carry_imported_skills(session, workspace_id, template, changed_by)
        finally:
            session.close()
        
        session = self.db_client.get_session()
        try:
            knowledge_carry.start_syncs(session, knowledge["to_sync"])
        finally:
            session.close()

        # The template's channel integrations, switched off, waiting for their tokens
        integrations_made, integration_notes = self._make_template_integrations(
            template.get("integrations"), name_map, project_id)

        # Reload all agents
        try:
            from shared.utils.utils import get_adk_config
            import httpx
            adk_config = get_adk_config()
            adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-all-agents"
            with httpx.Client(timeout=30.0) as client:
                client.post(adk_url)
        except Exception:
            pass
        
        return {
            "success": True,
            "project_id": project_id,
            "project_name": proj_name,
            "root_agent_name": root_agent_name,
            "agents_created": agents_created,
            "memory_blocks_created": memory_blocks_created,
            "knowledge_sources_made": knowledge["made"],
            "knowledge_notes": knowledge_carry.notes(knowledge),
            "integrations_made": integrations_made,
            "integration_notes": integration_notes,
            **({"skills": skills_carried} if skills_carried else {}),
        }

    def _make_template_integrations(self, items: Any, name_map: Dict[str, str],
                                    project_id: int) -> Tuple[List[str], List[str]]:
        """Makes a template's channel integrations for the project's agents, without keys
        and switched off (integration_carry). Returns those made and the notes on them
        and on those refused."""
        from shared.utils import integration_carry
        if not isinstance(items, list) or not items:
            return [], []
        made: List[str] = []
        refused: List[str] = []
        session = self.db_client.get_session()
        try:
            for item in items:
                old_name = item.get("agent_name") if isinstance(item, dict) else None
                agent_name = name_map.get(old_name, old_name)
                agent = session.query(self.AgentConfig).filter(
                    self.AgentConfig.name == agent_name,
                    self.AgentConfig.project_id == project_id).first() if isinstance(agent_name, str) else None
                if agent is None:
                    refused.append(f"Channel integration of {old_name}: the agent isn't in the project")
                    continue
                ok, why = integration_carry.make(session, item, agent.name, project_id)
                if why:
                    refused.append(why)
                elif ok:
                    made.append(integration_carry.name_of(item))
            session.commit()
        except Exception as e:
            session.rollback()
            logger.warning(f"Channel integrations of template for project {project_id} not made: {e}")
            return [], [f"The channel integrations weren't made: {e}"]
        finally:
            session.close()
        return made, integration_carry.notes(made) + refused
    
    def _create_template_from_agents(
        self,
        project_id: int,
        root_agent: str,
        template_id: str,
        template_name: str,
        description: str = "",
        category: str = "custom",
    ) -> Dict[str, Any]:
        """Create a template JSON file from existing agents (project + root agent hierarchy)."""
        export_data = self._export_agent_configs(project_id=project_id, root_agent=root_agent)
        if "error" in export_data:
            return {"error": export_data["error"]}
        
        agents = export_data.get("agents") or []
        memory_blocks = export_data.get("memory_blocks") or []
        if not agents:
            return {"error": "No agents found for the selected project and root agent"}
        
        # Get project info
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        try:
            project = session.query(self.Project).filter(self.Project.id == project_id).first()
            project_name = project.name if project else "Imported Project"
            project_desc = project.description if project else ""
        finally:
            session.close()
        
        # Derive agent_prefix (longest common prefix of agent names)
        agent_names = [a.get("name", "") for a in agents if a.get("name")]
        agent_prefix = self.template_service.longest_common_prefix(agent_names)
        if not agent_prefix:
            agent_prefix = "tpl"
        
        # Build template (strip project_id from agents/blocks - template uses it at import time)
        template_agents = []
        for a in agents:
            agent_copy = {k: v for k, v in a.items() if k != "project_id"}
            template_agents.append(agent_copy)
        
        template_blocks = []
        for b in memory_blocks:
            block_copy = {k: v for k, v in b.items() if k != "project_id"}
            template_blocks.append(block_copy)
        
        template_data = {
            "template_meta": {
                "id": template_id,
                "name": template_name,
                "description": description or f"Template created from {project_name}",
                "category": category,
                "version": "1.0",
                "compatibility_tags": ["memory_blocks"],
                "root_agent": root_agent,
                "agent_prefix": agent_prefix,
            },
            "project": {
                "name": project_name,
                "description": project_desc,
            },
            "agents": template_agents,
            "memory_blocks": template_blocks,
        }
        if export_data.get("skills"):
            # The skills the agents name, whole, so a template works in any workspace
            template_data["skills"] = export_data["skills"]
        if export_data.get("knowledge_sources"):
            # Their knowledge sources' settings, by the ids the agents name (#555, 2.5)
            template_data["knowledge_sources"] = [
                {k: v for k, v in source.items() if k != "project_id"} for source in export_data["knowledge_sources"]]
        if export_data.get("integrations"):
            # Their channel integrations, without a token or secret (#587, 2.4)
            template_data["integrations"] = export_data["integrations"]
        
        # Sanitize template_id for filename
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in template_id).strip("_") or "template"
        
        try:
            path = self.template_service.save_template(safe_id, template_data)
            return {"success": True, "template_id": safe_id, "path": path}
        except Exception as e:
            return {"error": f"Failed to save template: {str(e)}"}
    
    @staticmethod
    def _template_value(field: str, value: Any, db_agent: Any, sub_names: Any) -> Any:
        """A template agent's config field as the project's agent would have it: its text
        with the names mapped, and a value the template hides as the agent has it."""
        if isinstance(value, str):
            value = sub_names(value)
        if field == "tool_config" and db_agent is not None:
            from shared.utils.tools.user_profile_tools import keep_agents_profile_choice
            value = keep_agents_profile_choice(value, db_agent.tool_config)
        return config_secrets.restore(field, value, getattr(db_agent, field))[0] if value else value

    def _get_template_sync_status(self, project_id: int) -> Dict[str, Any]:
        """Get sync status: compare project agents with source template to find differences."""
        if not self.db_client:
            return {"error": "Database connection failed"}
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        try:
            project = session.query(self.Project).filter(self.Project.id == project_id).first()
            if not project:
                return {"error": f"Project not found: {project_id}"}
            
            if not project.template_id:
                return {"error": "Project was not created from a template"}
            
            template = self.template_service.get_template(project.template_id)
            if not template:
                return {"error": f"Template not found: {project.template_id}"}
            
            template_meta = template.get("template_meta") or {}
            latest_version = template_meta.get("version", "unknown")
            from shared.utils.knowledge_carry import ids_by_name
            template = self._with_template_sources(
                template, ids_by_name(session, project_id, template.get("knowledge_sources") or []))
            current_version = project.template_version or "unknown"
            
            # Build name map (template name -> project name)
            slug = self.template_service.slugify_project_name(project.name)
            tpl_prefix = project.template_prefix or template_meta.get("agent_prefix") or "tpl"
            replace_with = f"{slug}_" if tpl_prefix.endswith("_") else slug
            
            template_agents = template.get("agents") or []
            name_map = {}
            for a in template_agents:
                old_name = a.get("name", "")
                if old_name:
                    new_name = old_name.replace(tpl_prefix, replace_with, 1) if tpl_prefix in old_name else f"{slug}_{old_name}"
                    name_map[old_name] = new_name
            
            # Get existing DB agents for this project
            db_agents = session.query(self.AgentConfig).filter(
                self.AgentConfig.project_id == project_id
            ).all()
            db_agent_names = {a.name for a in db_agents}
            
            agents_to_add = []
            agents_to_update = []
            
            sub_names = make_name_substituter(name_map)

            for tpl_agent in template_agents:
                tpl_name = tpl_agent.get("name", "")
                proj_name = name_map.get(tpl_name, tpl_name)
                
                if proj_name not in db_agent_names:
                    agents_to_add.append({"template_name": tpl_name, "project_name": proj_name})
                else:
                    # Check if instruction/description/mcp changed
                    db_agent = next((a for a in db_agents if a.name == proj_name), None)
                    if db_agent:
                        changes = []
                        
                        def to_json_str(val):
                            if val is None:
                                return ""
                            if isinstance(val, (dict, list)):
                                return json.dumps(val, sort_keys=True)
                            return str(val)
                            
                        # Apply name mapping to template strings before comparing
                        tpl_instr = sub_names(tpl_agent.get("instruction") or "")
                        db_instr = db_agent.instruction or ""
                        if tpl_instr != db_instr:
                            changes.append("instruction")
                            
                        tpl_desc = sub_names(tpl_agent.get("description") or "")
                        db_desc = db_agent.description or ""
                        if tpl_desc != db_desc:
                            changes.append("description")
                            
                        # Compare JSON structure properly, applying mapping
                        tpl_mcp_raw = self._template_value(
                            "mcp_servers_config", tpl_agent.get("mcp_servers_config"), db_agent, sub_names)
                        if isinstance(tpl_mcp_raw, str) and tpl_mcp_raw:
                            try:
                                tpl_mcp_raw = json.loads(tpl_mcp_raw)
                            except json.JSONDecodeError:
                                pass
                        tpl_mcp = to_json_str(tpl_mcp_raw)
                        
                        db_mcp_raw = db_agent.mcp_servers_config if isinstance(db_agent.mcp_servers_config, (dict, list)) else json.loads(db_agent.mcp_servers_config) if db_agent.mcp_servers_config else ""
                        db_mcp = to_json_str(db_mcp_raw)
                        if tpl_mcp != db_mcp:
                            changes.append("mcp_servers_config")
                            
                        tpl_tool_raw = self._template_value(
                            "tool_config", tpl_agent.get("tool_config"), db_agent, sub_names)
                        if isinstance(tpl_tool_raw, str) and tpl_tool_raw:
                            try:
                                tpl_tool_raw = json.loads(tpl_tool_raw)
                            except json.JSONDecodeError:
                                pass
                        tpl_tool = to_json_str(tpl_tool_raw)
                        
                        db_tool_raw = db_agent.tool_config if isinstance(db_agent.tool_config, (dict, list)) else json.loads(db_agent.tool_config) if db_agent.tool_config else ""
                        if not tpl_tool_raw and isinstance(db_tool_raw, dict):
                            # A sync leaves it as it is; V071's user_profile is no change
                            db_tool_raw = {k: v for k, v in db_tool_raw.items() if k != "user_profile"} or ""
                        db_tool = to_json_str(db_tool_raw)
                        if tpl_tool != db_tool:
                            changes.append("tool_config")
                            
                        if changes:
                            # Return simple string so JS UI can render it directly
                            agents_to_update.append(f"{proj_name} (changes: {', '.join(changes)})")
            
            # Check memory blocks
            template_blocks = template.get("memory_blocks") or []
            from shared.utils.models import MemoryBlock
            db_blocks = session.query(MemoryBlock).filter(
                MemoryBlock.project_id == project_id
            ).all()
            db_block_labels = {b.label for b in db_blocks}
            
            sub_names = make_name_substituter(name_map)
            
            blocks_to_add = []
            blocks_to_update = []
            for block in template_blocks:
                label = sub_names(block.get("label", "").strip())
                if not label:
                    continue
                if label not in db_block_labels:
                    blocks_to_add.append(label)
                else:
                    db_block = next((b for b in db_blocks if b.label == label), None)
                    if db_block and sub_names(block.get("value", "")) != (db_block.value or ""):
                        blocks_to_update.append(label)
            
            return {
                "project_id": project_id,
                "project_name": project.name,
                "template_id": project.template_id,
                "current_version": current_version,
                "latest_version": latest_version,
                "up_to_date": current_version == latest_version and not agents_to_add and not agents_to_update and not blocks_to_add and not blocks_to_update,
                "agents_to_add": agents_to_add,
                "agents_to_update": agents_to_update,
                "memory_blocks_to_add": blocks_to_add,
                "memory_blocks_to_update": blocks_to_update,
            }
        except Exception as e:
            logger.error(f"Error getting template sync status: {e}")
            return {"error": str(e)}
        finally:
            session.close()
    
    def _sync_template(self, project_id: int, changed_by: str = None,
                       platform_admin: bool = True) -> Dict[str, Any]:
        """Sync a project with its source template: add new agents, update changed agents, add/update memory blocks.

        Without platform_admin, an agent the sync would give a platform-only feature,
        or change one of, is left as it is and listed in agents_skipped, and so is a new
        agent whose name has a folder in agents/ (platform_only.py).
        """
        if not self.db_client:
            return {"error": "Database connection failed"}
        
        session = self.db_client.get_session()
        if not session:
            return {"error": "Database connection failed"}
        
        from shared.utils.model_groups import save_refusal
        session.rollback()
        
        try:
            project = session.query(self.Project).filter(self.Project.id == project_id).first()
            if not project:
                return {"error": f"Project not found: {project_id}"}
            if not project.template_id:
                return {"error": "Project was not created from a template"}
            
            template = self.template_service.get_template(project.template_id)
            if not template:
                return {"error": f"Template not found: {project.template_id}"}
            
            template_meta = template.get("template_meta") or {}

            # The template's knowledge sources the project lacks; its agents name the project's
            from shared.utils import knowledge_carry
            knowledge = knowledge_carry.make_sources(session, template.get("knowledge_sources"),
                                                     lambda _: project_id, project.workspace_id, changed_by)
            session.commit()
            template = self._with_template_sources(template, knowledge["id_map"])
            
            # Build name map
            slug = self.template_service.slugify_project_name(project.name)
            tpl_prefix = project.template_prefix or template_meta.get("agent_prefix") or "tpl"
            replace_with = f"{slug}_" if tpl_prefix.endswith("_") else slug
            
            template_agents = template.get("agents") or []
            name_map = {}
            for a in template_agents:
                old_name = a.get("name", "")
                if old_name:
                    new_name = old_name.replace(tpl_prefix, replace_with, 1) if tpl_prefix in old_name else f"{slug}_{old_name}"
                    name_map[old_name] = new_name
            
            sub_names = make_name_substituter(name_map)
            
            # Get existing DB agents
            db_agents = session.query(self.AgentConfig).filter(
                self.AgentConfig.project_id == project_id
            ).all()
            db_agent_map = {a.name: a for a in db_agents}
            
            agents_added = 0
            agents_updated = 0
            agents_skipped = []
            
            # Sort: root agents first
            ordered = sorted(template_agents, key=lambda a: (len(a.get("parent_agents") or []), a.get("name", "")))
            workspace_id = workspace_of_project(session, project_id)

            for tpl_agent in ordered:
                tpl_name = tpl_agent.get("name", "")
                proj_name = name_map.get(tpl_name, tpl_name)
                if proj_name not in db_agent_map and self._name_unavailable(
                        session, proj_name, workspace_id, platform_admin):
                    agents_skipped.append({"name": proj_name, "reason": "this name is taken"})
                    continue
                # An agent it has already keeps its model
                refusal = save_refusal(session, tpl_agent) if proj_name not in db_agent_map else None
                if refusal:
                    agents_skipped.append({"name": proj_name, "reason": refusal})
                    continue
                if not platform_admin:
                    existing = db_agent_map.get(proj_name)
                    if existing:
                        # What the update below writes: these two, when set, names mapped
                        synced = {}
                        for field in ("tool_config", "mcp_servers_config"):
                            value = tpl_agent.get(field)
                            if value:
                                synced[field] = self._template_value(field, value, existing, sub_names)
                    else:
                        synced = {field: tpl_agent.get(field) for field in (
                            "tool_config", "mcp_servers_config", "model_base_url", "hardcoded")
                            if field in tpl_agent}
                    added = features_added(synced, existing.to_dict() if existing else None)
                    if added:
                        agents_skipped.append({"name": proj_name, "reason": (
                            f"only a platform administrator can give an agent {', '.join(sorted(added))}")})
                        continue
                
                if proj_name not in db_agent_map:
                    # Add new agent
                    config_data = {
                        "name": proj_name,
                        "type": tpl_agent.get("type", "llm"),
                        "model_name": tpl_agent.get("model_name"),
                        # Endpoint yes, credential no — a template is shared.
                        "model_base_url": tpl_agent.get("model_base_url"),
                        "fallback_model": tpl_agent.get("fallback_model"),
                        "description": tpl_agent.get("description"),
                        "instruction": sub_names(tpl_agent.get("instruction") or ""),
                        "parent_agents": sub_names(tpl_agent.get("parent_agents") or []),
                        "allowed_for_roles": tpl_agent.get("allowed_for_roles"),
                        "tool_config": tpl_agent.get("tool_config"),
                        "mcp_servers_config": tpl_agent.get("mcp_servers_config"),
                        "guardrail_config": tpl_agent.get("guardrail_config"),
                        "project_id": project_id,
                        "disabled": tpl_agent.get("disabled", False),
                        "hardcoded": tpl_agent.get("hardcoded", False),
                    }
                    if isinstance(config_data["allowed_for_roles"], str):
                        try:
                            config_data["allowed_for_roles"] = json.loads(config_data["allowed_for_roles"])
                        except json.JSONDecodeError:
                            pass
                    if self._create_agent_config(config_data, changed_by=changed_by):
                        agents_added += 1
                        # Create agent folder for root agent only
                        if not (tpl_agent.get("parent_agents") or []):
                            self._copy_template_agent(proj_name)
                else:
                    # Update existing agent — preserve user customizations
                    db_agent = db_agent_map[proj_name]
                    changed = False
                    
                    def to_json_str(val):
                        if val is None:
                            return ""
                        if isinstance(val, (dict, list)):
                            return json.dumps(val, sort_keys=True)
                        return str(val)
                    
                    new_instruction = sub_names(tpl_agent.get("instruction") or "")
                    if new_instruction and new_instruction != (db_agent.instruction or ""):
                        db_agent.instruction = new_instruction
                        changed = True
                    
                    new_desc = sub_names(tpl_agent.get("description") or "")
                    if new_desc and new_desc != (db_agent.description or ""):
                        db_agent.description = new_desc
                        changed = True
                    
                    # Convert template MCP to string, map names, and set
                    new_mcp = to_json_str(self._template_value(
                        "mcp_servers_config", tpl_agent.get("mcp_servers_config"), db_agent, sub_names))
                    
                    db_mcp_raw = db_agent.mcp_servers_config if isinstance(db_agent.mcp_servers_config, (dict, list)) else json.loads(db_agent.mcp_servers_config) if db_agent.mcp_servers_config else ""
                    db_mcp = to_json_str(db_mcp_raw)
                    if new_mcp and new_mcp != db_mcp:
                        db_agent.mcp_servers_config = new_mcp
                        changed = True
                    
                    # Convert template Tool to string, map names, and set
                    new_tool = to_json_str(self._template_value(
                        "tool_config", tpl_agent.get("tool_config"), db_agent, sub_names))
                    
                    db_tool_raw = db_agent.tool_config if isinstance(db_agent.tool_config, (dict, list)) else json.loads(db_agent.tool_config) if db_agent.tool_config else ""
                    db_tool = to_json_str(db_tool_raw)
                    if new_tool and new_tool != db_tool:
                        db_agent.tool_config = new_tool
                        changed = True
                    
                    # Update parent_agents if new agents were added
                    new_parents = sub_names(tpl_agent.get("parent_agents") or [])
                    if new_parents:
                        new_parents_json = json.dumps(new_parents) if isinstance(new_parents, list) else new_parents
                        if new_parents_json != (db_agent.parent_agents or ""):
                            db_agent.parent_agents = new_parents_json
                            changed = True
                    
                    if changed:
                        agents_updated += 1
            
            session.commit()
            
            # Sync memory blocks
            memory_blocks_added = 0
            memory_blocks_updated = 0
            memory_blocks_skipped = []
            from shared.utils.memory_blocks_service import MemoryBlocksService
            from shared.utils.models import MemoryBlock
            mem_service = MemoryBlocksService(self.db_client)
            
            db_blocks = session.query(MemoryBlock).filter(
                MemoryBlock.project_id == project_id
            ).all()
            db_block_map = {b.label: b for b in db_blocks}
            
            for block in template.get("memory_blocks") or []:
                label = sub_names(block.get("label", "").strip())
                if not label:
                    continue
                value = sub_names(block.get("value", ""))
                desc = block.get("description")
                
                if label not in db_block_map:
                    result = mem_service.create_block(project_id=project_id, label=label, value=value, description=desc,
                                                      changed_by=changed_by)
                    if result.get("status") == "success":
                        memory_blocks_added += 1
                else:
                    # Through the service, so a read-only block or one whose limit the
                    # template's value exceeds is left alone and reported, not overwritten.
                    existing = db_block_map[label]
                    if value != (existing.value or ""):
                        result = mem_service.modify_block(project_id, str(existing.id), value=value,
                                                          description=desc or None,
                                                          changed_by=changed_by)
                        if result.get("status") == "success":
                            memory_blocks_updated += 1
                        else:
                            memory_blocks_skipped.append(
                                {"label": label, "reason": result.get("error_message")})
            
            # Update project template version
            project.template_version = template_meta.get("version")
            session.commit()

            # Skills the workspace lacks; one it has, the template's newer text included, stays
            skills_carried = self._carry_imported_skills(session, workspace_id, template, changed_by)
            knowledge_carry.start_syncs(session, knowledge["to_sync"])
            
            # Reload agents
            try:
                from shared.utils.utils import get_adk_config
                import httpx
                adk_config = get_adk_config()
                adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-all-agents"
                with httpx.Client(timeout=30.0) as client:
                    client.post(adk_url)
            except Exception:
                pass
            
            return {
                "success": True,
                "project_id": project_id,
                "template_id": project.template_id,
                "synced_to_version": template_meta.get("version"),
                "agents_added": agents_added,
                "agents_updated": agents_updated,
                "agents_skipped": agents_skipped,
                "memory_blocks_added": memory_blocks_added,
                "memory_blocks_updated": memory_blocks_updated,
                "memory_blocks_skipped": memory_blocks_skipped,
                "knowledge_sources_added": knowledge["made"],
                "knowledge_notes": knowledge_carry.notes(knowledge),
                **({"skills": skills_carried} if skills_carried else {}),
            }
        except Exception as e:
            session.rollback()
            logger.error(f"Error syncing template: {e}")
            return {"error": str(e)}
        finally:
            session.close()
    
    def _setup_templates_and_static(self):
        """Setup templates and static file serving"""
        templates_dir = self.project_root / "templates"
        static_dir = self.project_root / "static"
        
        self.templates = Jinja2Templates(directory=str(templates_dir))
        # base.html offers Personal Tokens only to users the API would accept
        from server.pat_auth import dashboard_user_may_hold_token
        self.templates.env.globals["may_hold_api_token"] = dashboard_user_may_hold_token
        # ...the installation's own pages only to platform administrators, and the
        # workspace switcher to a user with more than one workspace
        from server.auth import is_admin_user
        from server.workspace_routes import decides_approvals, operates_handoffs, switcher_for
        self.templates.env.globals["is_platform_admin"] = is_admin_user
        self.templates.env.globals["workspace_switcher"] = switcher_for
        # ...and Approvals to a member whose agent role decides requests
        self.templates.env.globals["decides_approvals"] = decides_approvals
        self.templates.env.globals["operates_handoffs"] = operates_handoffs
        # ...and the wizard's and the shop's pages only when they are in use
        from shared.utils.features_in_use import in_use
        self.templates.env.globals["features_in_use"] = in_use
        # ...and an agent's page says when its code has no sandbox to run in
        from shared.utils import sandbox
        self.templates.env.globals["sandbox_state"] = sandbox.state

        # Mount static files
        self.app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
    
    def _memory_blocks_project(self, agent_name: str):
        """(project_id, None) for an agent with memory blocks, else (None, error response)."""
        if not self.db_client:
            return None, {"success": False, "error": "Database not available"}
        session = self.db_client.get_session()
        if not session:
            return None, {"success": False, "error": "Database session not available"}
        try:
            agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
            if not agent:
                return None, {"success": False, "error": f"Agent {agent_name} not found"}
            try:
                tool_config = json.loads(agent.tool_config) if isinstance(agent.tool_config, str) else agent.tool_config
            except json.JSONDecodeError:
                tool_config = {}
            if not self._has_memory_blocks(tool_config or {}):
                return None, {"success": False, "error": "Agent does not have memory blocks tool configured"}
            return agent.project_id, None
        finally:
            session.close()

    def _has_memory_blocks(self, tool_config_dict):
        """Return True if agent has memory_blocks tool enabled."""
        memory_blocks = tool_config_dict.get('memory_blocks')
        if not memory_blocks:
            return False
        if memory_blocks is True:
            return True
        if isinstance(memory_blocks, dict):
            return memory_blocks.get('enabled', True) is not False
        return False

    def _adk_session_sync_uri(self) -> str:
        """The ADK session database's URI for a synchronous engine: the async drivers
        swapped for sync ones, and a relative SQLite path made absolute."""
        uri = self.session_service_uri
        if uri.startswith("sqlite+aiosqlite://"):
            uri = uri.replace("sqlite+aiosqlite://", "sqlite://")
        elif uri.startswith("postgresql+asyncpg://"):
            uri = uri.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
        elif uri.startswith("mysql+aiomysql://"):
            uri = uri.replace("mysql+aiomysql://", "mysql://")
        if uri.startswith("sqlite:///") and not uri.startswith("sqlite:////"):
            rel_path = uri.replace("sqlite:///", "")
            uri = f"sqlite:///{(self.project_root / rel_path).resolve()}"
        return uri

    @contextmanager
    def _runtime_sessions(self) -> Iterator[Tuple[Any, str, str]]:
        """A connection to the sessions of the runtime in use, their table and the
        column of their last change."""
        if os.getenv("AGENT_FRAMEWORK", "adk").lower() == "langgraph":
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                yield session.connection(), "lg_sessions", "updated_at"
            finally:
                session.close()
        else:
            with self._adk_session_engine().connect() as conn:
                yield conn, "sessions", "update_time"

    @staticmethod
    def _session_titles(conn: Any, table: str, app_name: str, user_id: str,
                        ids: Optional[List[str]] = None) -> Dict[str, str]:
        """{id: title} of the user's sessions with the app (of `ids` only, when given),
        "" without one. The database takes the title out of the state, which can be
        large, so only the title is sent."""
        from sqlalchemy import bindparam, text
        if ids is not None and not ids:
            return {}
        title = {
            "postgresql": "CAST(state AS JSON) ->> '_title'",
            "sqlite": "CASE WHEN json_valid(state) THEN json_extract(state, '$._title') END",
        }.get(conn.dialect.name, "JSON_UNQUOTE(JSON_EXTRACT(state, '$._title'))")
        sql = f"SELECT id, {title} FROM {table} WHERE app_name = :app AND user_id = :uid"
        params: Dict[str, Any] = {"app": app_name, "uid": user_id}
        if ids is None:
            statement = text(sql)
        else:
            statement = text(f"{sql} AND id IN :ids").bindparams(bindparam("ids", expanding=True))
            params["ids"] = ids
        return {row[0]: str(row[1] or "") for row in conn.execute(statement, params)}

    def _workroom_sessions(self, app_name: str, user_id: str, query: str = "",
                           offset: int = 0, limit: int = 20) -> Dict[str, Any]:
        """A page of the user's sessions with the app, newest first, for the Work Room's
        sidebar: {sessions: [{id, title, updated_at}], total}. With `query`, of those
        whose title holds every word of it. Only of the runtime in use: the Work Room
        can't open the other's."""
        from sqlalchemy import inspect, text
        words = query.lower().split()
        key = {"app": app_name, "uid": user_id}
        with self._runtime_sessions() as (conn, table, updated):
            if table == "sessions" and not inspect(conn).has_table(table):
                # ADK makes its tables with the first session
                return {"sessions": [], "total": 0}
            source = f"FROM {table} WHERE app_name = :app AND user_id = :uid"
            newest = f"SELECT id, {updated} {source} ORDER BY {updated} DESC, id"
            if words:
                # Matched here: SQLite's lower() leaves letters such as Č as they are
                titles = self._session_titles(conn, table, app_name, user_id)
                rows = [r for r in conn.execute(text(newest), key)
                        if all(w in titles.get(r[0], "").lower() for w in words)]
                total, rows = len(rows), rows[offset:offset + limit]
            else:
                total = conn.execute(text(f"SELECT COUNT(*) {source}"), key).scalar() or 0
                rows = conn.execute(text(f"{newest} LIMIT :n OFFSET :o"),
                                    {**key, "n": limit, "o": offset}).fetchall()
                titles = self._session_titles(conn, table, app_name, user_id, [r[0] for r in rows])
        return {"sessions": [{"id": r[0], "title": titles.get(r[0], ""),
                              "updated_at": self._iso(self._sort_ts(r[1]))} for r in rows],
                "total": total}

    def _workroom_events(self, app_name: str, user_id: str, session_id: str,
                         before: str = "", limit: int = 50) -> Optional[Dict[str, Any]]:
        """A part of one of the user's sessions of the runtime in use, oldest event first:
        {events, before}. The newest `limit` events, or those before the event `before`,
        and the rest of the turn the oldest of them is in, so that a part starts with a
        whole turn. The answer's `before` asks for the part before it; None at the start of
        the session. None when the user has no such session, or it no such event."""
        from sqlalchemy import inspect, text
        with self._runtime_sessions() as (conn, table, _):
            adk = table == "sessions"
            if adk and not inspect(conn).has_table(table):
                return None  # ADK makes its tables with the first session
            key: Dict[str, Any] = {"app": app_name, "uid": user_id, "sid": session_id}
            if not conn.execute(text(f"SELECT 1 FROM {table} WHERE app_name = :app AND user_id = :uid "
                                     "AND id = :sid"), key).first():
                return None
            if adk:
                source = "FROM events WHERE app_name = :app AND user_id = :uid AND session_id = :sid"
                columns = "id, timestamp, invocation_id, event_data"
            else:
                source, key = "FROM lg_events WHERE session_id = :sid", {"sid": session_id}
                columns = ("id, timestamp, invocation_id, author, content, actions, usage_metadata, "
                           "custom_metadata")
            older = "AND (timestamp < :at OR (timestamp = :at AND id < :id))"
            newest = "ORDER BY timestamp DESC, id DESC"
            where = ""
            if before:
                at = conn.execute(text(f"SELECT timestamp {source} AND id = :id"), {**key, "id": before}).first()
                if at is None:
                    return None
                where, key = older, {**key, "at": at[0], "id": before}
            rows = list(conn.execute(text(f"SELECT {columns} {source} {where} {newest} LIMIT :n"),
                                     {**key, "n": limit}))
            if rows:
                oldest = {**key, "at": rows[-1].timestamp, "id": rows[-1].id}
                start = conn.execute(text(f"SELECT timestamp, id {source} AND invocation_id = :turn {older} "
                                          "ORDER BY timestamp, id LIMIT 1"),
                                     {**oldest, "turn": rows[-1].invocation_id}).first()
                if start:
                    rows += conn.execute(
                        text(f"SELECT {columns} {source} {older} "
                             f"AND (timestamp > :from_at OR (timestamp = :from_at AND id >= :from_id)) {newest}"),
                        {**oldest, "from_at": start.timestamp, "from_id": start.id})
                    oldest.update(at=start.timestamp, id=start.id)
                more = conn.execute(text(f"SELECT 1 {source} {older} LIMIT 1"), oldest).first()
        return {"events": [self._wire_event(row, adk) for row in reversed(rows)],
                "before": rows[-1].id if rows and more else None}

    @staticmethod
    def _wire_event(row: Any, adk: bool) -> Dict[str, Any]:
        """A stored event as the agent server's own session route sends it."""
        if not adk:
            from shared.utils.models import LangGraphEvent
            return LangGraphEvent(**row._mapping).to_adk_event()
        from google.adk.events.event import Event
        data = row.event_data if isinstance(row.event_data, dict) else json.loads(row.event_data or "{}")
        event = Event.model_validate({**data, "id": row.id, "invocation_id": row.invocation_id})
        return event.model_dump(mode="json", by_alias=True, exclude_none=True)

    # The Work Room's session search reads at most this many of the user's latest
    # events with the agent
    SESSION_SEARCH_MAX_EVENTS = 5000

    def _search_session_messages(self, app_name: str, user_id: str, query: str,
                                 limit: int = 50) -> List[Dict[str, Any]]:
        """The user's sessions with the app whose messages hold every word of
        `query`, newest first: [{id, title, snippet, updated_at}]. The text is matched
        after decoding, so words with letters a JSON column stores escaped (č, ж)
        are found too; it reads the user's latest SESSION_SEARCH_MAX_EVENTS events
        of each runtime."""
        words = [w for w in query.lower().split() if w]
        if not words:
            return []
        found: Dict[str, Dict[str, Any]] = {}

        def texts(event: Any) -> List[str]:
            content = event.get("content") if isinstance(event, dict) else None
            parts = content.get("parts") if isinstance(content, dict) else None
            return [p["text"] for p in parts or [] if isinstance(p, dict) and isinstance(p.get("text"), str)]

        def consider(session_id: str, event: Any, when: Any) -> None:
            if session_id in found:
                return
            for text_part in texts(event):
                lowered = text_part.lower()
                if all(w in lowered for w in words):
                    at = lowered.find(words[0])
                    start = max(0, at - 40)
                    snippet = ("…" if start else "") + text_part[start:start + 140].strip()
                    if isinstance(when, (int, float)):  # LangGraph keeps epoch seconds
                        from datetime import datetime, timezone
                        when = datetime.fromtimestamp(when, tz=timezone.utc)
                    found[session_id] = {"id": session_id, "snippet": snippet,
                                         "updated_at": when.isoformat() if hasattr(when, "isoformat") else when}
                    return

        def parse(raw: Any) -> Any:
            if isinstance(raw, (dict, list)):
                return raw
            try:
                return json.loads(raw) if raw else None
            except (TypeError, ValueError):
                return None

        try:
            from sqlalchemy import text
            engine = self._adk_session_engine()
            with engine.connect() as conn:
                rows = conn.execute(
                    text("SELECT session_id, event_data, timestamp FROM events "
                         "WHERE app_name = :app AND user_id = :uid ORDER BY timestamp DESC LIMIT :n"),
                    {"app": app_name, "uid": user_id, "n": self.SESSION_SEARCH_MAX_EVENTS}).fetchall()
            for session_id, raw, when in rows:
                consider(session_id, parse(raw), when)
        except Exception as e:
            logger.debug("ADK session search skipped: %s", e)

        if self.db_client:
            db = self.db_client.get_session()
            try:
                from shared.utils.models import LangGraphEvent, LangGraphSession
                rows = (db.query(LangGraphEvent.session_id, LangGraphEvent.content, LangGraphEvent.timestamp)
                        .join(LangGraphSession, LangGraphEvent.session_id == LangGraphSession.id)
                        .filter(LangGraphSession.app_name == app_name, LangGraphSession.user_id == user_id)
                        .order_by(LangGraphEvent.timestamp.desc())
                        .limit(self.SESSION_SEARCH_MAX_EVENTS).all())
                for session_id, raw, when in rows:
                    consider(session_id, {"content": parse(raw)}, when)
            except Exception as e:
                logger.debug("LangGraph session search skipped: %s", e)
            finally:
                db.close()

        matches = sorted(found.values(), key=lambda f: str(f["updated_at"] or ""), reverse=True)[:limit]
        titles: Dict[str, str] = {}
        try:
            with self._runtime_sessions() as (conn, table, _):
                titles = self._session_titles(conn, table, app_name, user_id, [m["id"] for m in matches])
        except Exception as e:
            logger.debug("Titles of the found sessions left out: %s", e)
        return [{**m, "title": titles.get(m["id"], "")} for m in matches]

    def _adk_session_engine(self):
        """One synchronous engine on the ADK session database, made on first use. An
        engine per request opened a connection pool each time and left its connections
        open until the garbage collector came by."""
        uri = self._adk_session_sync_uri()
        with self._adk_engine_lock:
            if self._adk_engine is None or self._adk_engine_uri != uri:
                from sqlalchemy import create_engine
                if self._adk_engine is not None:
                    self._adk_engine.dispose()
                self._adk_engine = create_engine(uri, pool_pre_ping=True)
                self._adk_engine_uri = uri
            return self._adk_engine

    @staticmethod
    def _sort_ts(value: Any) -> float:
        """A session's time as seconds, whether the store keeps a number, a datetime or
        its text (naive ones are UTC)."""
        from datetime import datetime, timezone
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            # SQLite hands a raw query's DATETIME back as text
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return 0.0
        if isinstance(value, datetime):
            return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp()
        return 0.0

    @staticmethod
    def _iso(value: Any) -> Optional[str]:
        from datetime import datetime, timezone
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
        return value.isoformat() if isinstance(value, datetime) else str(value)

    @staticmethod
    def _preview(content: Any) -> str:
        """The first text of an event's content, cut to 120 characters."""
        import json
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                return ""
        if not isinstance(content, dict):
            return ""
        for part in content.get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                return part["text"][:120]
            if isinstance(part, str):
                return part[:120]
        return ""

    def _get_sessions(self, runtime: str = "all", app_name: Optional[str] = None,
                      user_id: Optional[str] = None, search: Optional[str] = None,
                      page: int = 1, limit: int = 50,
                      workspace_id: Optional[int] = None,
                      is_platform_admin: bool = False, exact_app: bool = False) -> Dict[str, Any]:
        """Sessions of both runtimes, newest first, a page at a time.

        app_name matches part of the name, or, with exact_app, the whole of it (an
        agent page's Sessions tab).

        With `workspace_id`, only the sessions of the workspace's agents (app_name is the
        root agent); a session of an agent with no config is the default workspace's,
        for a platform administrator only (agents_outside).

        The database does the counting, the ordering and the paging: each runtime gives
        its total and its first offset + limit sessions, and the page comes from those.
        A page's event counts and previews are read by the whole key of each session,
        which ADK's events index starts with; by session id alone they scanned the
        events table once for each."""
        import math
        from sqlalchemy import func, or_, text

        offset = (page - 1) * limit
        wanted = offset + limit
        found: List[Dict[str, Any]] = []
        total = 0

        def outside_of(names: List[str]) -> List[str]:
            if workspace_id is None or not names or not self.db_client:
                return []
            db_session = self.db_client.get_session()
            try:
                return sorted(agents_outside(db_session, workspace_id, sorted(set(names)),
                                             is_platform_admin=is_platform_admin))
            finally:
                db_session.close()

        # 1. LangGraph
        if runtime in ("all", "langgraph") and self.db_client:
            db_session = self.db_client.get_session()
            if db_session:
                try:
                    from shared.utils.models import LangGraphSession as LG
                    q = db_session.query(LG)
                    if app_name:
                        q = q.filter(LG.app_name == app_name if exact_app else LG.app_name.ilike(f"%{app_name}%"))
                    if user_id:
                        q = q.filter(LG.user_id.ilike(f"%{user_id}%"))
                    if search:
                        s_like = f"%{search.strip()}%"
                        q = q.filter(or_(LG.id.ilike(s_like), LG.app_name.ilike(s_like), LG.user_id.ilike(s_like)))
                    outside = outside_of([n for (n,) in q.with_entities(LG.app_name).distinct()])
                    if outside:
                        q = q.filter(LG.app_name.notin_(outside))
                    total += q.with_entities(func.count(LG.id)).scalar() or 0
                    rows = (q.with_entities(LG.id, LG.app_name, LG.user_id, LG.created_at, LG.updated_at)
                            .order_by(LG.updated_at.desc()).limit(wanted).all())
                    found += [{"id": r.id, "app_name": r.app_name, "user_id": r.user_id, "runtime": "langgraph",
                               "created_at": self._iso(r.created_at), "updated_at": self._iso(r.updated_at),
                               "sort_ts": self._sort_ts(r.updated_at)} for r in rows]
                except Exception as e:
                    logger.warning("Error querying LangGraph sessions: %s", e)
                finally:
                    db_session.close()

        # 2. ADK
        if runtime in ("all", "adk"):
            try:
                with self._adk_session_engine().connect() as conn:
                    conditions, params = [], {}
                    if app_name:
                        conditions.append("app_name = :app_name" if exact_app else "app_name LIKE :app_name")
                        params["app_name"] = app_name if exact_app else f"%{app_name}%"
                    if user_id:
                        conditions.append("user_id LIKE :user_id")
                        params["user_id"] = f"%{user_id}%"
                    if search:
                        conditions.append("(id LIKE :search OR app_name LIKE :search OR user_id LIKE :search)")
                        params["search"] = f"%{search.strip()}%"
                    where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
                    names = [r[0] for r in conn.execute(text(f"SELECT DISTINCT app_name FROM sessions{where}"), params)]
                    outside = outside_of(names)
                    if outside:
                        keys = {f"out{i}": name for i, name in enumerate(outside)}
                        where += (" AND " if where else " WHERE ") + f"app_name NOT IN ({', '.join(':' + k for k in keys)})"
                        params.update(keys)
                    total += conn.execute(text(f"SELECT COUNT(*) FROM sessions{where}"), params).scalar() or 0
                    rows = conn.execute(text(f"SELECT id, app_name, user_id, create_time, update_time FROM sessions"
                                             f"{where} ORDER BY update_time DESC LIMIT :wanted"),
                                        {**params, "wanted": wanted}).fetchall()
                    found += [{"id": r[0], "app_name": r[1], "user_id": r[2], "runtime": "adk",
                               "created_at": self._iso(r[3]), "updated_at": self._iso(r[4]),
                               "sort_ts": self._sort_ts(r[4])} for r in rows]
            except Exception as e:
                logger.warning("Error querying ADK sessions: %s", e)

        found.sort(key=lambda x: x["sort_ts"], reverse=True)
        page_items = found[offset:offset + limit]

        # 3. A page's event counts and last messages
        final_sessions = []
        lg_db = self.db_client.get_session() if self.db_client and any(
            i["runtime"] == "langgraph" for i in page_items) else None
        adk_conn = None
        if any(i["runtime"] == "adk" for i in page_items):
            try:
                adk_conn = self._adk_session_engine().connect()
            except Exception as e:
                logger.warning("Error connecting to the ADK session store: %s", e)
        try:
            for item in page_items:
                events_count, last_preview = 0, ""
                if item["runtime"] == "langgraph" and lg_db:
                    try:
                        from shared.utils.models import LangGraphEvent
                        events_count = lg_db.query(LangGraphEvent.id).filter(
                            LangGraphEvent.session_id == item["id"]).count()
                        last_event = lg_db.query(LangGraphEvent).filter(
                            LangGraphEvent.session_id == item["id"]).order_by(LangGraphEvent.timestamp.desc()).first()
                        if last_event and last_event.content:
                            last_preview = self._preview(last_event.content)
                    except Exception:
                        pass
                elif item["runtime"] == "adk" and adk_conn:
                    try:
                        key = {"app": item["app_name"], "uid": item["user_id"], "sid": item["id"]}
                        by_key = "app_name = :app AND user_id = :uid AND session_id = :sid"
                        events_count = adk_conn.execute(text(f"SELECT COUNT(*) FROM events WHERE {by_key}"),
                                                        key).scalar() or 0
                        last = adk_conn.execute(text(f"SELECT event_data FROM events WHERE {by_key} "
                                                     "ORDER BY timestamp DESC LIMIT 1"), key).fetchone()
                        if last and last[0]:
                            data = last[0]
                            if isinstance(data, str):
                                import json
                                data = json.loads(data)
                            if isinstance(data, dict):
                                last_preview = self._preview(data.get("content"))
                    except Exception:
                        pass
                item_copy = dict(item)
                item_copy.pop("sort_ts", None)
                item_copy["event_count"] = events_count
                item_copy["last_preview"] = last_preview
                final_sessions.append(item_copy)
        finally:
            if lg_db:
                lg_db.close()
            if adk_conn:
                adk_conn.close()

        return {
            "sessions": final_sessions,
            "total": total,
            "page": page,
            "pages": math.ceil(total / limit) if total > 0 else 1,
            "limit": limit
        }

    def _get_session_detail(self, runtime: str, app_name: str, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        """Fetch full details and events for a specific session."""
        import json
        from datetime import datetime, timezone

        if runtime in ("langgraph", "auto"):
            from shared.utils.langgraph.session_store import get_session_store
            try:
                lg_session = get_session_store().get_session(app_name, user_id, session_id)
                if lg_session:
                    lg_session["runtime"] = "langgraph"
                    return lg_session
            except Exception as e:
                logger.warning(f"Error fetching LangGraph session detail: {e}")

        if runtime in ("adk", "auto"):
            try:
                from sqlalchemy import text
                engine = self._adk_session_engine()
                with engine.connect() as conn:
                    # ADK keys a session by (app_name, user_id, id), and a client may
                    # choose the id: narrow by what the caller named, and read only
                    # that session's events
                    where, params = "id = :sid", {"sid": session_id}
                    if app_name:
                        where, params["app"] = where + " AND app_name = :app", app_name
                    if user_id:
                        where, params["uid"] = where + " AND user_id = :uid", user_id
                    s_row = conn.execute(
                        text("SELECT id, app_name, user_id, state, create_time, update_time "
                             f"FROM sessions WHERE {where}"),
                        params
                    ).fetchone()

                    if s_row:
                        state_val = s_row[3]
                        state_dict = {}
                        if state_val:
                            try:
                                state_dict = json.loads(state_val) if isinstance(state_val, str) else state_val
                            except Exception:
                                pass
                        
                        e_rows = conn.execute(
                            text("SELECT id, event_data, timestamp FROM events WHERE session_id = :sid "
                                 "AND app_name = :app AND user_id = :uid ORDER BY timestamp ASC"),
                            {"sid": session_id, "app": s_row[1], "uid": s_row[2]}
                        ).fetchall()

                        events = []
                        for er in e_rows:
                            evt_data = er[1]
                            if evt_data:
                                try:
                                    parsed_evt = json.loads(evt_data) if isinstance(evt_data, str) else evt_data
                                    events.append(parsed_evt)
                                except Exception:
                                    pass

                        c_time, u_time = s_row[4], s_row[5]
                        created_str = datetime.fromtimestamp(c_time, tz=timezone.utc).isoformat() if isinstance(c_time, (int, float)) else str(c_time)
                        updated_str = datetime.fromtimestamp(u_time, tz=timezone.utc).isoformat() if isinstance(u_time, (int, float)) else str(u_time)

                        return {
                            "id": s_row[0],
                            "app_name": s_row[1],
                            "user_id": s_row[2],
                            "runtime": "adk",
                            "state": state_dict,
                            "events": events,
                            "created_at": created_str,
                            "updated_at": updated_str,
                        }
            except Exception as e:
                logger.warning(f"Error fetching ADK session detail: {e}")

        return None

    def _session_in_workspace(self, ctx: RequestContext, detail: Dict[str, Any]) -> bool:
        """True if the session's agent (its app_name) is one of the caller's workspace."""
        try:
            self._require_in_workspace(ctx, agent_name=detail.get("app_name") or "")
        except HTTPException:
            return False
        return True

    def _get_session_events(self, session_id: str, app_name: str) -> Optional[List[Dict[str, Any]]]:
        """
        A session's events by id and agent, from whichever runtime holds it; None when
        neither does. A feedback row knows the session and agent but not the user,
        which the LangGraph lookup in _get_session_detail requires.
        """
        try:
            from shared.utils.langgraph.session_store import get_session_store
            events = get_session_store().get_events(session_id, app_name)
            if events:
                return events
        except Exception as e:
            logger.debug(f"No LangGraph events for session {session_id}: {e}")

        detail = self._get_session_detail(runtime="adk", app_name=app_name, user_id="", session_id=session_id)
        return detail["events"] if detail else None

    def _get_user_session_events(self, app_name: str, user_id: str,
                                 session_id: str) -> Optional[List[Dict[str, Any]]]:
        """The events of one user's session of the agent, from whichever runtime holds
        it; None when neither does."""
        if not user_id:
            return None
        detail = self._get_session_detail(runtime="auto", app_name=app_name, user_id=user_id,
                                          session_id=session_id)
        return detail["events"] if detail else None

    def _delete_session(self, runtime: str, app_name: str, user_id: str, session_id: str) -> bool:
        """Deletes a conversation whole (shared/utils/conversation_delete.py), through the
        agent server. One the other runtime left, which the agent server doesn't have, is
        deleted here. Raises when either fails, and the conversation is still there."""
        from shared.utils.conversation_delete import ask_agent_server, clear_records
        ask_agent_server(app_name, user_id, session_id)
        if not self._get_session_detail(runtime=runtime, app_name=app_name, user_id=user_id,
                                        session_id=session_id):
            return True

        from shared.utils.artifacts.delete import delete_session_artifacts
        from shared.utils.langgraph.artifact_adapter import get_artifact_adapter
        delete_session_artifacts(get_artifact_adapter()._service, app_name, user_id, session_id)
        key = {"sid": session_id, "app": app_name, "uid": user_id}
        if runtime == "langgraph":
            from shared.utils.agent_cleanup import purge_langgraph_checkpoints
            from shared.utils.langgraph.session_store import get_session_store
            purge_langgraph_checkpoints([session_id])
            clear_records(app_name, user_id, session_id)
            return get_session_store().delete_session(app_name, user_id, session_id)

        from sqlalchemy import text
        with self._adk_session_engine().begin() as conn:
            others = conn.execute(text("SELECT COUNT(*) FROM sessions WHERE id = :sid "
                                       "AND NOT (app_name = :app AND user_id = :uid)"), key).scalar()
        clear_records(app_name, user_id, session_id, shared_id=bool(others))
        with self._adk_session_engine().begin() as conn:
            # The whole key: another app or user may hold a session of this id
            conn.execute(text("DELETE FROM events WHERE session_id = :sid "
                              "AND app_name = :app AND user_id = :uid"), key)
            res = conn.execute(text("DELETE FROM sessions WHERE id = :sid "
                                    "AND app_name = :app AND user_id = :uid"), key)
            return res.rowcount > 0

    def _register_endpoints(self):
        """Register all dashboard endpoints"""
        
        # Dashboard page endpoints
        @self.app.get("/dashboard", tags=["Dashboard - Pages"], include_in_schema=False)
        def dashboard_index(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Redirect to Work Room (default space)."""
            return RedirectResponse(url="/dashboard/workroom", status_code=302)

        @self.app.get("/dashboard/overview", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_overview(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Overview — Control Room landing page."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            stats = self._get_usage_stats(7, workspace_id=ctx.workspace_id)
            return self.templates.TemplateResponse(request, "dashboard/index.html", {
                "request": request,
                "page_title": "Overview",
                "username": ctx.user_id,
                "stats": stats,
                "is_admin": True,
            })

        @self.app.get("/dashboard/users", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_users(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard users page"""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            users = self._get_all_users()
            return self.templates.TemplateResponse(request, "dashboard/users.html", {
                "request": request,
                "page_title": "User Management",
                "username": ctx.user_id,
                "users": users,
                "is_admin": True,
            })

        @self.app.get("/dashboard/workspaces", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_workspaces(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Platform → Workspaces (server/platform_workspace_routes.py)"""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/workspaces.html", {
                "request": request,
                "page_title": "Workspaces",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/model-groups", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_model_groups(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Platform → Model groups (server/model_group_routes.py)"""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/model_groups.html", {
                "request": request,
                "page_title": "Model groups",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/members", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_members(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Workspace settings → Members (server/member_routes.py)"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/members.html", {
                "request": request,
                "page_title": "Members",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/models", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_models(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Workspace settings → Models and keys (server/workspace_model_routes.py)"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/models.html", {
                "request": request,
                "page_title": "Models and keys",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/invite/{token}", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        async def dashboard_invitation(request: Request, token: str,
                                       ctx: RequestContext = Depends(get_request_context)):
            """An invitation to a workspace, to accept as the signed-in user
            (server/invitation_routes.py). Signing in first comes back here."""
            from server.invitation_routes import invitation_for_page
            from server.workspace_routes import decides_approvals, operates_handoffs
            invitation = await asyncio.to_thread(invitation_for_page, token, ctx.user_id)
            is_admin = await asyncio.to_thread(lambda: ctx.is_admin)
            await asyncio.to_thread(decides_approvals, request)  # base.html asks; not on the loop
            await asyncio.to_thread(operates_handoffs, request)
            response = self.templates.TemplateResponse(request, "dashboard/invitation.html", {
                "request": request,
                "page_title": "Invitation",
                "username": ctx.user_id,
                "is_admin": is_admin,
                "invitation": invitation,
                "token": token,
            })
            # The token is in the address: keep it out of the Referer of what the page loads
            response.headers["Referrer-Policy"] = "no-referrer"
            return response

        @self.app.get("/dashboard/agents", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_agents(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard agents page"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            project_param = request.query_params.get("project_id")
            try:
                selected_project_id = int(project_param) if project_param else None
            except (TypeError, ValueError):
                selected_project_id = None

            from server.workspace_routes import copy_targets, workspace_targets
            projects = self._get_all_projects(ctx.workspace_id)
            configs = self._get_all_agent_configs(selected_project_id, ctx.workspace_id) if selected_project_id else []
            return self.templates.TemplateResponse(request, "dashboard/agents.html", {
                "request": request,
                "page_title": "Agent Management",
                "username": ctx.user_id,
                "configs": configs,
                "projects": projects,
                "copy_targets": copy_targets(ctx.user_id, ctx.is_platform_admin, ctx.workspace_id),
                "workspace_targets": workspace_targets(ctx.user_id, ctx.is_platform_admin, ctx.workspace_id),
                "selected_project_id": selected_project_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/agents/visual", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_agents_visual(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard visual agent builder page"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            project_param = request.query_params.get("project_id")
            try:
                selected_project_id = int(project_param) if project_param else None
            except (TypeError, ValueError):
                selected_project_id = None

            projects = self._get_all_projects(ctx.workspace_id)
            configs = self._get_all_agent_configs(selected_project_id, ctx.workspace_id) if selected_project_id else []
            return self.templates.TemplateResponse(request, "dashboard/agents_visual.html", {
                "request": request,
                "page_title": "Agent Visual Builder",
                "username": ctx.user_id,
                "configs": configs,
                "projects": projects,
                "selected_project_id": selected_project_id,
                "is_admin": True,
            })

        # The agent page (documents/design/dashboard-2.1.md, "The agent page"). These two
        # come after /dashboard/agents/visual, which they would otherwise take.
        @self.app.get("/dashboard/agents/new", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_agent_new(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """New agent: the agent editor, empty, or filled from ?from=<name> (Copy)."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            configs = self._get_all_agent_configs(None, ctx.workspace_id)
            source = None
            if request.query_params.get("from"):
                source = next((c for c in configs if c["name"] == request.query_params["from"]), None)
                if source is None:
                    raise HTTPException(status_code=404, detail="Agent not found")
            return self._agent_page(request, ctx, configs, agent=None, source=source)

        @self.app.get("/dashboard/agents/{agent_name}", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_agent_page(agent_name: str, request: Request,
                                       ctx: RequestContext = Depends(get_request_context)):
            """An agent's page: its settings in the agent editor."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            configs = self._get_all_agent_configs(None, ctx.workspace_id)
            agent = next((c for c in configs if c["name"] == agent_name), None)
            if agent is None:
                raise HTTPException(status_code=404, detail="Agent not found")
            return self._agent_page(request, ctx, configs, agent=agent, source=None)

        @self.app.get("/dashboard/templates", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_templates(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard templates gallery page"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/templates.html", {
                "request": request,
                "page_title": "Template Library",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/migrations", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_migrations(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard migrations page"""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            migrations = self._get_schema_migrations()
            return self.templates.TemplateResponse(request, "dashboard/migrations.html", {
                "request": request,
                "page_title": "Database Migrations",
                "username": ctx.user_id,
                "migrations": migrations,
                "is_admin": True,
            })

        @self.app.get("/dashboard/usage", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_usage(request: Request, days: int = 30, view: str = "analytics", origin: str = "interactive",
                                  all_workspaces: bool = False, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard usage page: a member's own usage in the current workspace, the
            workspace's for its admins, every workspace's for a platform administrator
            who asks (all_workspaces)."""
            is_admin = ctx.is_admin
            workspace_view = self._view_workspace(ctx, all_workspaces)
            # Non-admin users see only their own usage
            current_user_id = ctx.user_id
            scope = None if is_admin else current_user_id
            stats = self._get_usage_stats(days, self.resolve_origins(origin), user_id=scope,
                                          workspace_id=workspace_view)
            # Raw Data's logs come from GET /dashboard/api/usage/logs, paged, as the page asks
            return self.templates.TemplateResponse(request, "dashboard/usage.html", {
                "request": request,
                "page_title": "Usage Analytics",
                "username": ctx.user_id,
                "stats": stats,
                "days": days,
                "view": view,
                "origin": origin if origin in self.ORIGIN_FILTERS else "interactive",
                "is_admin": is_admin,
                "current_user_id": current_user_id,
                "min_rated_for_cost": self.MIN_RATED_FOR_COST,
                "export_max_rows": self.USAGE_EXPORT_MAX_ROWS,
                "days_kept": usage_retention.days_kept(),
            })

        @self.app.get("/dashboard/rate-limits", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_rate_limits(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard rate limits and budgets page"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/rate_limits.html", {
                "request": request,
                "page_title": "Rate Limits & Budgets",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/traces", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_traces(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard traces page - OpenTelemetry distributed tracing viewer"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/traces.html", {
                "request": request,
                "page_title": "Traces",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/docs", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_docs(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard docs page"""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            # Agent Swagger/ReDoc iframes use same-origin /docs and /redoc
            # (proxied to ADK_PORT); do not hard-code a dashboard or agent port.
            return self.templates.TemplateResponse(request, "dashboard/docs.html", {
                "request": request,
                "page_title": "Documentation",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/audit-logs", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_audit_logs(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard audit log viewer. Evidence toward EU AI Act Art. 12 record-keeping."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/audit_logs.html", {
                "request": request,
                "page_title": "Audit Logs",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/guardrail-logs", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_guardrail_logs(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard guardrail trigger log viewer."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/guardrail_logs.html", {
                "request": request,
                "page_title": "Guardrail Logs",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/sessions", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_sessions(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard session tracking page (ADK & LangGraph)."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/sessions.html", {
                "request": request,
                "page_title": "Session Tracking",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/api/sessions", tags=["Dashboard - Sessions"])
        def get_sessions_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            runtime: str = "all",
            app_name: Optional[str] = None,
            user_id: Optional[str] = None,
            search: Optional[str] = None,
            page: int = Query(1, ge=1),
            limit: int = Query(50, ge=1, le=200),
            all_workspaces: bool = False,
            exact_app: bool = False,
        ):
            """Get paginated session list across ADK and LangGraph runtimes. app_name
            matches part of the name, or the whole of it with exact_app."""
            return self._get_sessions(
                runtime=runtime,
                app_name=app_name,
                exact_app=exact_app,
                user_id=user_id,
                search=search,
                page=page,
                limit=limit,
                workspace_id=self._view_workspace(ctx, all_workspaces),
                is_platform_admin=ctx.is_platform_admin,
            )

        @self.app.get("/dashboard/api/sessions/detail", tags=["Dashboard - Sessions"])
        def get_session_detail_api(
            request: Request,
            session_id: str = Query(...),
            app_name: str = Query(""),
            user_id: str = Query(""),
            runtime: str = Query("auto"),
            all_workspaces: bool = False,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get complete history of prompts, responses, thoughts, tool calls, and state for a session."""
            every_workspace = self._view_workspace(ctx, all_workspaces) is None
            detail = self._get_session_detail(runtime=runtime, app_name=app_name, user_id=user_id, session_id=session_id)
            if not detail or not (every_workspace or self._session_in_workspace(ctx, detail)):
                raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
            return detail

        @self.app.delete("/dashboard/api/sessions", tags=["Dashboard - Sessions"])
        def delete_session_api(
            request: Request,
            session_id: str = Query(...),
            app_name: str = Query(""),
            user_id: str = Query(""),
            runtime: str = Query("auto"),
            all_workspaces: bool = False,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Delete a conversation whole: its events, files, traces and the texts kept beside it."""
            every_workspace = self._view_workspace(ctx, all_workspaces) is None
            detail = self._get_session_detail(runtime=runtime, app_name=app_name, user_id=user_id, session_id=session_id)
            if not detail or not (every_workspace or self._session_in_workspace(ctx, detail)):
                raise HTTPException(status_code=404, detail=f"Could not delete session {session_id}")
            # The session just checked, not whatever else the query matches
            try:
                deleted = self._delete_session(runtime=detail.get("runtime", runtime),
                                               app_name=detail["app_name"], user_id=detail["user_id"],
                                               session_id=session_id)
            except Exception as e:
                logger.error(f"Session {session_id} not deleted: {e}")
                raise HTTPException(status_code=503, detail="The conversation could not be deleted whole. "
                                                            "Is the agent server running? Try again.")
            if not deleted:
                raise HTTPException(status_code=404, detail=f"Could not delete session {session_id}")
            return {"success": True, "message": f"Session {session_id} deleted successfully"}

        @self.app.get("/dashboard/api/sessions/agents", tags=["Dashboard - Sessions"])
        def get_session_agents(ctx: RequestContext = Depends(get_request_context), all_workspaces: bool = False):
            """The names of the agents that have conversations, those in Session Tracking's list."""
            view = self._view_workspace(ctx, all_workspaces)
            with self._conversation_store() as store:
                return {"agents": self._agents_with_conversations(ctx, store, view)}

        @self.app.post("/dashboard/api/sessions/delete-older", tags=["Dashboard - Sessions"])
        def delete_older_sessions(request: Request, body: Dict[str, Any] = Body(...), all_workspaces: bool = False,
                                  ctx: RequestContext = Depends(get_request_context)):
            """Delete whole the conversations whose last message is older than `days`: those of
            `agent_name`, or of every agent. 409 with `conversations_to_delete` until `confirm`
            is true. Then one call deletes for some seconds, oldest first, and answers with how
            many it `deleted`, how many `failed` and how many are `remaining`: call it again for
            those. One that waits for an approval or an operator is left out."""
            from shared.utils import conversation_retention as retention
            days, agent_name = body.get("days"), body.get("agent_name")
            if not retention.valid_days(days):
                raise HTTPException(status_code=400, detail=f"days must be between 1 and {retention.MAX_DAYS}")
            if agent_name is not None and not isinstance(agent_name, str):
                raise HTTPException(status_code=400, detail="agent_name must be an agent's name")
            view = self._view_workspace(ctx, all_workspaces)
            if agent_name and view is not None:
                self._require_in_workspace(ctx, agent_name=agent_name)
            with self._conversation_store() as store:
                names = [agent_name] if agent_name else self._agents_with_conversations(ctx, store, view)
                if body.get("confirm") is not True:
                    due = sum(store.count(name, days) for name in names)
                    return self._ask_to_confirm(due, "delete") if due else {"deleted": 0, "failed": 0, "remaining": 0}
                workspaces = {name: agent_workspace_for(store.session, name, ctx.is_platform_admin) for name in names}
                deleted, failed, answered = retention.delete_older(store, names, days, self._delete_session)
                for name, count in deleted.items():
                    audit_service.log(ctx.user_id, audit_service.ACTION_CONVERSATIONS_DELETE,
                                      audit_service.RESOURCE_AGENT, resource_id=name,
                                      details={"deleted": count, "older_than_days": days},
                                      request=request, workspace_id=workspaces[name])
                if not answered:
                    raise HTTPException(status_code=503, detail="The agent server doesn't answer, so the rest was "
                                                                "not deleted. Is it running? Try again.")
                store.session.rollback()
                return {"deleted": sum(deleted.values()), "failed": sum(failed.values()),
                        "remaining": sum(store.count(name, days) for name in names)}

        @self.app.get("/dashboard/api/conversation-retention", tags=["Dashboard - Sessions"])
        def get_conversation_retention(ctx: RequestContext = Depends(get_request_context),
                                       agent_name: Optional[str] = Query(None)):
            """The workspace's default for how many days conversations are kept, null for
            no end. With agent_name: also what is in force for that agent, and whether its
            saved time waits for a confirmation."""
            from shared.utils import conversation_retention as retention
            if agent_name:
                self._require_in_workspace(ctx, agent_name=agent_name)
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                default = retention.workspace_default(session, ctx.workspace_id)
                result: Dict[str, Any] = {"workspace_days": default}
                agent = session.query(self.AgentConfig).filter(
                    self.AgentConfig.name == agent_name).first() if agent_name else None
                if agent:
                    in_force = retention.days_in_force(agent, default)
                    saved = retention.days_of(retention.setting_of(agent.tool_config), default)
                    result.update(days_in_force=in_force, waits_for_confirmation=saved != in_force)
                return result
            finally:
                session.close()

        @self.app.put("/dashboard/api/conversation-retention", tags=["Dashboard - Sessions"])
        def set_conversation_retention(request: Request, body: Dict[str, Any] = Body(...),
                                       ctx: RequestContext = Depends(get_request_context)):
            """Set the workspace's default: `days`, or null to keep conversations. It counts
            for every agent without a time of its own. 409 with `conversations_to_delete`
            when it would delete conversations, until `confirm` is true."""
            from shared.utils import conversation_retention as retention
            from shared.utils.models import WorkspaceSetting
            days = body.get("days")
            if days is not None and not retention.valid_days(days):
                raise HTTPException(status_code=400, detail=f"days must be between 1 and {retention.MAX_DAYS}, or null")
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                before = retention.workspace_default(session, ctx.workspace_id)
                if body.get("confirm") is not True:
                    now = {k.app_name: k.days for k in retention.kept_in(session, ctx.workspace_id, before)}
                    due = self._due_conversations(session, [
                        k for k in retention.kept_in(session, ctx.workspace_id, days)
                        if retention.is_shorter(k.days, now.get(k.app_name))])
                    if due:
                        return self._ask_to_confirm(due)
                session.merge(WorkspaceSetting(workspace_id=ctx.workspace_id, setting_key=retention.WORKSPACE_KEY,
                                               value=None if days is None else str(days), updated_by=ctx.user_id))
                session.commit()
            except IntegrityError:
                session.rollback()
                raise HTTPException(status_code=409, detail="The time could not be saved; try again")
            finally:
                session.close()
            if before != days:
                audit_service.log(ctx.user_id, audit_service.ACTION_WORKSPACE_SETTING_UPDATE,
                                  audit_service.RESOURCE_WORKSPACE_SETTING, resource_id=retention.WORKSPACE_KEY,
                                  details={"from": before, "to": days}, request=request,
                                  workspace_id=ctx.workspace_id)
            return {"success": True, "workspace_days": days}

        @self.app.get("/dashboard/wizard-leads", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_wizard_leads(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard page listing leads captured by the public Agent Builder Wizard."""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/wizard_leads.html", {
                "request": request,
                "page_title": "Wizard Leads",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/api/wizard/leads", tags=["Dashboard - Wizard"])
        def get_wizard_leads(request: Request, ctx: RequestContext = Depends(get_request_context),
                                   status: Optional[str] = None, search: Optional[str] = None,
                                   partner: Optional[str] = None, limit: int = 200):
            """List wizard leads: NEW first, then newest first. Optional status/partner filter + text search."""
            from shared.utils.models import WizardLead, WizardSession, WidgetApiKey
            from sqlalchemy import case, or_
            session = self.db_client.get_session()
            try:
                q = session.query(WizardLead)
                if status:
                    q = q.filter(WizardLead.status == status)
                if partner:
                    q = q.filter(WizardLead.partner_key == partner)
                if search:
                    like = f"%{search.strip()}%"
                    q = q.filter(or_(
                        WizardLead.name.ilike(like),
                        WizardLead.email.ilike(like),
                        WizardLead.company.ilike(like),
                    ))
                new_first = case((WizardLead.status == 'new', 0), else_=1)
                leads = q.order_by(new_first, WizardLead.created_at.desc()).limit(limit).all()

                # Flag whether each trial's widget key is still live (not yet TTL-cleaned).
                keys = [l.trial_widget_key for l in leads if l.trial_widget_key]
                alive = set()
                if keys:
                    rows = session.query(WidgetApiKey.api_key).filter(
                        WidgetApiKey.api_key.in_(keys), WidgetApiKey.is_active == True  # noqa: E712
                    ).all()
                    alive = {r[0] for r in rows}

                # Fetch root_agent_name from the linked wizard sessions in one query.
                session_ids = [l.wizard_session_id for l in leads if l.wizard_session_id]
                agent_name_by_session: dict = {}
                if session_ids:
                    ws_rows = session.query(WizardSession.id, WizardSession.root_agent_name).filter(
                        WizardSession.id.in_(session_ids)
                    ).all()
                    agent_name_by_session = {r[0]: r[1] for r in ws_rows}

                out = []
                for l in leads:
                    d = l.to_dict()
                    d["trial_alive"] = bool(l.trial_widget_key and l.trial_widget_key in alive)
                    d["trial_agent_name"] = agent_name_by_session.get(l.wizard_session_id)
                    out.append(d)
                return {"leads": out}
            finally:
                session.close()

        @self.app.patch("/dashboard/api/wizard/leads/{lead_id}", tags=["Dashboard - Wizard"])
        def update_wizard_lead(lead_id: int, request: Request,
                                     ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Update a lead's status (new|contacted|converted|archived)."""
            from shared.utils.models import WizardLead
            body = json.loads(request_raw)
            new_status = (body.get("status") or "").strip()
            if new_status not in {"new", "contacted", "converted", "archived"}:
                raise HTTPException(status_code=400, detail="Invalid status")
            session = self.db_client.get_session()
            try:
                lead = session.query(WizardLead).filter(WizardLead.id == lead_id).first()
                if not lead:
                    raise HTTPException(status_code=404, detail="Lead not found")
                lead.status = new_status

                # Archiving frees the trial immediately — but snapshot the agent first so
                # it isn't lost, then delete the trial project/agent/key. The lead survives.
                release_pid = None
                if new_status == "archived" and lead.trial_project_id:
                    if not lead.agent_snapshot:
                        try:
                            export = self._export_agent_configs(project_id=lead.trial_project_id)
                            if export and "error" not in export:
                                lead.agent_snapshot = json.dumps(export)
                        except Exception as exc:
                            logger.warning("Snapshot before archive failed: %s", exc)
                    release_pid = lead.trial_project_id

                session.commit()

                released = False
                if release_pid:
                    from shared.utils.wizard.cleanup import release_trial
                    released = bool(release_trial(release_pid).get("released"))
                    session.refresh(lead)

                return {"success": True, "lead": lead.to_dict(), "trial_released": released}
            except HTTPException:
                session.rollback()
                raise
            except Exception as exc:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(exc))
            finally:
                session.close()

        @self.app.get("/dashboard/wizard-pricing", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_wizard_pricing(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard page to edit Agent Builder Wizard tier prices and currencies."""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/wizard_pricing.html", {
                "request": request,
                "page_title": "Wizard Pricing",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/api/wizard/pricing", tags=["Dashboard - Wizard"])
        def get_wizard_pricing(request: Request, ctx: RequestContext = Depends(get_request_context),
                                     partner: Optional[str] = None):
            """Return the effective wizard pricing config (global or for a partner)."""
            from shared.utils.wizard import pricing
            return pricing.get_pricing_config_for_admin(partner or None)

        @self.app.put("/dashboard/api/wizard/pricing", tags=["Dashboard - Wizard"])
        def update_wizard_pricing(request: Request, ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Save wizard tier prices + default currency, global or for a partner (admin only)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.wizard import pricing
            body = json.loads(request_raw)
            try:
                saved = pricing.save_pricing_config(
                    self.db_client,
                    default_currency=body.get("default_currency"),
                    prices=body.get("prices") or {},
                    show_from=body.get("show_from") or {},
                    partner=(body.get("partner") or "").strip() or None,
                )
                return {"success": True, **saved}
            except Exception as exc:
                raise HTTPException(status_code=500, detail=str(exc))

        @self.app.get("/dashboard/api/wizard/partners", tags=["Dashboard - Wizard"])
        def list_wizard_partners(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """List embedding partners/sites."""
            from shared.utils.wizard import partners as partners_svc
            return {"partners": partners_svc.list_partners()}

        @self.app.post("/dashboard/api/wizard/partners", tags=["Dashboard - Wizard"])
        def upsert_wizard_partner(request: Request, ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Create or update a partner (admin only)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.wizard import partners as partners_svc
            body = json.loads(request_raw)
            res = partners_svc.upsert_partner(
                partner_key=(body.get("partner_key") or "").strip(),
                name=body.get("name"),
                allowed_origins=body.get("allowed_origins") if body.get("allowed_origins") is not None else None,
                contact_email=body.get("contact_email"),
                default_lang=body.get("default_lang"),
                is_active=body.get("is_active", True),
            )
            if res.get("error"):
                raise HTTPException(status_code=400, detail=res["error"])
            return {"success": True, "partner": res}

        @self.app.delete("/dashboard/api/wizard/partners/{partner_key}", tags=["Dashboard - Wizard"])
        def delete_wizard_partner(partner_key: str, request: Request,
                                        ctx: RequestContext = Depends(get_request_context)):
            """Delete a partner (admin only)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.wizard import partners as partners_svc
            return partners_svc.delete_partner(partner_key)

        @self.app.get("/dashboard/shop-orders", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_shop_orders(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Dashboard page listing orders placed through the e-commerce MCP, grouped by partner."""
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/wizard_orders.html", {
                "request": request,
                "page_title": "Shop Orders",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/api/shop/orders", tags=["Dashboard - Wizard"])
        def get_shop_orders(request: Request, ctx: RequestContext = Depends(get_request_context),
                                  status: Optional[str] = None, partner: Optional[str] = None,
                                  search: Optional[str] = None, limit: int = 200):
            """List shop orders: NEW first, then newest first. Optional status/partner filter + text search."""
            from shared.utils.models import ShopOrder
            from sqlalchemy import case, or_
            session = self.db_client.get_session()
            try:
                q = session.query(ShopOrder)
                if status:
                    q = q.filter(ShopOrder.status == status)
                if partner:
                    q = q.filter(ShopOrder.partner_key == partner)
                if search:
                    like = f"%{search.strip()}%"
                    q = q.filter(or_(
                        ShopOrder.customer_name.ilike(like),
                        ShopOrder.customer_email.ilike(like),
                        ShopOrder.order_id.ilike(like),
                    ))
                new_first = case((ShopOrder.status == 'new', 0), else_=1)
                orders = q.order_by(new_first, ShopOrder.created_at.desc()).limit(limit).all()
                return {"orders": [o.to_dict() for o in orders]}
            finally:
                session.close()

        @self.app.patch("/dashboard/api/shop/orders/{order_pk}", tags=["Dashboard - Wizard"])
        def update_shop_order(order_pk: int, request: Request,
                                    ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Update an order's status (new|contacted|fulfilled|cancelled)."""
            from shared.utils.models import ShopOrder
            body = json.loads(request_raw)
            new_status = (body.get("status") or "").strip()
            if new_status not in {"new", "contacted", "fulfilled", "cancelled"}:
                raise HTTPException(status_code=400, detail="Invalid status")
            session = self.db_client.get_session()
            try:
                order = session.query(ShopOrder).filter(ShopOrder.id == order_pk).first()
                if not order:
                    raise HTTPException(status_code=404, detail="Order not found")
                order.status = new_status
                session.commit()
                return {"success": True}
            finally:
                session.close()

        @self.app.delete("/dashboard/api/shop/orders/{order_pk}", tags=["Dashboard - Wizard"])
        def delete_shop_order(order_pk: int, request: Request,
                                    ctx: RequestContext = Depends(get_request_context)):
            """Delete an order (admin only)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.models import ShopOrder
            session = self.db_client.get_session()
            try:
                order = session.query(ShopOrder).filter(ShopOrder.id == order_pk).first()
                if not order:
                    raise HTTPException(status_code=404, detail="Order not found")
                session.delete(order)
                session.commit()
                return {"success": True}
            finally:
                session.close()

        @self.app.post("/dashboard/api/wizard/leads/{lead_id}/convert", tags=["Dashboard - Wizard"])
        def convert_wizard_lead(lead_id: int, request: Request,
                                      ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Convert a lead's live trial into a permanent agent (rename project + keep widget)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.models import WizardLead
            from shared.utils.wizard.provisioning_service import WizardProvisioningService
            body = json.loads(request_raw)
            session = self.db_client.get_session()
            try:
                lead = session.query(WizardLead).filter(WizardLead.id == lead_id).first()
                if not lead:
                    raise HTTPException(status_code=404, detail="Lead not found")
                if not lead.trial_project_id:
                    raise HTTPException(status_code=400, detail="This lead has no live trial to convert.")
                project_name = (body.get("project_name") or "").strip() or (lead.company or "").strip() or None

                svc = WizardProvisioningService(self)
                result = svc.promote_trial(lead.trial_project_id, project_name)
                if result.get("error"):
                    raise HTTPException(status_code=400, detail=result["error"])

                lead.status = "converted"
                session.commit()
                # The trial project is now permanent; refresh ADK so the agent stays loaded.
                try:
                    from shared.utils.utils import get_adk_config
                    import httpx
                    adk = get_adk_config()
                    with httpx.Client(timeout=30.0) as client:
                        client.post(f"http://{adk['adk_host']}:{adk['adk_port']}/api/reload-all-agents")
                except Exception:
                    pass
                return {"success": True, **result}
            except HTTPException:
                session.rollback()
                raise
            except Exception as exc:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(exc))
            finally:
                session.close()

        @self.app.get("/dashboard/api/wizard/leads/{lead_id}/snapshot", tags=["Dashboard - Wizard"])
        def download_wizard_lead_snapshot(lead_id: int, request: Request,
                                                ctx: RequestContext = Depends(get_request_context)):
            """Download the captured trial agent JSON snapshot for a lead."""
            from shared.utils.models import WizardLead
            from fastapi.responses import Response
            session = self.db_client.get_session()
            try:
                lead = session.query(WizardLead).filter(WizardLead.id == lead_id).first()
                if not lead or not lead.agent_snapshot:
                    raise HTTPException(status_code=404, detail="No snapshot for this lead")
                return Response(
                    content=lead.agent_snapshot,
                    media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="wizard_lead_{lead_id}_agent.json"'},
                )
            finally:
                session.close()

        @self.app.delete("/dashboard/api/wizard/leads/{lead_id}", tags=["Dashboard - Wizard"])
        def delete_wizard_lead(lead_id: int, request: Request,
                                     ctx: RequestContext = Depends(get_request_context)):
            """Permanently delete an archived lead and any remaining trial assets (agent, project, memory blocks)."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Admin only")
            from shared.utils.models import WizardLead
            session = self.db_client.get_session()
            try:
                lead = session.query(WizardLead).filter(WizardLead.id == lead_id).first()
                if not lead:
                    raise HTTPException(status_code=404, detail="Lead not found")
                if lead.status != "archived":
                    raise HTTPException(status_code=400, detail="Only archived leads can be deleted")

                release_pid = lead.trial_project_id
                session.delete(lead)
                session.commit()
            except HTTPException:
                session.rollback()
                raise
            except Exception as exc:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(exc))
            finally:
                session.close()

            if release_pid:
                from shared.utils.wizard.cleanup import release_trial
                release_trial(release_pid)

            return {"success": True}

        # API Endpoints for Dashboard
        @self.app.get("/dashboard/api/stats", tags=["Dashboard - Usage Analytics"])
        def get_stats(request: Request, ctx: RequestContext = Depends(get_request_context), days: int = 7,
                            origin: str = "interactive", all_workspaces: bool = False):
            """Get usage statistics. `origin` narrows the latency panel only."""
            return self._get_usage_stats(days, self.resolve_origins(origin),
                                         workspace_id=self._view_workspace(ctx, all_workspaces))

        @self.app.get("/dashboard/api/usage/logs", tags=["Dashboard - Usage Analytics"])
        def get_usage_logs_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            hours: int = Query(24, ge=1, le=24 * 366),
            limit: int = Query(100, ge=1, le=1000),
            page: int = Query(1, ge=1),
            all_workspaces: bool = False,
            agent_name: Optional[str] = None,
        ):
            """Get paginated token usage logs: a member's own in the current workspace
            (My Usage), the workspace's for its admins. With agent_name, one agent's,
            and their totals per model (by_model) and per model and hour (by_hour)."""
            view = self._view_workspace(ctx, all_workspaces)
            if agent_name:
                self._require_in_workspace(ctx, agent_name=agent_name)
            return self._visible_usage_logs(ctx, view, hours, limit, page, agent_name or None)

        @self.app.get("/dashboard/api/usage/logs/export", tags=["Dashboard - Usage Analytics"])
        def export_usage_logs(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            hours: int = Query(24, ge=1, le=24 * 366),
            all_workspaces: bool = False,
        ):
            """Export the period's token usage logs as CSV, newest first, at most 10,000
            rows: those GET /dashboard/api/usage/logs lists for the caller; every
            workspace's, each row with its workspace, with all_workspaces."""
            view = self._view_workspace(ctx, all_workspaces)
            result = self._visible_usage_logs(ctx, view, hours, self.USAGE_EXPORT_MAX_ROWS)
            if "logs" not in result:
                raise HTTPException(status_code=500, detail="Usage logs could not be read")
            columns = list(self.USAGE_EXPORT_COLUMNS)
            if view is None:
                columns += ["workspace_id", "workspace"]
            out = io.StringIO()
            writer = csv.writer(out)
            writer.writerow(columns)
            writer.writerows([self._csv_cell(log[column]) for column in columns] for log in result["logs"])
            # The byte order mark tells Excel the file is UTF-8
            return Response(content=out.getvalue().encode("utf-8-sig"), media_type="text/csv",
                            headers={"Content-Disposition": "attachment; filename=usage_logs.csv"})

        @self.app.get("/dashboard/api/rate-limits", tags=["Dashboard - Rate Limits"])
        def get_rate_limits_api(request: Request, ctx: RequestContext = Depends(get_request_context), scope: Optional[str] = None):
            """Get rate limit configs, optionally filtered by scope (user, agent, project,
            workspace)."""
            from shared.utils.rate_limit_service import get_rate_limit_service
            svc = get_rate_limit_service()
            configs = svc.get_configs(scope=scope, workspace_id=ctx.workspace_id)
            return {"configs": configs}

        @self.app.get("/dashboard/api/rate-limits/usage", tags=["Dashboard - Rate Limits"])
        async def get_rate_limit_usage_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            user_id: Optional[str] = None,
            agent_name: Optional[str] = None,
            project_id: Optional[int] = None,
            include_sub_agents: bool = False,
            workspace: bool = False,
            integration_id: Optional[int] = None,
            app_id: Optional[int] = None,
        ):
            """Get current usage vs limits for user/agent/project, a user's in this
            workspace; with workspace=true, the whole workspace's; with integration_id
            or app_id, what the people of that channel integration or client app did
            together."""
            from shared.utils.rate_limit_service import get_rate_limit_service
            svc = get_rate_limit_service()
            if workspace:
                usage = await asyncio.to_thread(svc.get_workspace_usage, ctx.workspace_id)
            elif integration_id is not None:
                usage = await asyncio.to_thread(self._integration_usage, ctx, integration_id)
            elif app_id is not None:
                usage = await asyncio.to_thread(self._client_app_usage, ctx, app_id)
            else:
                await run_in_threadpool(self._require_in_workspace, ctx, agent_name=agent_name, project_id=project_id)
                usage = svc.get_usage_snapshot(
                    user_id=user_id,
                    agent_name=agent_name,
                    project_id=project_id,
                    include_sub_agents=include_sub_agents,
                    workspace_id=ctx.workspace_id,
                )
            return {
                "requests_last_min": usage.requests_last_min,
                "tokens_last_hour": usage.tokens_last_hour,
                "tokens_last_day": usage.tokens_last_day,
                "tokens_last_month": usage.tokens_last_month,
                "usd_last_day": usage.usd_last_day,
                "usd_last_month": usage.usd_last_month,
                "unpriced_calls_day": usage.unpriced_calls_day,
                "unpriced_calls_month": usage.unpriced_calls_month,
            }

        @self.app.post("/dashboard/api/rate-limits", tags=["Dashboard - Rate Limits"])
        def upsert_rate_limit_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Create or update rate limit config. A workspace budget (scope workspace)
            is the current workspace's, whatever scope_id says."""
            from shared.utils.rate_limit_service import (
                GROUP_SCOPES, NOT_FOR_INTEGRATION, NOT_FOR_WORKSPACE, SCOPES, get_rate_limit_service,
            )
            body = json.loads(request_raw)
            scope = body.get("scope")
            if scope == "workspace":
                body["scope_id"] = str(ctx.workspace_id)
                given = [key for key in NOT_FOR_WORKSPACE if body.get(key) not in (None, "")]
                if given:
                    raise HTTPException(status_code=400,
                                        detail=f"A workspace budget can't have {', '.join(given)}")
            if scope in GROUP_SCOPES:
                given = [key for key in NOT_FOR_INTEGRATION if body.get(key) not in (None, "")]
                if given or body.get("block_unpriced"):
                    raise HTTPException(status_code=400, detail=f"An {scope}'s limit can't have "
                                        f"{', '.join(given or ['block_unpriced'])}")
            scope_id = body.get("scope_id")
            if not scope or not scope_id:
                raise HTTPException(status_code=400, detail="scope and scope_id required")
            if scope not in SCOPES:
                raise HTTPException(status_code=400,
                                    detail="scope must be user, agent, project, workspace, integration or app")
            self._require_scope_in_workspace(ctx, scope, str(scope_id))
            import math
            budgets = {}
            for key in ("usd_per_day", "usd_per_month"):
                value = body.get(key)
                if value is None or value == "":
                    budgets[key] = None
                elif isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not math.isfinite(value) or value < 0:
                    raise HTTPException(status_code=400, detail=f"{key} must be a number of dollars, 0 or more")
                else:
                    budgets[key] = float(value)
            switches = {}
            for key in ("block_unpriced", "include_sub_agents"):
                value = body.get(key, False)
                if not isinstance(value, bool):
                    raise HTTPException(status_code=400, detail=f"{key} must be true or false")
                switches[key] = value
            if scope != "agent":
                switches["include_sub_agents"] = False
            svc = get_rate_limit_service()
            result = svc.upsert_config(
                scope=scope,
                scope_id=str(scope_id),
                workspace_id=ctx.workspace_id,
                requests_per_minute=body.get("requests_per_minute"),
                tokens_per_hour=body.get("tokens_per_hour"),
                tokens_per_day=body.get("tokens_per_day"),
                tokens_per_month=body.get("tokens_per_month"),
                max_tokens_per_request=body.get("max_tokens_per_request"),
                usd_per_day=budgets["usd_per_day"],
                usd_per_month=budgets["usd_per_month"],
                block_unpriced=switches["block_unpriced"],
                include_sub_agents=switches["include_sub_agents"],
                action_on_limit=body.get("action_on_limit", "block"),
                alert_thresholds=body.get("alert_thresholds", [80, 90, 100]),
                alert_webhook_url=body.get("alert_webhook_url"),
            )
            if not result:
                raise HTTPException(status_code=500, detail="Failed to save config")
            return result

        @self.app.delete("/dashboard/api/rate-limits/{scope}/{scope_id:path}", tags=["Dashboard - Rate Limits"])
        def delete_rate_limit_api(
            scope: str,
            scope_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Delete rate limit config."""
            from shared.utils.rate_limit_service import SCOPES, get_rate_limit_service
            if scope not in SCOPES:
                raise HTTPException(status_code=400,
                                    detail="scope must be user, agent, project, workspace, integration or app")
            svc = get_rate_limit_service()
            if not svc.delete_config(scope=scope, scope_id=scope_id, workspace_id=ctx.workspace_id):
                raise HTTPException(status_code=404, detail="Config not found")
            return {"deleted": True}

        @self.app.get("/dashboard/api/traces", tags=["Dashboard - Traces"])
        def get_traces_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            hours: int = 24,
            limit: int = 50,
            trace_id: Optional[str] = None,
            all_workspaces: bool = False,
            agent_name: Optional[str] = None,
        ):
            """Get traces from trace_spans table for dashboard viewer; with agent_name,
            the traces that ran that agent."""
            if agent_name:
                self._require_in_workspace(ctx, agent_name=agent_name)
            return self._get_traces(hours, limit, trace_id,
                                    workspace_id=self._view_workspace(ctx, all_workspaces),
                                    is_platform_admin=ctx.is_platform_admin,
                                    agent_name=agent_name or None)

        @self.app.get("/dashboard/api/traces/sessions", tags=["Dashboard - Traces"])
        def get_replay_sessions_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            hours: int = Query(24, ge=1, le=24 * 30),
            limit: int = Query(50, ge=1, le=200),
            project_id: Optional[int] = None,
        ):
            """Sessions with traced turns, for the Visual Builder's replay picker; a project's only with project_id."""
            return self._list_replay_sessions(hours, limit, project_id, workspace_id=ctx.workspace_id,
                                              is_platform_admin=ctx.is_platform_admin)

        @self.app.get("/dashboard/api/traces/replay", tags=["Dashboard - Traces"])
        def get_session_replay_api(
            request: Request,
            session_id: str,
            ctx: RequestContext = Depends(get_request_context),
            hours: int = Query(168, ge=1, le=24 * 90),
        ):
            """One session's traced turns as replay timelines: agents, model calls, tools, fallbacks."""
            return self._get_session_replay(session_id, hours, workspace_id=ctx.workspace_id,
                                            is_platform_admin=ctx.is_platform_admin)

        @self.app.get("/dashboard/api/users", tags=["Dashboard - Users"])
        def get_users(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Get all users."""
            return {"users": self._get_all_users()}

        @self.app.get("/dashboard/api/users/waiting", tags=["Dashboard - Users"])
        def get_waiting_users(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """How many new sign-ups wait to be let in: the count beside Users."""
            from shared.utils.signup_notify import waiting
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                return {"total": waiting(session)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/projects", tags=["Dashboard - Projects"])
        def get_projects_api(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """The current workspace's projects."""
            return {"projects": self._get_all_projects(ctx.workspace_id)}

        @self.app.post("/dashboard/api/projects", tags=["Dashboard - Projects"])
        def create_project_api(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            name: str = Form(...),
            description: str = Form("")
        ):
            """Create a project in the current workspace."""
            project = self._create_project(name, description, ctx.workspace_id)
            audit_service.log(ctx.user_id, audit_service.ACTION_PROJECT_CREATE,
                              audit_service.RESOURCE_PROJECT, resource_id=project["id"],
                              details={"name": project["name"]}, request=request)
            return {"success": True, "project": project}

        @self.app.put("/dashboard/api/projects/{project_id}", tags=["Dashboard - Projects"])
        def update_project_api(
            project_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            name: str = Form(...),
            description: str = Form("")
        ):
            """Update a project of the current workspace."""
            project = self._update_project(project_id, name, description, ctx.workspace_id)
            audit_service.log(ctx.user_id, audit_service.ACTION_PROJECT_UPDATE,
                              audit_service.RESOURCE_PROJECT, resource_id=project_id,
                              details={"name": project["name"]}, request=request)
            return {"success": True, "project": project}

        @self.app.delete("/dashboard/api/projects/{project_id}", tags=["Dashboard - Projects"])
        def delete_project_api(
            project_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Delete a project of the current workspace."""
            result = self._delete_project(project_id, ctx.workspace_id)
            # The project is gone, so the entry can't find its workspace through it
            audit_service.log(ctx.user_id, audit_service.ACTION_PROJECT_DELETE,
                              audit_service.RESOURCE_PROJECT, resource_id=project_id,
                              request=request, workspace_id=ctx.workspace_id)
            return {"success": True, **result}

        def other_workspace(ctx: RequestContext, project_id: int, target_workspace_id: Any) -> int:
            """The workspace a project moves to: 404 unless it is another one the caller is
            an owner or admin of, and the project one of theirs here."""
            from server.workspace_routes import workspace_targets
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            self._require_in_workspace(ctx, project_id=project_id)
            try:
                target_workspace_id = int(target_workspace_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="target_workspace_id is required")
            if target_workspace_id not in {w["id"] for w in workspace_targets(
                    ctx.user_id, ctx.is_platform_admin, ctx.workspace_id)}:
                raise HTTPException(status_code=404, detail="Workspace not found")
            return target_workspace_id

        @self.app.get("/dashboard/api/projects/{project_id}/move-to-workspace", tags=["Dashboard - Projects"])
        def preview_project_move(
            project_id: int,
            target_workspace_id: Optional[str] = None,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """What moving a project and its agents to another workspace would do, and what
            is in the way ("blocked"). Changes nothing."""
            target = other_workspace(ctx, project_id, target_workspace_id)
            result = self._move_project(project_id, target, apply=False, platform_admin=ctx.is_platform_admin)
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500), detail=result["error"])
            return result

        @self.app.post("/dashboard/api/projects/{project_id}/move-to-workspace", tags=["Dashboard - Projects"])
        def move_project_to_workspace(
            project_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Move a project's agents and memory blocks to a new project of the same name in
            another workspace the caller is an owner or admin of, without their keys
            (#498). The project stays here with what can't leave. 409 with what is in the
            way ("blocked"), and nothing changed."""
            body = json.loads(request_raw)
            target = other_workspace(ctx, project_id, body.get("target_workspace_id"))
            result = self._move_project(project_id, target, apply=True, changed_by=ctx.user_id,
                                        platform_admin=ctx.is_platform_admin, request=request)
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500), detail=result["error"])
            if result["blocked"]:
                return JSONResponse(status_code=409, content=result)
            return result

        @self.app.post("/dashboard/api/users", tags=["Dashboard - Users"])
        def create_user(request: Request, ctx: RequestContext = Depends(get_request_context), user_id: str = Form(...), roles: str = Form(...)):
            """Create a new user."""
            try:
                import json
                if is_reserved_user_id(user_id):
                    return {"success": False,
                            "message": "That user id is reserved for widget visitors and the trigger runner"}
                roles_list = json.loads(roles) if roles else ["user"]
                success = self._create_user(user_id, roles_list)
                if success:
                    audit_service.log(ctx.user_id, audit_service.ACTION_USER_CREATE, audit_service.RESOURCE_USER, resource_id=user_id, details={"roles": roles_list}, request=request)
                return {"success": success, "message": "User created successfully" if success else "Failed to create user"}
            except json.JSONDecodeError:
                return {"success": False, "message": "Invalid roles format"}

        @self.app.put("/dashboard/api/users/{user_id}", tags=["Dashboard - Users"])
        def update_user(user_id: str, request: Request, ctx: RequestContext = Depends(get_request_context), roles: str = Form(...), profile_data: str = Form(None),
                        clear_profile: str = Form(None)):
            """Update a user's platform roles (admin, pending) and profile data: the text
            written before 2.5 (documents/design/profile-facts.md), which clear_profile
            empties. Agent roles
            are a workspace's, set on its Members page (server/member_routes.py). Roles the
            user already has may stay: a widget visitor's widget, a system caller's agent
            roles (shared/utils/workspaces.py, SYSTEM_CALLERS)."""
            try:
                import json
                # A widget visitor or a system caller is given no platform role here
                reserved = is_reserved_user_id(user_id)
                settable = () if reserved else ("admin", "pending")
                roles_list = json.loads(roles) if roles else []
                user = self.user_service.get_user_by_id(user_id) if self.user_service else None
                current = set(user.get_roles()) if user else set()
                if not isinstance(roles_list, list) or any(
                        not isinstance(r, str) or (r not in settable and r not in current) for r in roles_list):
                    return {"success": False, "message": (
                        "A widget visitor or a system caller is given no platform role; its "
                        "roles stay as they are." if reserved else
                        f"Only the platform roles {', '.join(settable)} are set here. Set agent "
                        "roles on each workspace's Members page.")}
                profile_data_value = profile_data if profile_data else ("" if clear_profile else None)
                success = self._update_user(user_id, roles_list, profile_data_value)
                if success:
                    audit_service.log(ctx.user_id, audit_service.ACTION_USER_UPDATE, audit_service.RESOURCE_USER, resource_id=user_id, details={"roles": roles_list}, request=request)
                return {"success": success, "message": "User updated successfully" if success else "Failed to update user"}
            except json.JSONDecodeError:
                return {"success": False, "message": "Invalid roles format"}

        @self.app.delete("/dashboard/api/users/{user_id}", tags=["Dashboard - Users"])
        def delete_user(user_id: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Delete a user."""
            success = self._delete_user(user_id)
            if success:
                audit_service.log(ctx.user_id, audit_service.ACTION_USER_DELETE, audit_service.RESOURCE_USER, resource_id=user_id, request=request)
            return {"success": success, "message": "User deleted successfully" if success else "Failed to delete user"}

        @self.app.post("/dashboard/api/users/cleanup", tags=["Dashboard - Users"])
        def trigger_user_cleanup(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Manually trigger temporary user cleanup."""
            if not ctx.is_platform_admin:
                from fastapi import HTTPException
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.user_cleanup import cleanup_inactive_users
            try:
                ttl_param = request.query_params.get("ttl_days")
                ttl_days = int(ttl_param) if ttl_param else None
                result = cleanup_inactive_users(ttl_days=ttl_days)
                if "error" in result:
                    return {"success": False, "error": result["error"]}
                return {"success": True, "removed_users": result["removed_users"]}
            except Exception as e:
                return {"success": False, "error": str(e)}

        # ---------- Personal Access Tokens API ----------
        @self.app.post("/dashboard/api/feedback", tags=["Dashboard - Feedback"])
        def submit_feedback(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Record a thumbs up/down from the workroom chat."""
            from shared.utils.feedback_service import get_feedback_service

            body = json.loads(request_raw)
            session_id = (body.get("session_id") or "").strip()
            message_id = (body.get("message_id") or "").strip()
            rating = (body.get("rating") or "").strip()
            if not session_id or not message_id:
                raise HTTPException(status_code=400,
                                    detail="session_id and message_id are required")
            if rating not in ("up", "down"):
                raise HTTPException(status_code=400, detail="rating must be 'up' or 'down'")

            agent_name = (body.get("agent_name") or "").strip()
            user_id = (body.get("user_id") or "").strip() or ctx.user_id
            if not agent_name:
                raise HTTPException(status_code=400, detail="agent_name is required")
            # The rating is the caller's, on a session of theirs with an agent of their
            # workspace: the eval pages later show its question and answer
            if user_id != ctx.user_id and not ctx.is_admin:
                raise HTTPException(status_code=404, detail="Session not found")
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self._get_session_detail(runtime="auto", app_name=agent_name,
                                            user_id=user_id, session_id=session_id):
                raise HTTPException(status_code=404, detail="Session not found")
            project_id = None
            if self.db_client:
                # Resolved from the agent rather than trusted from the body
                db = self.db_client.get_session()
                if db:
                    try:
                        row = db.query(self.AgentConfig.project_id).filter(
                            self.AgentConfig.name == agent_name).first()
                        project_id = row[0] if row else None
                    except Exception:
                        project_id = None
                    finally:
                        db.close()

            comment = body.get("comment")
            result = get_feedback_service().submit(
                session_id=session_id, message_id=message_id, rating=rating,
                agent_name=agent_name, project_id=project_id,
                comment=comment if isinstance(comment, str) else None,
            )
            if not result:
                raise HTTPException(status_code=500, detail="Failed to record feedback")
            return {"feedback": {"message_id": result["message_id"],
                                 "rating": result["rating"]}}

        @self.app.get("/dashboard/api/feedback", tags=["Dashboard - Feedback"])
        def list_session_feedback(
            request: Request,
            session_id: str,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Ratings already given in a session, so a reloaded chat shows them."""
            from shared.utils.feedback_service import get_feedback_service
            return {"ratings": get_feedback_service().get_for_session(
                session_id, workspace_id=ctx.workspace_id)}

        @self.app.get("/dashboard/api/tokens", tags=["Dashboard - Users"])
        def list_user_tokens(
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get all personal access tokens for the logged-in user."""
            from shared.utils.models import PersonalAccessToken
            db = self.db_client
            session = db.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                tokens = session.query(PersonalAccessToken).filter_by(
                    user_id=ctx.user_id, workspace_id=ctx.workspace_id).all()
                return {"success": True, "tokens": [t.to_dict() for t in tokens]}
            finally:
                session.close()

        @self.app.post("/dashboard/api/tokens", tags=["Dashboard - Users"])
        def create_user_token(
            request: Request,
            body: Dict[str, Any],
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Create a new personal access token."""
            from shared.utils.models import PersonalAccessToken
            from server.pat_auth import dashboard_user_may_hold_token
            import secrets
            import hashlib
            from datetime import datetime, timezone

            # The API refuses a token whose user lacks a role in ALLOWED_API_ROLES
            if not dashboard_user_may_hold_token(request):
                raise HTTPException(
                    status_code=403,
                    detail="Your role does not allow API access, so you cannot create a token",
                )

            name = body.get("name", "Unnamed Token")
            expires_in_days = body.get("expires_in_days")
            if expires_in_days:
                try:
                    expires_in_days = float(expires_in_days)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="expires_in_days must be a number")
                if not math.isfinite(expires_in_days) or expires_in_days <= 0:
                    raise HTTPException(status_code=400, detail="expires_in_days must be a positive number")

            raw_token = f"mate_pat_{secrets.token_urlsafe(32)}"
            token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
            token_prefix = raw_token[:13]
            
            expires_at = None
            if expires_in_days:
                from datetime import timedelta
                try:
                    expires_at = datetime.now(timezone.utc) + timedelta(days=expires_in_days)
                except OverflowError:
                    raise HTTPException(status_code=400, detail="expires_in_days is too large")

            # A token belongs to a users row, which the built-in account has only once it has
            # chatted with an agent: on a new installation its first token failed on the key
            from shared.utils.user_service import get_user_service
            if not get_user_service().get_or_create_user(ctx.user_id, workspace_id=ctx.workspace_id):
                raise HTTPException(status_code=500, detail="Could not record the token's user")

            db = self.db_client
            session = db.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                pat = PersonalAccessToken(
                    token_hash=token_hash,
                    token_prefix=token_prefix,
                    name=name,
                    user_id=ctx.user_id,
                    workspace_id=ctx.workspace_id,
                    expires_at=expires_at
                )
                session.add(pat)
                session.commit()
                
                audit_service.log(ctx.user_id, "pat_create", "personal_access_token", resource_id=str(pat.id), details={"name": name}, request=request,
                                  workspace_id=ctx.workspace_id)
                
                return {
                    "success": True,
                    "token": raw_token,
                    "pat": pat.to_dict()
                }
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.delete("/dashboard/api/tokens/{token_id}", tags=["Dashboard - Users"])
        def revoke_user_token(
            token_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Revoke a personal access token."""
            from shared.utils.models import PersonalAccessToken
            db = self.db_client
            session = db.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                pat = session.query(PersonalAccessToken).filter_by(
                    id=token_id, user_id=ctx.user_id, workspace_id=ctx.workspace_id).first()
                if not pat:
                    raise HTTPException(status_code=404, detail="Token not found")
                
                session.delete(pat)
                session.commit()
                
                audit_service.log(ctx.user_id, "pat_revoke", "personal_access_token", resource_id=str(token_id), request=request,
                                  workspace_id=ctx.workspace_id)
                return {"success": True, "message": "Token revoked successfully"}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.patch("/dashboard/api/tokens/{token_id}", tags=["Dashboard - Users"])
        def extend_user_token(
            token_id: int,
            request: Request,
            body: Dict[str, Any],
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Set when one of the caller's own personal access tokens expires, counted from
            now: expires_in_days, a positive number, or null for never. The token itself stays
            the same, so a client keeps using it; an expired token works again."""
            from shared.utils.models import PersonalAccessToken
            from server.pat_auth import dashboard_user_may_hold_token
            from datetime import datetime, timedelta, timezone

            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                # Another user's token, or one of another workspace, is not found whatever the body says
                pat = session.query(PersonalAccessToken).filter_by(
                    id=token_id, user_id=ctx.user_id, workspace_id=ctx.workspace_id).first()
                if not pat:
                    raise HTTPException(status_code=404, detail="Token not found")
                if "expires_in_days" not in body:
                    raise HTTPException(status_code=400,
                                        detail="expires_in_days is required: a number of days, or null for never")
                days = body["expires_in_days"]
                if days is not None:
                    if isinstance(days, bool):
                        raise HTTPException(status_code=400, detail="expires_in_days must be a number")
                    try:
                        days = float(days)
                    except (TypeError, ValueError):
                        raise HTTPException(status_code=400, detail="expires_in_days must be a number")
                    if not math.isfinite(days) or days <= 0:
                        raise HTTPException(status_code=400, detail="expires_in_days must be a positive number")
                # As when one is created: the API refuses a token whose user lacks a role in ALLOWED_API_ROLES
                if not dashboard_user_may_hold_token(request):
                    raise HTTPException(
                        status_code=403,
                        detail="Your role does not allow API access, so you cannot extend a token",
                    )
                try:
                    expires_at = datetime.now(timezone.utc) + timedelta(days=days) if days is not None else None
                except OverflowError:
                    raise HTTPException(status_code=400, detail="expires_in_days is too large")
                old = pat.to_dict()["expires_at"]
                pat.expires_at = expires_at
                session.commit()
                result = pat.to_dict()
                audit_service.log(ctx.user_id, "pat_extend", "personal_access_token", resource_id=str(token_id),
                                  details={"name": pat.name, "old_expires_at": old, "expires_at": result["expires_at"]},
                                  request=request, workspace_id=ctx.workspace_id)
                return {"success": True, "pat": result}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.put("/dashboard/api/agents/{config_id}/expose", tags=["Dashboard - Agents"])
        def expose_agent(
            config_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Toggle or set agent's expose_as_model flag."""
            self._require_in_workspace(ctx, config_id=config_id)
            body = json.loads(request_raw)
            expose = body.get("expose", False)
            db = self.db_client
            session = db.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                config = session.query(self.AgentConfig).filter(self.AgentConfig.id == config_id).first()
                if not config:
                    raise HTTPException(status_code=404, detail="Agent not found")
                
                # Check if it has parent agents (should only expose root agents)
                parents = config.get_parent_agents() if hasattr(config, 'get_parent_agents') else []
                if expose and parents:
                    raise HTTPException(
                        status_code=400,
                        detail="Only root agents (agents without parent agents) can be exposed as models."
                    )
                
                config.expose_as_model = expose
                session.commit()
                
                self._snapshot_agent_config(session, config, change_type='expose_toggle', changed_by=ctx.user_id)
                audit_service.log(ctx.user_id, "agent_expose_toggle", audit_service.RESOURCE_AGENT, resource_id=config.name, details={"expose": expose}, request=request)
                return {"success": True, "expose_as_model": config.expose_as_model}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.get("/dashboard/api/agents", tags=["Dashboard - Agents"])
        def get_agents(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            project_id: Optional[int] = None
        ):
            """Get all agent configurations."""
            return {"configs": self._get_all_agent_configs(project_id, ctx.workspace_id)}

        @self.app.get("/dashboard/api/agents/export", tags=["Dashboard - Agents"])
        def export_agents(
            request: Request, 
            ctx: RequestContext = Depends(get_request_context),
            search: str = None,
            root_agent: str = None,
            project_id: Optional[int] = None
        ):
            """Export agent configurations as JSON with optional filtering."""
            export_data = self._export_agent_configs(search=search, root_agent=root_agent, project_id=project_id,
                                                     workspace_id=ctx.workspace_id)
            
            if "error" in export_data:
                raise HTTPException(status_code=500, detail=export_data["error"])
            
            return export_data

        # ---- Async Binary Build System ----
        # Stores build state in memory: { build_id: { status, progress, error, build_dir, binary_path, filename } }
        _active_builds: Dict[str, Dict[str, Any]] = {}

        def _run_build_worker(build_id: str, export_data: dict, root_agent: str, app_name: str):
            """Background worker that runs the build process."""
            import tempfile
            import subprocess
            import platform

            build_entry = _active_builds[build_id]
            build_dir = build_entry["build_dir"]
            json_path = os.path.join(build_dir, "agent_export.json")
            output_dir = os.path.join(build_dir, "output")

            try:
                build_entry["progress"] = "Writing agent export..."

                import json as json_mod
                with open(json_path, "w", encoding="utf-8") as f:
                    json_mod.dump(export_data, f)

                project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
                build_script = os.path.join(project_root, "build_standalone_agent.py")

                if not os.path.exists(build_script):
                    build_entry["status"] = "failed"
                    build_entry["error"] = "Build script not found"
                    return

                cmd = [
                    sys.executable, build_script, json_path,
                    "--output-dir", output_dir,
                    "--agent-name", root_agent,
                    "--app-name", app_name,
                    "--build",
                ]

                build_entry["progress"] = "Running PyInstaller build (this may take several minutes)..."
                logger.info(f"[Build {build_id}] Starting binary build for '{root_agent}'")

                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=600,
                    cwd=project_root,
                )

                if result.returncode != 0:
                    error_msg = result.stderr[-2000:] if result.stderr else result.stdout[-2000:]
                    logger.error(f"[Build {build_id}] Build failed: {error_msg}")
                    build_entry["status"] = "failed"
                    build_entry["error"] = error_msg
                    return

                # Find the built binary
                build_entry["progress"] = "Locating and zipping built bundle..."
                dist_dir = os.path.join(output_dir, "dist")
                if not os.path.isdir(dist_dir):
                    build_entry["status"] = "failed"
                    build_entry["error"] = "Build completed but dist/ directory not found"
                    return

                binary_path = None
                system = platform.system().lower()

                import shutil
                import zipfile

                if system == "darwin":
                    # macOS: One-File build ensures Gatekeeper only prompts once
                    app_file_mac = os.path.join(dist_dir, app_name)
                    if os.path.isfile(app_file_mac):
                        zip_path = os.path.join(build_dir, f"{app_name}_mac.zip")
                        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                            # Preserve executable permissions
                            info = zipfile.ZipInfo(app_name)
                            info.external_attr = 0o755 << 16  # -rwxr-xr-x
                            with open(app_file_mac, 'rb') as f:
                                zipf.writestr(info, f.read())
                        binary_path = zip_path
                else:
                    # Windows/Linux: Fast One-Dir builds (dist/AppName folder)
                    app_folder = os.path.join(dist_dir, app_name)
                    if os.path.isdir(app_folder):
                        zip_suffix = "win" if system == "windows" else "linux"
                        zip_path = os.path.join(build_dir, f"{app_name}_{zip_suffix}.zip")
                        shutil.make_archive(
                            os.path.join(build_dir, f"{app_name}_{zip_suffix}"), "zip",
                            dist_dir, app_name
                        )
                        binary_path = zip_path

                if not binary_path or not os.path.exists(binary_path):
                    dist_files = os.listdir(dist_dir)
                    if dist_files:
                        candidate = os.path.join(dist_dir, dist_files[0])
                        # If the only output is a directory, zip it
                        if os.path.isdir(candidate):
                            zip_path = os.path.join(build_dir, f"{app_name}.zip")
                            shutil.make_archive(os.path.join(build_dir, app_name), "zip", dist_dir, dist_files[0])
                            binary_path = zip_path
                        elif os.path.isfile(candidate):
                            binary_path = candidate

                if not binary_path or not os.path.exists(binary_path):
                    build_entry["status"] = "failed"
                    build_entry["error"] = "Build completed but binary not found in dist/"
                    return

                filename = os.path.basename(binary_path)
                file_size = os.path.getsize(binary_path)
                logger.info(f"[Build {build_id}] Success: {filename} ({file_size} bytes)")

                build_entry["status"] = "completed"
                build_entry["binary_path"] = binary_path
                build_entry["filename"] = filename
                build_entry["file_size"] = file_size
                build_entry["progress"] = "Build completed successfully!"

            except subprocess.TimeoutExpired:
                build_entry["status"] = "failed"
                build_entry["error"] = "Build timed out (10-minute limit)"
            except Exception as e:
                logger.error(f"[Build {build_id}] Error: {e}")
                build_entry["status"] = "failed"
                build_entry["error"] = str(e)

        @self.app.post("/dashboard/api/agents/build-binary", tags=["Dashboard - Agents"])
        def start_build_binary(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Start a standalone binary build in the background. Returns a build_id for polling."""
            import tempfile
            import threading
            import uuid

            body = json.loads(request_raw)
            root_agent = body.get("root_agent")
            project_id = body.get("project_id")
            app_name = body.get("app_name", "MATEAgent")

            if not project_id:
                raise HTTPException(status_code=400, detail="project_id is required")
            try:
                project_id = int(project_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="project_id must be an integer")
            self._require_in_workspace(ctx, project_id=project_id)

            export_data = self._export_agent_configs(root_agent=root_agent, project_id=project_id, for_build=True)
            if "error" in export_data:
                raise HTTPException(status_code=500, detail=export_data["error"])
            if not export_data.get("agents"):
                raise HTTPException(status_code=400, detail="No agents found to build")

            if not root_agent:
                roots = [a for a in export_data["agents"]
                         if not a.get("parent_agents") or a["parent_agents"] == []]
                root_agent = roots[0]["name"] if roots else export_data["agents"][0]["name"]

            build_id = str(uuid.uuid4())[:8]
            build_dir = tempfile.mkdtemp(prefix=f"mate_build_{build_id}_")

            _active_builds[build_id] = {
                "status": "building",
                "progress": "Starting build...",
                "error": None,
                "build_dir": build_dir,
                "binary_path": None,
                "filename": None,
                "file_size": None,
                "root_agent": root_agent,
                "app_name": app_name,
                "workspace_id": ctx.workspace_id,
            }

            thread = threading.Thread(
                target=_run_build_worker,
                args=(build_id, export_data, root_agent, app_name),
                daemon=True,
            )
            thread.start()

            logger.info(f"[Build {build_id}] Started background build for '{root_agent}'")
            return {"build_id": build_id, "status": "building", "message": f"Build started for agent '{root_agent}'"}

        @self.app.get("/dashboard/api/agents/build-binary/{build_id}/status", tags=["Dashboard - Agents"])
        def get_build_status(
            build_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Poll the status of a background binary build."""
            entry = _active_builds.get(build_id)
            if not entry or entry["workspace_id"] != ctx.workspace_id:
                raise HTTPException(status_code=404, detail="Build not found")

            return {
                "build_id": build_id,
                "status": entry["status"],
                "progress": entry["progress"],
                "error": entry["error"],
                "filename": entry["filename"],
                "file_size": entry["file_size"],
            }

        @self.app.get("/dashboard/api/agents/build-binary/{build_id}/download", tags=["Dashboard - Agents"])
        def download_build(
            build_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Download the completed binary."""
            from fastapi.responses import FileResponse

            entry = _active_builds.get(build_id)
            if not entry or entry["workspace_id"] != ctx.workspace_id:
                raise HTTPException(status_code=404, detail="Build not found")
            if entry["status"] != "completed":
                raise HTTPException(status_code=400, detail=f"Build is not complete (status: {entry['status']})")
            if not entry["binary_path"] or not os.path.exists(entry["binary_path"]):
                raise HTTPException(status_code=500, detail="Binary file not found")

            filename = entry["filename"]
            media_type = "application/zip" if filename.endswith(".zip") else "application/octet-stream"

            return FileResponse(
                path=entry["binary_path"],
                filename=filename,
                media_type=media_type,
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        @self.app.post("/dashboard/api/agents/{agent_name}/clone", tags=["Dashboard - Agents"])
        def clone_agent_tree(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Deep-copy a root agent and its sub-agent tree into another project."""
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            self._require_in_workspace(ctx, agent_name=agent_name)
            body = json.loads(request_raw)
            try:
                target_project_id = int(body.get("target_project_id"))
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="target_project_id is required")
            self._require_in_workspace(ctx, project_id=target_project_id)
            result = self._clone_agent_tree(
                root_name=agent_name,
                target_project_id=target_project_id,
                suffix=body.get("suffix") or "",
                include_memory_blocks=bool(body.get("include_memory_blocks")),
                include_file_search=bool(body.get("include_file_search")),
                changed_by=ctx.user_id,
                platform_admin=ctx.is_platform_admin,
            )
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500),
                                    detail=result["error"])
            return result

        def other_workspace_project(ctx: RequestContext, agent_name: str, target_project_id: Any) -> int:
            """The project a copy or a move to another workspace goes to: 404 unless it is
            one of another workspace the caller is an owner or admin of, and the agent one
            of theirs here. A project of the current workspace is not found either: Clone
            to project copies within the workspace."""
            from server.workspace_routes import copy_targets
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            self._require_in_workspace(ctx, agent_name=agent_name)
            try:
                target_project_id = int(target_project_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="target_project_id is required")
            targets = copy_targets(ctx.user_id, ctx.is_platform_admin, ctx.workspace_id)
            if target_project_id not in {p["id"] for t in targets for p in t["projects"]}:
                raise HTTPException(status_code=404, detail="Project not found")
            return target_project_id

        @self.app.post("/dashboard/api/agents/{agent_name}/copy-to-workspace", tags=["Dashboard - Agents"])
        def copy_agent_to_workspace(
            agent_name: str,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Copy a root agent and its sub-agent tree into a project of another workspace
            the caller is an owner or admin of, without its keys (#495)."""
            body = json.loads(request_raw)
            target_project_id = other_workspace_project(ctx, agent_name, body.get("target_project_id"))
            result = self._clone_agent_tree(
                root_name=agent_name,
                target_project_id=target_project_id,
                suffix=body.get("suffix") or "",
                include_memory_blocks=bool(body.get("include_memory_blocks")),
                changed_by=ctx.user_id,
                platform_admin=ctx.is_platform_admin,
            )
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500),
                                    detail=result["error"])
            return result

        @self.app.get("/dashboard/api/agents/{agent_name}/move-to-workspace", tags=["Dashboard - Agents"])
        def preview_agent_move(
            agent_name: str,
            target_project_id: Optional[str] = None,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """What moving a root agent and its sub-agent tree to a project of another
            workspace would do, and what is in the way ("blocked"). Changes nothing."""
            target_project_id = other_workspace_project(ctx, agent_name, target_project_id)
            result = self._move_agent_tree(agent_name, target_project_id, apply=False,
                                           platform_admin=ctx.is_platform_admin)
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500), detail=result["error"])
            return result

        @self.app.post("/dashboard/api/agents/{agent_name}/move-to-workspace", tags=["Dashboard - Agents"])
        def move_agent_to_workspace(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Move a root agent and its sub-agent tree to a project of another workspace the
            caller is an owner or admin of, under their own names and without their keys
            (#495). 409 with what is in the way ("blocked"), and nothing changed."""
            body = json.loads(request_raw)
            target_project_id = other_workspace_project(ctx, agent_name, body.get("target_project_id"))
            result = self._move_agent_tree(agent_name, target_project_id, apply=True,
                                           include_memory_blocks=bool(body.get("include_memory_blocks")),
                                           changed_by=ctx.user_id, platform_admin=ctx.is_platform_admin,
                                           request=request)
            if "error" in result:
                raise HTTPException(status_code=result.get("status_code", 500), detail=result["error"])
            if result["blocked"]:
                return JSONResponse(status_code=409, content=result)
            return result

        @self.app.post("/dashboard/api/agents/import", tags=["Dashboard - Agents"])
        def import_agents(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            overwrite: bool = False,
            request_raw: bytes = Depends(raw_body)
        ):
            """Import agent configurations from JSON."""
            try:
                import_data = json.loads(request_raw)
                result = self._import_agent_configs(import_data, overwrite, ctx.workspace_id,
                                                    ctx.is_platform_admin, changed_by=ctx.user_id)
                
                if "error" in result:
                    raise HTTPException(status_code=400, detail=result["error"])
                
                # overwrite=true rewrites existing agents wholesale, so it is the
                # one detail separating adding from destroying — record it.
                audit_service.log(
                    ctx.user_id,
                    audit_service.ACTION_AGENTS_IMPORT,
                    audit_service.RESOURCE_AGENT,
                    details={
                        "overwrite": bool(overwrite),
                        "imported_count": result.get("imported_count", 0),
                        "skipped_count": result.get("skipped_count", 0),
                        "error_count": len(result.get("errors") or []),
                        "memory_blocks_imported": result.get("memory_blocks_imported", 0),
                        "triggers_imported": result.get("triggers_imported", 0),
                        "skills_added": (result.get("skills") or {}).get("added", []),
                    },
                    request=request,
                )
                return result
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Invalid JSON data: {str(e)}")

        @self.app.get("/dashboard/api/templates", tags=["Dashboard - Templates"])
        def get_templates(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            category: Optional[str] = None,
            search: Optional[str] = None,
        ):
            """List available agent templates."""
            templates = self.template_service.list_templates(category=category, search=search)
            return {"templates": templates}

        @self.app.get("/dashboard/api/templates/{template_id}", tags=["Dashboard - Templates"])
        def get_template(
            template_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Get single template by id."""
            template = self.template_service.get_template(template_id)
            if not template:
                raise HTTPException(status_code=404, detail=f"Template not found: {template_id}")
            return template

        @self.app.delete("/dashboard/api/templates/{template_id}", tags=["Dashboard - Templates"])
        def delete_template(
            template_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Delete a template."""
            success = self.template_service.delete_template(template_id)
            if not success:
                raise HTTPException(status_code=404, detail=f"Template not found or could not be deleted: {template_id}")
            
            # Audit the deletion. audit_service.log never raises and resolves its
            # own database client, so it needs neither a try/except nor the
            # self.AuditLog guard that used to stand here.
            audit_service.log(
                ctx.user_id,
                audit_service.ACTION_TEMPLATE_DELETE,
                audit_service.RESOURCE_TEMPLATE,
                resource_id=template_id,
                request=request,
            )

            return {"success": True}

        @self.app.post("/dashboard/api/templates/import", tags=["Dashboard - Templates"])
        def import_template(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """One-click import: create project, agents, memory blocks from template."""
            try:
                body = json.loads(request_raw)
                template_id = body.get("template_id")
                project_name = body.get("project_name")
                if not template_id:
                    raise HTTPException(status_code=400, detail="template_id is required")
                template = self.template_service.get_template(template_id)
                for agent in (template or {}).get("agents") or []:
                    self._refuse_platform_only(ctx, agent)
                    self._refuse_bad_approval_config(agent)
                    self._refuse_bad_memory_settings(agent)
                    self._refuse_bad_group(agent)
                result = self._import_template(template_id, project_name=project_name, changed_by=ctx.user_id,
                                               workspace_id=ctx.workspace_id,
                                               platform_admin=ctx.is_platform_admin)
                if "error" in result:
                    raise HTTPException(status_code=result.get("status_code", 400), detail=result["error"])
                audit_service.log(
                    ctx.user_id,
                    audit_service.ACTION_TEMPLATE_IMPORT,
                    audit_service.RESOURCE_TEMPLATE,
                    resource_id=template_id,
                    details={
                        "project_id": result.get("project_id"),
                        "project_name": result.get("project_name"),
                        "root_agent_name": result.get("root_agent_name"),
                        "agents_created": result.get("agents_created", 0),
                        "memory_blocks_created": result.get("memory_blocks_created", 0),
                    },
                    request=request,
                    project_id=result.get("project_id"),
                )
                return result
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

        @self.app.post("/dashboard/api/templates/create-from-agents", tags=["Dashboard - Templates"])
        def create_template_from_agents(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Create a template from existing agents (project + root agent hierarchy)."""
            try:
                body = json.loads(request_raw)
                project_id = body.get("project_id")
                root_agent = body.get("root_agent")
                template_id = body.get("template_id")
                template_name = body.get("template_name") or template_id
                description = body.get("description", "")
                category = body.get("category", "custom")
                if not project_id or not root_agent or not template_id:
                    raise HTTPException(
                        status_code=400,
                        detail="project_id, root_agent, and template_id are required",
                    )
                self._require_in_workspace(ctx, project_id=int(project_id))
                result = self._create_template_from_agents(
                    project_id=int(project_id),
                    root_agent=str(root_agent).strip(),
                    template_id=str(template_id).strip(),
                    template_name=str(template_name).strip(),
                    description=str(description).strip(),
                    category=str(category).strip() or "custom",
                )
                if "error" in result:
                    raise HTTPException(status_code=400, detail=result["error"])
                # The saved id is the sanitized one, which is what a later delete
                # or import will name — audit that, not the raw request value.
                audit_service.log(
                    ctx.user_id,
                    audit_service.ACTION_TEMPLATE_CREATE,
                    audit_service.RESOURCE_TEMPLATE,
                    resource_id=result.get("template_id"),
                    details={
                        "project_id": int(project_id),
                        "root_agent": str(root_agent).strip(),
                        "category": str(category).strip() or "custom",
                    },
                    request=request,
                )
                return result
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

        @self.app.get("/dashboard/api/templates/sync-status/{project_id}", tags=["Dashboard - Templates"])
        def get_template_sync_status(
            project_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Get sync status: what changes would be applied if syncing with the source template."""
            self._require_in_workspace(ctx, project_id=project_id)
            result = self._get_template_sync_status(project_id)
            if "error" in result:
                raise HTTPException(status_code=400, detail=result["error"])
            return result

        @self.app.post("/dashboard/api/templates/sync", tags=["Dashboard - Templates"])
        def sync_template(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Sync a project with its source template: add new agents, update changed agents."""
            try:
                body = json.loads(request_raw)
                project_id = body.get("project_id")
                if not project_id:
                    raise HTTPException(status_code=400, detail="project_id is required")
                self._require_in_workspace(ctx, project_id=int(project_id))
                result = self._sync_template(int(project_id), changed_by=ctx.user_id,
                                             platform_admin=ctx.is_platform_admin)
                if "error" in result:
                    raise HTTPException(status_code=400, detail=result["error"])
                audit_service.log(
                    ctx.user_id,
                    audit_service.ACTION_TEMPLATE_SYNC,
                    audit_service.RESOURCE_TEMPLATE,
                    resource_id=result.get("template_id"),
                    details={
                        "project_id": int(project_id),
                        "synced_to_version": result.get("synced_to_version"),
                        "agents_added": result.get("agents_added", 0),
                        "agents_updated": result.get("agents_updated", 0),
                        "memory_blocks_added": result.get("memory_blocks_added", 0),
                        "memory_blocks_updated": result.get("memory_blocks_updated", 0),
                        "memory_blocks_skipped": [b["label"] for b in result.get("memory_blocks_skipped", [])],
                    },
                    project_id=int(project_id),
                    request=request,
                )
                return result
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(status_code=400, detail=str(e))

        @self.app.get("/dashboard/api/migrations", tags=["Dashboard - Migrations"])
        def get_migrations(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Get all schema migrations."""
            return {"migrations": self._get_schema_migrations()}

        @self.app.delete("/dashboard/api/migrations/{version}", tags=["Dashboard - Migrations"])
        def delete_migration(version: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Delete a migration from the schema_migrations table."""
            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database connection failed")
            
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database connection failed")
            
            try:
                from sqlalchemy import text
                result = session.execute(text("DELETE FROM schema_migrations WHERE version = :version"), {"version": version})
                session.commit()
                
                if result.rowcount == 0:
                    raise HTTPException(status_code=404, detail=f"Migration {version} not found")
                
                return {"message": f"Migration {version} deleted successfully"}
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=f"Error deleting migration: {str(e)}")
            finally:
                session.close()

        @self.app.post("/dashboard/api/migrations/{version}/rerun", tags=["Dashboard - Migrations"])
        def rerun_migration(version: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Re-run a specific migration by deleting it first, then running migrations."""
            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database connection failed")
            
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database connection failed")
            
            try:
                from sqlalchemy import text
                from shared.utils.migration_system import MigrationSystem
                
                # First, delete the migration record
                result = session.execute(text("DELETE FROM schema_migrations WHERE version = :version"), {"version": version})
                session.commit()
                
                if result.rowcount == 0:
                    raise HTTPException(status_code=404, detail=f"Migration {version} not found")
                
                # Then run migrations to re-apply it
                migration_system = MigrationSystem(self.db_client)
                success = migration_system.run_migrations()
                
                if success:
                    return {"message": f"Migration {version} re-run successfully"}
                else:
                    return {"message": f"Migration {version} deleted but re-run failed. Check logs for details."}
                    
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=f"Error re-running migration: {str(e)}")
            finally:
                session.close()

        @self.app.post("/dashboard/api/migrations/run", tags=["Dashboard - Migrations"])
        def run_all_migrations(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Run all pending migrations."""
            try:
                from shared.utils.migration_system import MigrationSystem
                
                migration_system = MigrationSystem(self.db_client)
                success = migration_system.run_migrations()
                
                if success:
                    return {"message": "All migrations completed successfully"}
                else:
                    return {"message": "Some migrations failed. Check logs for details."}
                    
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Error running migrations: {str(e)}")

        @self.app.post("/dashboard/api/agents", tags=["Dashboard - Agents"])
        def create_agent(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            name: str = Form(...),
            type: str = Form(...),
            project_id: str = Form(...),
            model_name: str = Form(None),
            model_base_url: str = Form(None),
            model_api_key: str = Form(None),
            fallback_model: str = Form(None),
            ai_disclosure: str = Form(None),
            ai_disclosure_waiver: str = Form(None),
            description: str = Form(None),
            instruction: str = Form(None),
            parent_agents: str = Form(None),
            allowed_for_roles: str = Form(None),
            tool_config: str = Form(""),
            mcp_servers_config: str = Form(""),
            planner_config: str = Form(""),
            generate_content_config: str = Form(""),
            input_schema: str = Form(""),
            output_schema: str = Form(""),
            include_contents: str = Form(""),
            guardrail_config: str = Form(""),
            max_iterations: str = Form(""),
            disabled: bool = Form(False),
            hardcoded: bool = Form(False),
            expose_as_model: bool = Form(False),
            debug_mode: bool = Form(False),
            confirm_retention: Optional[bool] = Form(None)
        ):
            """Create a new agent configuration. 409 with `conversations_to_delete` when the
            name already has conversations older than the agent's `retention_days`, until
            `confirm_retention` is true."""
            if not description or not description.strip():
                raise HTTPException(status_code=400, detail="Description is required")
            if not instruction or not instruction.strip():
                raise HTTPException(status_code=400, detail="Instruction is required")
            waiver_error = validate_waiver(ai_disclosure_waiver)
            if waiver_error:
                raise HTTPException(status_code=400, detail=waiver_error)
            # Parse parent_agents JSON string to list
            import json
            try:
                parent_agents_list = json.loads(parent_agents) if parent_agents else []
            except json.JSONDecodeError:
                parent_agents_list = []
            
            config_data = {
                "name": name,
                "type": type,
                "project_id": int(project_id) if project_id else None,
                "model_name": model_name,
                "ai_disclosure": ai_disclosure or None,
                "ai_disclosure_waiver": ai_disclosure_waiver or None,
                "model_base_url": model_base_url or None,
                "fallback_model": (fallback_model or '').strip() or None,
                "model_api_key": (None if model_api_key == STORED_SECRET_SENTINEL else (model_api_key or None)),
                "description": description,
                "instruction": instruction,
                "parent_agents": parent_agents_list,
                "allowed_for_roles": allowed_for_roles,
                "tool_config": tool_config,
                "mcp_servers_config": mcp_servers_config,
                "planner_config": planner_config,
                "generate_content_config": generate_content_config,
                "input_schema": input_schema,
                "output_schema": output_schema,
                "include_contents": include_contents,
                "guardrail_config": guardrail_config,
                "max_iterations": int(max_iterations) if max_iterations else None,
                "disabled": disabled,
                "hardcoded": hardcoded,
                "expose_as_model": expose_as_model,
                "debug_mode": debug_mode
            }
            self._require_in_workspace(ctx, project_id=config_data["project_id"] or 1)
            self._check_agent_names(ctx, name, parent_agents_list)
            self._refuse_graph_nodes_outside(ctx, config_data)
            self._keep_hidden_values(config_data, None)
            self._refuse_platform_only(ctx, config_data)
            self._refuse_bad_approval_config(config_data)
            self._refuse_bad_memory_settings(config_data)
            self._refuse_bad_mcp_auth(config_data)
            self._refuse_unknown_skills(ctx, config_data)
            self._refuse_bad_group(config_data)
            refusal = self._confirm_retention(ctx, None, config_data, confirm_retention)
            if refusal:
                return refusal
            success = self._create_agent_config(config_data, changed_by=ctx.user_id)
            if success:
                audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_CREATE, audit_service.RESOURCE_AGENT, resource_id=name, details={"project_id": config_data.get("project_id")}, request=request)
                self._audit_disclosure_change(ctx.user_id, name, None, ai_disclosure_waiver, request)
            return {"success": success, "message": "Agent created successfully" if success else "Failed to create agent"}

        @self.app.post("/dashboard/api/agents/generate", tags=["Dashboard - Agents"])
        def generate_agent(ctx: RequestContext = Depends(get_request_context),
                           request_raw: bytes = Depends(raw_body)):
            """A draft agent from what it should do (`prompt`), written by the generator
            model on the workspace's key, with the workspace's skills that fit it and a
            name that is free. Saves nothing: the app shows it, and a person saves it with
            `POST /dashboard/api/agents`. `project_id`, when given, must be the workspace's."""
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils import skills
            from shared.utils.agent_generator import GenerateError, generate
            try:
                body = json.loads(request_raw)
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail="The body must be JSON")
            if not isinstance(body, dict) or not isinstance(body.get("prompt"), str):
                raise HTTPException(status_code=400, detail="Say what the agent should do in prompt")
            if body.get("project_id") is not None:
                self._require_in_workspace(ctx, project_id=self._body_project_id(body["project_id"]))
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                available = skills.list_skills(session, ctx.workspace_id)
            finally:
                session.close()
            try:
                draft = generate(body["prompt"], ctx.workspace_id, available)
            except GenerateError as e:
                raise HTTPException(status_code=400, detail=str(e))
            draft["name"] = self._free_agent_name(draft["name"])
            notes = [f"Written by {draft['generator_model']} from your description: check that it does what "
                     "you asked, and nothing else."]
            notes += [f"The model gave the skill {name}, which was left out: the workspace has no such skill"
                      for name in draft.pop("left_out")]
            return {**draft, "notes": notes}

        @self.app.put("/dashboard/api/agents/{config_id}", tags=["Dashboard - Agents"])
        async def update_agent(
            config_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            name: str = Form(...),
            type: str = Form(...),
            project_id: str = Form(...),
            model_name: str = Form(None),
            model_base_url: str = Form(None),
            model_api_key: str = Form(None),
            fallback_model: str = Form(None),
            ai_disclosure: str = Form(None),
            ai_disclosure_waiver: str = Form(None),
            description: str = Form(None),
            instruction: str = Form(None),
            parent_agents: str = Form(None),
            allowed_for_roles: str = Form(None),
            tool_config: str = Form(""),
            mcp_servers_config: str = Form(""),
            planner_config: str = Form(""),
            generate_content_config: str = Form(""),
            input_schema: str = Form(""),
            output_schema: str = Form(""),
            include_contents: str = Form(""),
            guardrail_config: str = Form(""),
            max_iterations: str = Form(""),
            disabled: bool = Form(False),
            hardcoded: bool = Form(False),
            expose_as_model: bool = Form(False),
            debug_mode: bool = Form(False),
            confirm_retention: Optional[bool] = Form(None)
        ):
            """Update an agent configuration. 409 with `conversations_to_delete` when a new
            `retention_days` would delete conversations, until `confirm_retention` is true."""
            await run_in_threadpool(self._require_in_workspace, ctx, config_id=config_id)
            if not description or not description.strip():
                raise HTTPException(status_code=400, detail="Description is required")
            if not instruction or not instruction.strip():
                raise HTTPException(status_code=400, detail="Instruction is required")
            waiver_error = validate_waiver(ai_disclosure_waiver)
            if waiver_error:
                raise HTTPException(status_code=400, detail=waiver_error)
            # Parse parent_agents JSON string to list
            import json
            try:
                parent_agents_list = json.loads(parent_agents) if parent_agents else []
            except json.JSONDecodeError:
                parent_agents_list = []
            
            config_data = {
                "name": name,
                "type": type,
                "project_id": int(project_id) if project_id else None,
                "model_name": model_name,
                "ai_disclosure": ai_disclosure or None,
                "ai_disclosure_waiver": ai_disclosure_waiver or None,
                "model_base_url": model_base_url or None,
                "fallback_model": (fallback_model or '').strip() or None,
                "description": description,
                "instruction": instruction,
                "parent_agents": parent_agents_list,
                "allowed_for_roles": allowed_for_roles,
                "tool_config": tool_config,
                "mcp_servers_config": mcp_servers_config,
                "planner_config": planner_config,
                "generate_content_config": generate_content_config,
                "input_schema": input_schema,
                "output_schema": output_schema,
                "include_contents": include_contents,
                "guardrail_config": guardrail_config,
                "max_iterations": int(max_iterations) if max_iterations else None,
                "disabled": disabled,
                "hardcoded": hardcoded,
                "expose_as_model": expose_as_model,
                "debug_mode": debug_mode
            }
            # The sentinel means the form never saw the real key, so leave it be.
            # Anything else — including an empty field, which clears it — is a change.
            if model_api_key != STORED_SECRET_SENTINEL:
                config_data["model_api_key"] = model_api_key or None
            if config_data["project_id"] is not None:
                await run_in_threadpool(self._require_in_workspace, ctx, project_id=config_data["project_id"])
            await run_in_threadpool(self._check_agent_names, ctx, name, parent_agents_list, config_id)
            stored = await run_in_threadpool(self._agent_config_dict, config_id)
            await run_in_threadpool(self._keep_hidden_values, config_data, stored)
            await run_in_threadpool(self._refuse_platform_only, ctx, config_data, stored)
            await run_in_threadpool(self._refuse_bad_approval_config, config_data)
            await run_in_threadpool(self._refuse_bad_memory_settings, config_data)
            self._refuse_bad_mcp_auth(config_data)
            await run_in_threadpool(self._refuse_unknown_skills, ctx, config_data)
            await run_in_threadpool(self._refuse_graph_nodes_outside, ctx, config_data, stored)
            await run_in_threadpool(self._refuse_bad_group, config_data, stored)
            refusal = await run_in_threadpool(self._confirm_retention, ctx, config_id, config_data, confirm_retention)
            if refusal:
                return refusal
            # Read before writing: switching the Art. 50 notice off, or back on, is
            # a compliance decision and gets its own entry rather than hiding
            # inside a generic agent.update.
            previous_waiver = await run_in_threadpool(self._get_disclosure_waiver, config_id)
            success = await run_in_threadpool(self._update_agent_config, config_id, config_data, changed_by=ctx.user_id)
            if success:
                audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_UPDATE, audit_service.RESOURCE_AGENT, resource_id=name, details={"config_id": config_id}, request=request)
                await run_in_threadpool(self._audit_disclosure_change,
                    ctx.user_id, name, previous_waiver, ai_disclosure_waiver, request)
                # Auto-reinitialize agent on agent server so configuration changes take effect immediately
                try:
                    import httpx
                    from shared.utils.utils import get_adk_config
                    adk_config = get_adk_config()
                    adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-agent/{name}"
                    async with httpx.AsyncClient(timeout=5.0) as client:
                        await client.post(adk_url)
                except Exception as reload_e:
                    print(f"Notice: Agent '{name}' auto-reload on agent server skipped or deferred: {reload_e}")
            return {"success": success, "message": "Agent updated successfully" if success else "Failed to update agent"}

        @self.app.delete("/dashboard/api/agents/{config_id}", tags=["Dashboard - Agents"])
        def delete_agent(
            config_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            delete_folder: bool = False
        ):
            """Delete an agent configuration and optionally its folder if not hardcoded."""
            self._require_in_workspace(ctx, config_id=config_id)
            # Fetch config to know name and hardcoded flag
            agent_name = None
            agent_hardcoded = False
            agent_project_id = None
            try:
                if self.db_client:
                    session = self.db_client.get_session()
                    if session:
                        try:
                            config = session.query(self.AgentConfig).filter(self.AgentConfig.id == config_id).first()
                            if config:
                                agent_name = config.name
                                agent_hardcoded = bool(getattr(config, 'hardcoded', False))
                                agent_project_id = config.project_id
                        finally:
                            session.close()
            except Exception as e:
                print(f"Error pre-reading agent before delete: {e}")

            success = self._delete_agent_config(config_id)

            # Optionally delete folder if requested and agent is not hardcoded
            folder_deleted = False
            folder_path = None
            if success and delete_folder and agent_name and not agent_hardcoded:
                try:
                    result = self._delete_agent_folder(agent_name)
                    folder_deleted = result.get("folder_deleted", False)
                    folder_path = result.get("folder_path")
                except Exception as e:
                    print(f"Error deleting agent folder '{agent_name}': {e}")

            if success:
                audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_DELETE, audit_service.RESOURCE_AGENT, resource_id=agent_name or str(config_id), details={"config_id": config_id, "folder_deleted": folder_deleted}, request=request,
                                  project_id=agent_project_id)

            return {
                "success": success,
                "message": "Agent deleted successfully" if success else "Failed to delete agent",
                "folder_deleted": folder_deleted,
                "folder_path": folder_path,
                "hardcoded": agent_hardcoded
            }

        @self.app.post("/dashboard/api/agents/{agent_name}/create-folder", tags=["Dashboard - Agents"])
        def create_agent_folder(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Create agent folder from template for a specific agent."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            result = self._copy_template_agent(agent_name)
            
            if not result["success"] and not result["skipped"]:
                raise HTTPException(status_code=500, detail=result["message"])
            
            return result

        @self.app.delete("/dashboard/api/agents/{agent_name}/delete-folder", tags=["Dashboard - Agents"])
        def delete_agent_folder(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Delete agent folder for a specific agent."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            # A hardcoded agent's folder is its code, the installation's
            if not ctx.is_platform_admin and self._is_hardcoded(agent_name):
                raise HTTPException(status_code=403, detail=(
                    "Only a platform administrator can delete a hardcoded agent's folder"))
            result = self._delete_agent_folder(agent_name)
            
            if not result["success"] and result.get("error"):
                raise HTTPException(status_code=500, detail=result["message"])
            
            return result

        @self.app.post("/dashboard/api/agents/{agent_name}/reinitialize", tags=["Dashboard - Agents"])
        async def reinitialize_agent(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Reinitialize a specific agent with fresh configuration from database by proxying to ADK server."""
            await run_in_threadpool(self._require_in_workspace, ctx, agent_name=agent_name)
            import httpx
            from shared.utils.utils import get_adk_config
            
            print(f"🔄 [Dashboard] Reload request for agent '{agent_name}', proxying to ADK server")
            
            try:
                adk_config = get_adk_config()
                adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-agent/{agent_name}"
                
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.post(adk_url)
                    result = response.json()
                    
                    print(f"🔄 [Dashboard] ADK server response: {result}")
                    return result
                    
            except Exception as e:
                print(f"❌ [Dashboard] Error calling ADK reload endpoint: {e}")
                import traceback
                traceback.print_exc()
                return {
                    "success": False,
                    "message": f"Error communicating with ADK server: {str(e)}",
                    "agent_name": agent_name
                }
        
        # ── Agent Config Versioning Endpoints ────────────────────────────────

        @self.app.get("/dashboard/api/agents/{config_id}/versions", tags=["Dashboard - Agent Versions"])
        def get_agent_versions(config_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Return all version snapshots for an agent config."""
            self._require_in_workspace(ctx, config_id=config_id)
            versions = self._get_agent_versions(config_id)
            return {"success": True, "versions": versions}

        @self.app.post("/dashboard/api/agents/{config_id}/rollback/{version_id}", tags=["Dashboard - Agent Versions"])
        def rollback_agent(config_id: int, version_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Rollback an agent config to a previous version snapshot."""
            self._require_in_workspace(ctx, config_id=config_id)
            snapshot = self._version_snapshot(config_id, version_id)
            if snapshot:
                # The name, parents and project come back as the version holds them:
                # check them as a save would (an agent moved since, a name taken since)
                if snapshot.get("project_id") is not None:
                    self._require_in_workspace(ctx, project_id=snapshot["project_id"])
                try:
                    parents = json.loads(snapshot.get("parent_agents") or "[]")
                except (TypeError, json.JSONDecodeError):
                    parents = []
                current = self._agent_config_dict(config_id) or {}
                self._check_agent_names(ctx, snapshot.get("name") or current.get("name"),
                                        parents if isinstance(parents, list) else [], config_id)
                self._refuse_platform_only(ctx, snapshot, current)
                self._refuse_graph_nodes_outside(ctx, snapshot, current)
                self._refuse_bad_group(snapshot, current)
            result = self._rollback_agent_config(config_id, version_id, changed_by=ctx.user_id)
            if result:
                return {"success": True, "message": "Agent rolled back successfully", "config": result}
            return {"success": False, "message": "Failed to rollback agent"}

        @self.app.put("/dashboard/api/agents/versions/{version_id}/tag", tags=["Dashboard - Agent Versions"])
        def tag_agent_version(version_id: int, request: Request, ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Set or clear a tag on a specific version."""
            self._require_in_workspace(ctx, version_id=version_id)
            body = json.loads(request_raw)
            tag = body.get("tag", "")
            success = self._tag_agent_version(version_id, tag)
            return {
                "success": success,
                "message": "Version tagged successfully" if success else "Failed to tag version",
            }

        # File Search API Endpoints
        @self.app.get("/dashboard/api/agents/{agent_name}/file-search/config", tags=["Dashboard - File Search"])
        def get_agent_file_search_config(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get File Search configuration for an agent (diagnostic endpoint)."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                # Get stores from database
                from shared.utils.file_search_service import FileSearchService
                service = FileSearchService(self.db_client)
                stores = service.get_stores_for_agent(agent_name)
                store_names = [s['store_name'] for s in stores]
                
                # Parse tool_config
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                file_search_config = tool_config_dict.get('file_search', {})
                
                return {
                    "success": True,
                    "agent_name": agent_name,
                    "stores_in_db": stores,
                    "store_names": store_names,
                    "tool_config_raw": tool_config,
                    "tool_config_parsed": tool_config_dict,
                    "file_search_config": file_search_config,
                    "file_search_enabled": file_search_config.get('enabled', False),
                    "file_search_store_names": file_search_config.get('store_names', []),
                    "note": "tool_config is auto-populated from database during agent initialization"
                }
            finally:
                session.close()
        
        @self.app.get("/dashboard/api/agents/{agent_name}/file-search/stores", tags=["Dashboard - File Search"])
        def get_agent_file_search_stores(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get all file search stores assigned to an agent."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            stores = service.get_stores_for_agent(agent_name)
            return {"success": True, "stores": stores}
        
        @self.app.get("/dashboard/api/agents/{agent_name}/file-search/files", tags=["Dashboard - File Search"])
        def get_agent_file_search_files(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get all files accessible to an agent from all its stores."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            files = service.list_files_for_agent(agent_name)
            return {"success": True, "files": files}
        
        @self.app.post("/dashboard/api/agents/{agent_name}/file-search/stores/assign", tags=["Dashboard - File Search"])
        def assign_file_search_store(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            store_name: str = Form(...),
            is_primary: bool = Form(False)
        ):
            """Assign a file search store to an agent."""
            self._require_in_workspace(ctx, agent_name=agent_name, store_name=store_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            success = service.assign_store_to_agent(
                agent_name=agent_name,
                store_name=store_name,
                is_primary=is_primary
            )
            message = "Store assigned successfully" if success else "Failed to assign store"
            if success:
                message += ". Note: Agent will need to be reinitialized to use File Search."
            return {"success": success, "message": message, "needs_reload": success}
        
        @self.app.post("/dashboard/api/agents/{agent_name}/file-search/stores/unassign", tags=["Dashboard - File Search"])
        def unassign_file_search_store(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            store_name: str = Form(...)
        ):
            """Unassign a file search store from an agent."""
            self._require_in_workspace(ctx, agent_name=agent_name, store_name=store_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            success = service.unassign_store_from_agent(
                agent_name=agent_name,
                store_name=store_name
            )
            message = "Store unassigned successfully" if success else "Failed to unassign store"
            if success:
                message += ". Note: Agent will need to be reinitialized to apply changes."
            return {"success": success, "message": message, "needs_reload": success}
        
        @self.app.post("/dashboard/api/file-search/stores/upload", tags=["Dashboard - File Search"])
        async def upload_file_to_store(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            file: UploadFile = File(...),
            store_name: str = Form(...),
            display_name: str = Form(None),
            agent_name: str = Form(None)
        ):
            """Upload a file to a file search store."""
            await run_in_threadpool(self._require_in_workspace, ctx, store_name=store_name, agent_name=agent_name or None)
            import tempfile
            from shared.utils.tools.file_search_tools import upload_file_to_store
            from shared.utils.file_search_service import FileSearchService
            
            # Save uploaded file to temp location
            with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(file.filename)[1]) as tmp_file:
                content = await file.read()
                tmp_file.write(content)
                tmp_path = tmp_file.name
            
            try:
                # Upload to Gemini File Search
                result = upload_file_to_store(
                    file_path=tmp_path,
                    store_name=store_name,
                    display_name=display_name or file.filename
                )
                
                if result.get("success"):
                    # Record document in database (always save, even if agent_name is not provided)
                    service = FileSearchService(self.db_client)
                    doc_name = result.get("document_name")
                    # Ensure we have a document_name - use fallback if needed
                    if not doc_name:
                        import hashlib
                        file_hash = hashlib.md5(tmp_path.encode()).hexdigest()[:16]
                        doc_name = f"fileSearchDocuments/{file_hash}"
                    
                    try:
                        doc_result = service.add_document(
                            store_name=store_name,
                            document_name=doc_name,
                            display_name=display_name or file.filename,
                            file_path=tmp_path,
                            file_size=len(content),
                            mime_type=file.content_type,
                            status="completed",
                            uploaded_by_agent=agent_name
                        )
                        
                        # If database save failed, log it but don't fail the upload
                        if not doc_result.get("success"):
                            logger.warning(f"Failed to save document to database: {doc_result.get('error')}")
                            # Still return success since Gemini upload worked, but include warning
                            result["warning"] = "File uploaded but database save failed"
                            result["db_error"] = doc_result.get("error")
                        else:
                            logger.info(f"Document saved to database: {doc_name}")
                    except Exception as e:
                        logger.error(f"Exception saving document to database: {e}")
                        result["warning"] = f"File uploaded but database save failed: {str(e)}"
                
                return result
            finally:
                # Clean up temp file
                try:
                    os.unlink(tmp_path)
                except:
                    pass
        
        @self.app.get("/dashboard/api/file-search/stores/{store_name}/files", tags=["Dashboard - File Search"])
        def list_store_files(
            store_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """List all files in a file search store."""
            self._require_in_workspace(ctx, store_name=store_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            files = service.list_files_in_store(store_name)
            return {"success": True, "files": files}
        
        # Memory Blocks API Endpoints
        @self.app.get("/dashboard/api/agents/{agent_name}/memory-blocks", tags=["Dashboard - Memory Blocks"])
        def list_agent_memory_blocks(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            label_search: Optional[str] = None,
            value_search: Optional[str] = None
        ):
            """List memory blocks for an agent."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                # Parse tool_config to check for memory tools
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                if not self._has_memory_blocks(tool_config_dict):
                    return {"success": False, "error": "Agent does not have memory blocks tool configured"}
                
                from shared.utils.memory_blocks_service import MemoryBlocksService
                svc = MemoryBlocksService(self.db_client)
                result = svc.list_blocks(
                    project_id=agent.project_id,
                    limit=1000,
                    label_search=label_search,
                    value_search=value_search,
                )
                
                if result.get("status") == "success":
                    return {"success": True, "blocks": result.get("blocks", []), "block_count": result.get("block_count", 0)}
                else:
                    return {"success": False, "error": result.get("error_message", "Failed to list blocks")}
                    
            finally:
                session.close()
        
        @self.app.get("/dashboard/api/agents/{agent_name}/memory-blocks/{block_id}", tags=["Dashboard - Memory Blocks"])
        def get_agent_memory_block(
            agent_name: str,
            block_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get a specific memory block."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                if not self._has_memory_blocks(tool_config_dict):
                    return {"success": False, "error": "Agent does not have memory blocks tool configured"}
                
                from shared.utils.memory_blocks_service import MemoryBlocksService
                svc = MemoryBlocksService(self.db_client)
                result = svc.get_block(project_id=agent.project_id, block_id=block_id)
                
                if result.get("status") == "success":
                    return {"success": True, "block": result}
                else:
                    return {"success": False, "error": result.get("error_message", "Failed to get block")}
                    
            finally:
                session.close()
        
        @self.app.post("/dashboard/api/agents/{agent_name}/memory-blocks", tags=["Dashboard - Memory Blocks"])
        def create_agent_memory_block(
            agent_name: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            label: str = Form(...),
            value: str = Form(...),
            description: Optional[str] = Form(None),
            character_limit: Optional[int] = Form(None),
            read_only: bool = Form(False),
            preserve_on_migration: bool = Form(False)
        ):
            """Create a new memory block."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                if not self._has_memory_blocks(tool_config_dict):
                    return {"success": False, "error": "Agent does not have memory blocks tool configured"}
                
                metadata = {}
                if character_limit:
                    metadata['limit'] = character_limit
                if read_only:
                    metadata['read_only'] = True
                if preserve_on_migration:
                    metadata['preserve_on_migration'] = True
                
                from shared.utils.memory_blocks_service import MemoryBlocksService
                svc = MemoryBlocksService(self.db_client)
                result = svc.create_block(
                    project_id=agent.project_id,
                    label=label,
                    value=value,
                    description=description,
                    metadata=metadata if metadata else None,
                    changed_by=ctx.user_id,
                )
                
                if result.get("status") == "success":
                    return {"success": True, "block": result}
                else:
                    return {"success": False, "error": result.get("error_message", "Failed to create block")}
                    
            finally:
                session.close()
        
        @self.app.put("/dashboard/api/agents/{agent_name}/memory-blocks/{block_id}", tags=["Dashboard - Memory Blocks"])
        def update_agent_memory_block(
            agent_name: str,
            block_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            label: Optional[str] = Form(None),
            value: Optional[str] = Form(None),
            description: Optional[str] = Form(None),
            character_limit: Optional[int] = Form(None),
            read_only: Optional[bool] = Form(None),
            preserve_on_migration: Optional[bool] = Form(None)
        ):
            """Update a memory block."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                if not self._has_memory_blocks(tool_config_dict):
                    return {"success": False, "error": "Agent does not have memory blocks tool configured"}
                
                if value is None:
                    return {"success": False, "error": "value is required"}
                
                # The edit form always sends the checkboxes and leaves the limit out
                # when it is empty, so a request carrying them sets all three.
                # Unchecking Read-only here is how a read-only block is unlocked.
                metadata_updates = None
                if read_only is not None or preserve_on_migration is not None:
                    metadata_updates = {
                        "limit": character_limit or None,
                        "read_only": True if read_only else None,
                        "preserve_on_migration": True if preserve_on_migration else None,
                    }

                from shared.utils.memory_blocks_service import MemoryBlocksService
                svc = MemoryBlocksService(self.db_client)
                result = svc.modify_block(
                    project_id=agent.project_id,
                    block_id=block_id,
                    value=value,
                    description=description,
                    changed_by=ctx.user_id,
                    metadata_updates=metadata_updates,
                )
                
                if result.get("status") == "success":
                    return {"success": True, "block": result}
                else:
                    return {"success": False, "error": result.get("error_message", "Failed to update block")}
                    
            finally:
                session.close()
        
        @self.app.delete("/dashboard/api/agents/{agent_name}/memory-blocks/{block_id}", tags=["Dashboard - Memory Blocks"])
        def delete_agent_memory_block(
            agent_name: str,
            block_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Delete a memory block."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"success": False, "error": "Database not available"}
            
            session = self.db_client.get_session()
            if not session:
                return {"success": False, "error": "Database session not available"}
            
            try:
                agent = session.query(self.AgentConfig).filter_by(name=agent_name).first()
                if not agent:
                    return {"success": False, "error": f"Agent {agent_name} not found"}
                
                tool_config = agent.tool_config
                tool_config_dict = {}
                if tool_config:
                    try:
                        tool_config_dict = json.loads(tool_config) if isinstance(tool_config, str) else tool_config
                    except json.JSONDecodeError:
                        pass
                
                if not self._has_memory_blocks(tool_config_dict):
                    return {"success": False, "error": "Agent does not have memory blocks tool configured"}
                
                from shared.utils.memory_blocks_service import MemoryBlocksService
                svc = MemoryBlocksService(self.db_client)
                result = svc.delete_block(project_id=agent.project_id, block_id=block_id,
                                          changed_by=ctx.user_id)
                
                if result.get("status") == "success":
                    return {"success": True, "message": result.get("message", "Block deleted successfully")}
                else:
                    return {"success": False, "error": result.get("error_message", "Failed to delete block")}
                    
            finally:
                session.close()
        
        @self.app.get("/dashboard/api/agents/{agent_name}/memory-blocks/{block_id}/versions",
                      tags=["Dashboard - Memory Blocks"])
        def list_memory_block_versions(
            agent_name: str,
            block_id: str,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """A memory block's history, newest first. Works for a deleted block by its id."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            project_id, error = self._memory_blocks_project(agent_name)
            if error:
                return error
            from shared.utils.memory_blocks_service import MemoryBlocksService
            result = MemoryBlocksService(self.db_client).list_versions(project_id, block_id)
            if result.get("status") != "success":
                return {"success": False, "error": result.get("error_message", "Failed to load history")}
            return {"success": True, "versions": result["versions"]}

        @self.app.get("/dashboard/api/agents/{agent_name}/memory-blocks-deleted", tags=["Dashboard - Memory Blocks"])
        def list_deleted_memory_blocks(
            agent_name: str,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Deleted blocks of the agent's project that can still be restored."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            project_id, error = self._memory_blocks_project(agent_name)
            if error:
                return error
            from shared.utils.memory_blocks_service import MemoryBlocksService
            result = MemoryBlocksService(self.db_client).list_deleted_blocks(project_id)
            if result.get("status") != "success":
                return {"success": False, "error": result.get("error_message", "Failed to load deleted blocks")}
            return {"success": True, "blocks": result["blocks"]}

        @self.app.post("/dashboard/api/agents/{agent_name}/memory-block-versions/{version_id}/restore",
                       tags=["Dashboard - Memory Blocks"])
        def restore_memory_block_version(
            agent_name: str,
            version_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Put a block back as it was in a version, recreating it if it was deleted."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            project_id, error = self._memory_blocks_project(agent_name)
            if error:
                return error
            from shared.utils.memory_blocks_service import MemoryBlocksService
            result = MemoryBlocksService(self.db_client).restore_version(project_id, version_id, changed_by=ctx.user_id)
            if result.get("status") != "success":
                code = {"not_found": 404, "conflict": 409}.get(result.get("error_code"), 500)
                return JSONResponse(status_code=code, content={
                    "success": False, "error": result.get("error_message", "Failed to restore block")})
            if not result.get("unchanged"):
                audit_service.log(
                    ctx.user_id, audit_service.ACTION_MEMORY_BLOCK_RESTORE, audit_service.RESOURCE_MEMORY_BLOCK,
                    resource_id=result["block_id"],
                    details={"project_id": project_id, "label": result["label"],
                             "restored_from": result["restored_from"], "recreated": result["recreated"]},
                    request=request,
                    project_id=project_id,
                )
            return {"success": True, "block": result}

        @self.app.get("/dashboard/api/file-search/stores/agents", tags=["Dashboard - File Search"])
        def get_store_agents(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            store_name: str = None
        ):
            """Get all agents using a specific store."""
            # Get store_name from query parameter to handle slashes
            if not store_name:
                from fastapi import Query
                store_name = request.query_params.get('store_name')
            
            if not store_name:
                return {"success": False, "error": "store_name parameter is required"}
            self._require_in_workspace(ctx, store_name=store_name)
            
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            agents = service.get_agents_using_store(store_name)
            return {"success": True, "agents": agents}
        
        @self.app.get("/dashboard/api/projects/{project_id}/file-search/stores", tags=["Dashboard - File Search"])
        def get_project_file_search_stores(
            project_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Get all file search stores in a project."""
            self._require_in_workspace(ctx, project_id=project_id)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            stores = service.get_all_stores_for_project(project_id)
            return {"success": True, "stores": stores}
        
        @self.app.post("/dashboard/api/file-search/stores/files/delete", tags=["Dashboard - File Search"])
        def delete_file_from_store(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            store_name: str = Form(...),
            document_name: str = Form(...)
        ):
            """Delete a file from a file search store."""
            self._require_in_workspace(ctx, store_name=store_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            success = service.delete_document(store_name, document_name)
            if success:
                return {"success": True, "message": "File deleted successfully"}
            else:
                return {"success": False, "error": "Failed to delete file"}
        
        @self.app.post("/dashboard/api/file-search/stores/delete", tags=["Dashboard - File Search"])
        def delete_file_search_store(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            store_name: str = Form(...)
        ):
            """Delete a file search store and remove it from all agents."""
            self._require_in_workspace(ctx, store_name=store_name)
            from shared.utils.file_search_service import FileSearchService
            service = FileSearchService(self.db_client)
            result = service.delete_store(store_name)
            return result

        @self.app.post("/dashboard/api/agents/reinitialize-all", tags=["Dashboard - Agents"])
        async def reinitialize_all_agents(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Clear all cached agents to force reinitialization by proxying to ADK server."""
            import httpx
            from shared.utils.utils import get_adk_config
            
            print(f"🔄 [Dashboard] Reload all agents request, proxying to ADK server")
            
            try:
                adk_config = get_adk_config()
                adk_url = f"http://{adk_config['adk_host']}:{adk_config['adk_port']}/api/reload-all-agents"
                
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.post(adk_url)
                    result = response.json()
                    
                    print(f"🔄 [Dashboard] ADK server response: {result}")
                    return result
                    
            except Exception as e:
                print(f"❌ [Dashboard] Error calling ADK reload endpoint: {e}")
                import traceback
                traceback.print_exc()
                return {
                    "success": False,
                    "message": f"Error communicating with ADK server: {str(e)}"
                }
        
        # Server Control API Endpoints
        @self.app.get("/dashboard/api/server/status", tags=["Dashboard - Server Control"])
        def get_server_status(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Get ADK server status."""
            return self._get_adk_status()

        @self.app.post("/dashboard/api/server/start", tags=["Dashboard - Server Control"])
        def start_server(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Start ADK server."""
            return self._start_adk_server()

        @self.app.post("/dashboard/api/server/stop", tags=["Dashboard - Server Control"])
        def stop_server(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Stop ADK server."""
            return self._stop_adk_server()

        @self.app.post("/dashboard/api/server/restart", tags=["Dashboard - Server Control"])
        def restart_server(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Restart ADK server."""
            return self._restart_adk_server()

        # ─── Guardrail Logs API ─────────────────────────────────────────

        @self.app.get("/dashboard/api/guardrail-logs", tags=["Dashboard - Guardrails"])
        def get_guardrail_logs(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            agent_name: str = None,
            guardrail_type: str = None,
            action_taken: str = None,
            phase: str = None,
            q: Optional[str] = None,
            sort: Optional[str] = None,
            dir: Optional[str] = None,
            limit: int = 100,
            offset: int = 0,
            all_workspaces: bool = False,
        ):
            """Get guardrail trigger logs with optional filters.

            q matches the agent, the user, the guardrail, what it matched and the details,
            every word; sort is one of timestamp, agent_name, user_id, guardrail_type, phase
            or action_taken, dir asc or desc (newest first otherwise)."""
            view = self._view_workspace(ctx, all_workspaces)
            if not self.db_client:
                return {"logs": [], "total": 0}
            session = self.db_client.get_session()
            if not session:
                return {"logs": [], "total": 0}
            try:
                from sqlalchemy import func
                query = session.query(self.GuardrailLog).filter(
                    *rows_of(self.GuardrailLog, view))
                if agent_name:
                    query = query.filter(self.GuardrailLog.agent_name == agent_name)
                if guardrail_type:
                    query = query.filter(self.GuardrailLog.guardrail_type == guardrail_type)
                if action_taken:
                    query = query.filter(self.GuardrailLog.action_taken == action_taken)
                if phase:
                    query = query.filter(self.GuardrailLog.phase == phase)
                from shared.utils.list_query import ordered, search
                log = self.GuardrailLog
                query = search(query, q, [log.agent_name, log.user_id, log.guardrail_type,
                                          log.matched_content, log.details])
                total = query.count()
                logs = (
                    ordered(query, sort, dir, {"timestamp": log.timestamp, "agent_name": log.agent_name,
                                               "user_id": log.user_id, "guardrail_type": log.guardrail_type,
                                               "phase": log.phase, "action_taken": log.action_taken},
                            log.timestamp.desc())
                    .offset(max(offset, 0))
                    .limit(min(max(limit, 1), 500))
                    .all()
                )
                return {"logs": self._with_workspaces([l.to_dict() for l in logs],
                                                      [l.workspace_id for l in logs], view),
                        "total": total}
            except Exception as e:
                logger.error(f"Error fetching guardrail logs: {e}")
                return {"logs": [], "total": 0, "error": str(e)}
            finally:
                session.close()

        # ─── Approval requests (documents/design/approvals-inbox.md) ────

        @self.app.post("/dashboard/api/approval-rules/try", tags=["Dashboard - Approvals"])
        def try_approval_rules(request: Request, ctx: RequestContext = Depends(get_request_context),
                               request_raw: bytes = Depends(raw_body)):
            """What require_confirmation would do with a call: run, ask or refuse.

            The settings come in the body, as the approval dialog holds them before they
            are saved; no agent is read. Body: {"require_confirmation", "tool", "arguments"}.
            """
            from shared.utils.approval_config import KEY, parse, validate
            from shared.utils.approval_rules import ASK, RUN, Decision, ask_hint, decide, refusal
            try:
                body = json.loads(request_raw or b"{}")
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="The body must be JSON")
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="The body must be a JSON object")
            tool, args = body.get("tool"), body.get("arguments")
            if not isinstance(tool, str) or not tool.strip():
                raise HTTPException(status_code=400, detail="Name the tool")
            if not isinstance(args, dict):
                raise HTTPException(status_code=400, detail="The arguments must be a JSON object")
            settings = {KEY: body.get(KEY)}
            errors = validate(settings) if body.get(KEY) else []
            if errors:
                raise HTTPException(status_code=400, detail="; ".join(errors))
            config = parse(settings)
            tool = tool.strip()
            if tool in config.rules:
                decision = decide(config.rules[tool], args, listed=tool in config.tools)
            else:
                decision = Decision(ASK if tool in config.tools else RUN)
            rule = decision.rule
            return {
                "outcome": decision.outcome,
                "rule": {"when": rule.when, "then": rule.then, "reason": rule.reason} if rule else None,
                "why": decision.why,
                # What the agent is told, or what the card shows
                "message": (refusal(tool, decision) if decision.outcome == "refuse"
                            else ask_hint(tool, decision) if decision.outcome == ASK else None),
            }

        @self.app.get("/dashboard/api/approvals", tags=["Dashboard - Approvals"])
        def get_approvals(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            status: Optional[str] = None,
            agent_name: Optional[str] = None,
            source: Optional[str] = None,
            inbox: bool = False,
            q: Optional[str] = None,
            id: Optional[int] = None,
            limit: int = 100,
            offset: int = 0,
            all_workspaces: bool = False,
        ):
            """The tool calls agents paused on for approval, newest first, with their decision.

            inbox=true keeps the requests the inbox answers (approval_service.inbox_decides).
            q matches the agent, the tool and the user who started the run; id picks one.
            A member who is no admin sees those their agent roles decide, not of their own
            run (approval_service.decider_filters), without the run's session id and output;
            can_decide says whether there are any.
            """
            from sqlalchemy import or_
            from shared.utils.approval_service import decider_filters, decides_by_role, inbox_clause
            from shared.utils.models import ApprovalRequest
            view = self._view_workspace(ctx, all_workspaces)
            if not self.db_client:
                return {"requests": [], "total": 0}
            session = self.db_client.get_session()
            if not session:
                return {"requests": [], "total": 0}
            try:
                can_decide = ctx.is_admin or decides_by_role(session, ctx.workspace_id, ctx.user_id)
                filters = rows_of(ApprovalRequest, view) if ctx.is_admin else decider_filters(
                    session, ctx.workspace_id, ctx.user_id, False)
                if filters is None or not can_decide:
                    return {"requests": [], "total": 0, "can_decide": False}
                query = session.query(ApprovalRequest).filter(*filters)
                if status:
                    query = query.filter(ApprovalRequest.status == status)
                if agent_name:
                    query = query.filter(ApprovalRequest.agent_name == agent_name)
                if source:
                    query = query.filter(ApprovalRequest.source == source)
                if inbox:
                    query = query.filter(inbox_clause())
                if id is not None:
                    query = query.filter(ApprovalRequest.id == id)
                for word in (q or "").split():
                    like = f"%{word}%"
                    query = query.filter(or_(ApprovalRequest.agent_name.ilike(like),
                                             ApprovalRequest.tool_name.ilike(like),
                                             ApprovalRequest.user_id.ilike(like)))
                total = query.count()
                rows = (query.order_by(ApprovalRequest.requested_at.desc(), ApprovalRequest.id.desc())
                        .offset(max(offset, 0)).limit(min(max(limit, 1), 500)).all())
                listed = [r.to_dict() for r in rows]
                if not ctx.is_admin:
                    # A member decides the call; the run's session and its output are not theirs
                    for entry in listed:
                        entry.pop("session_id", None)
                        entry.pop("resume_result", None)
                return {"requests": self._with_workspaces(listed, [r.workspace_id for r in rows], view),
                        "total": total, "can_decide": True}
            except Exception as e:
                logger.error(f"Error fetching approval requests: {e}")
                return {"requests": [], "total": 0, "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/approvals/chat", tags=["Dashboard - Approvals"])
        async def approvals_in_chat(
            ctx: RequestContext = Depends(get_request_context),
            app_name: str = Query(...),
            session_id: str = Query(...),
            calls: str = Query("", description="Comma-separated confirmation call ids"),
        ):
            """What the inbox decided on the cards of one of the caller's own Work Room
            sessions, and once their runs resumed, the events since (approval_chat.py)."""
            from shared.utils.approval_chat import chat_view, parse_calls
            await run_in_threadpool(self._require_in_workspace, ctx, agent_name=app_name)
            return await chat_view(app_name, ctx.user_id, session_id, parse_calls(calls))

        @self.app.post("/dashboard/api/approvals/{approval_id}/decide", tags=["Dashboard - Approvals"])
        def decide_approval(
            approval_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Approve or reject a waiting request, then resume its run in the background.

            Body: {"decision": "approve" | "reject", "note": optional text}. 404 for
            another workspace's request; 409 for one already decided, or one the
            chat it came from answers.
            """
            from shared.utils import approval_resume, approval_service
            try:
                body = json.loads(request_raw)
            except Exception:
                body = None
            body = body if isinstance(body, dict) else {}
            # A member who is no admin: the requests their agent roles decide, not their own run's
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                filters = approval_service.decider_filters(session, ctx.workspace_id, ctx.user_id, ctx.is_admin)
            finally:
                session.close()
            if filters is None:
                raise HTTPException(status_code=404, detail="Approval request not found")
            status, outcome = approval_service.claim_decision(
                approval_id, decision=body.get("decision"), decided_by=ctx.user_id,
                note=body.get("note"), row_filters=filters)
            if status != 200:
                raise HTTPException(status_code=status, detail=outcome)
            approval_resume.resume_in_background(outcome, confirmed=outcome["confirmed"])
            return {"id": approval_id, "status": outcome["status"],
                    "resume_status": approval_service.RESUMING}

        # ─── Audit Logs API (evidence toward EU AI Act Art. 12) ────────

        @self.app.get("/dashboard/api/audit-logs", tags=["Dashboard - Audit"])
        def get_audit_logs(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            actor: Optional[str] = None,
            action: Optional[str] = None,
            resource_type: Optional[str] = None,
            resource_id: Optional[str] = None,
            date_from: Optional[str] = None,
            date_to: Optional[str] = None,
            q: Optional[str] = None,
            sort: Optional[str] = None,
            dir: Optional[str] = None,
            limit: int = 100,
            offset: int = 0,
            all_workspaces: bool = False,
        ):
            """List audit logs with filters. Append-only, immutable.

            q matches the actor, the action, the resource, its id, the IP and the details,
            every word; sort is one of timestamp, actor, action, resource_type, resource_id
            or ip_address, dir asc or desc (newest first otherwise)."""
            view = self._view_workspace(ctx, all_workspaces)
            if not self.db_client:
                return {"logs": [], "total": 0}
            session = self.db_client.get_session()
            if not session:
                return {"logs": [], "total": 0}
            try:
                from shared.utils.list_query import ordered
                query = self._audit_query(session, view, actor=actor, action=action, resource_type=resource_type,
                                          resource_id=resource_id, date_from=date_from, date_to=date_to, q=q)
                total = query.count()
                log = self.AuditLog
                logs = (
                    ordered(query, sort, dir, {"timestamp": log.timestamp, "actor": log.actor, "action": log.action,
                                               "resource_type": log.resource_type, "resource_id": log.resource_id,
                                               "ip_address": log.ip_address}, log.timestamp.desc())
                    .offset(max(offset, 0))
                    .limit(min(max(limit, 1), 500))
                    .all()
                )
                return {"logs": self._with_workspaces([l.to_dict() for l in logs],
                                                      [l.workspace_id for l in logs], view),
                        "total": total}
            except Exception as e:
                logger.error("Error fetching audit logs: %s", e)
                return {"logs": [], "total": 0, "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/audit-logs/export", tags=["Dashboard - Audit"])
        def export_audit_logs(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            format: str = "json",
            actor: Optional[str] = None,
            action: Optional[str] = None,
            resource_type: Optional[str] = None,
            resource_id: Optional[str] = None,
            date_from: Optional[str] = None,
            date_to: Optional[str] = None,
            q: Optional[str] = None,
            limit: int = 10000,
            all_workspaces: bool = False,
        ):
            """Export audit logs as JSON or CSV for compliance reporting; every
            workspace's, each row with its workspace, with all_workspaces."""
            view = self._view_workspace(ctx, all_workspaces)
            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database unavailable")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                query = self._audit_query(session, view, actor=actor, action=action, resource_type=resource_type,
                                          resource_id=resource_id, date_from=date_from, date_to=date_to, q=q)
                rows = query.order_by(self.AuditLog.timestamp.asc()).limit(limit).all()
                data = self._with_workspaces([r.to_dict() for r in rows], [r.workspace_id for r in rows], view)
                if format.lower() == "csv":
                    import csv
                    from io import StringIO
                    out = StringIO()
                    if data:
                        fieldnames = ["id", "timestamp", "actor", "action", "resource_type", "resource_id", "details", "ip_address"]
                        if view is None:
                            fieldnames += ["workspace_id", "workspace"]
                        writer = csv.DictWriter(out, fieldnames=fieldnames)
                        writer.writeheader()
                        for row in data:
                            row_flat = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in row.items()}
                            writer.writerow(row_flat)
                    from fastapi.responses import PlainTextResponse
                    return PlainTextResponse(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=audit_logs.csv"})
                from fastapi.responses import Response
                return Response(content=json.dumps(data), media_type="application/json", headers={"Content-Disposition": "attachment; filename=audit_logs.json"})
            except Exception as e:
                logger.error("Export audit logs failed: %s", e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/audit-logs/retention", tags=["Dashboard - Audit"])
        def run_audit_retention(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Run retention policy: delete entries older than AUDIT_RETENTION_DAYS."""
            try:
                from shared.utils.audit_service import run_retention
                result = run_retention()
                return result
            except Exception as e:
                logger.error("Audit retention run failed: %s", e)
                raise HTTPException(status_code=500, detail=str(e))

        @self.app.get("/dashboard/api/audit-logs/retention-config", tags=["Dashboard - Audit"])
        def get_audit_retention_config(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Get configured retention days (0 = keep forever)."""
            try:
                from shared.utils.audit_service import get_retention_days
                return {"retention_days": get_retention_days()}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        # ── Eval Framework ────────────────────────────────────────────────────

        @self.app.get("/dashboard/evals", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_evals(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/evals.html", {
                "request": request,
                "page_title": "Evals",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/api/evals/agent/{agent_name}/versions-list", tags=["Dashboard - Evals"])
        def list_agent_versions_for_eval(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Return available config versions for an agent — used to populate the run modal dropdown."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"versions": []}
            session = self.db_client.get_session()
            if not session:
                return {"versions": []}
            try:
                ac = session.query(self.AgentConfig).filter(self.AgentConfig.name == agent_name).first()
                if not ac:
                    return {"versions": []}
                versions = (
                    session.query(self.AgentConfigVersion)
                    .filter(self.AgentConfigVersion.agent_config_id == ac.id)
                    .order_by(self.AgentConfigVersion.version_number.desc())
                    .all()
                )
                return {
                    "versions": [
                        {
                            "id": v.id,
                            "version_number": v.version_number,
                            "tag": v.tag,
                            "change_type": v.change_type,
                            "created_at": v.created_at.isoformat() if v.created_at else None,
                        }
                        for v in versions
                    ]
                }
            except Exception as e:
                logger.error("Error listing versions for %s: %s", agent_name, e)
                return {"versions": [], "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/evals", tags=["Dashboard - Evals"])
        def list_eval_suites(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """List test suites grouped by agent with latest avg score and last run time."""
            if not self.db_client:
                return {"suites": []}
            session = self.db_client.get_session()
            if not session:
                return {"suites": []}
            try:
                from sqlalchemy import func
                rows = (
                    session.query(
                        self.TestCase.agent_name,
                        func.count(self.TestCase.id).label("test_case_count"),
                    )
                    .filter(self.TestCase.is_active.is_(True),
                            self.TestCase.workspace_id == ctx.workspace_id)
                    .group_by(self.TestCase.agent_name)
                    .all()
                )
                suites = []
                for row in rows:
                    latest = (
                        session.query(
                            func.max(self.EvalResult.run_at).label("last_run"),
                            func.avg(self.EvalResult.score).label("avg_score"),
                        )
                        .join(self.TestCase, self.EvalResult.test_case_id == self.TestCase.id)
                        .filter(self.TestCase.agent_name == row.agent_name,
                                self.TestCase.workspace_id == ctx.workspace_id)
                        .first()
                    )
                    suites.append({
                        "agent_name": row.agent_name,
                        "test_case_count": row.test_case_count,
                        "last_run": latest.last_run.isoformat() if latest and latest.last_run else None,
                        "avg_score": round(float(latest.avg_score), 3) if latest and latest.avg_score is not None else None,
                    })
                return {"suites": suites}
            except Exception as e:
                logger.error("Error listing eval suites: %s", e)
                return {"suites": [], "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/evals/agent/{agent_name}/history", tags=["Dashboard - Evals"])
        def get_eval_history(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Score history per version for Chart.js: [{version_number, version_id, avg_score, pass_rate, run_at}]"""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"history": []}
            session = self.db_client.get_session()
            if not session:
                return {"history": []}
            try:
                from sqlalchemy import func, case
                rows = (
                    session.query(
                        self.AgentConfigVersion.id.label("version_id"),
                        self.AgentConfigVersion.version_number,
                        func.avg(self.EvalResult.score).label("avg_score"),
                        func.avg(
                            case((self.EvalResult.passed == True, 1), else_=0)
                        ).label("pass_rate"),
                        func.max(self.EvalResult.run_at).label("run_at"),
                    )
                    .join(self.EvalResult, self.AgentConfigVersion.id == self.EvalResult.version_id)
                    .join(self.TestCase, self.EvalResult.test_case_id == self.TestCase.id)
                    .filter(self.TestCase.agent_name == agent_name,
                            self.TestCase.workspace_id == ctx.workspace_id)
                    .group_by(self.AgentConfigVersion.id, self.AgentConfigVersion.version_number)
                    .order_by(self.AgentConfigVersion.version_number.asc())
                    .all()
                )
                history = [
                    {
                        "version_id": r.version_id,
                        "version_number": r.version_number,
                        "avg_score": round(float(r.avg_score), 3) if r.avg_score is not None else None,
                        "pass_rate": round(float(r.pass_rate), 3) if r.pass_rate is not None else None,
                        "run_at": r.run_at.isoformat() if r.run_at else None,
                    }
                    for r in rows
                ]
                return {"history": history}
            except Exception as e:
                logger.error("Error fetching eval history for %s: %s", agent_name, e)
                return {"history": [], "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/evals/agent/{agent_name}", tags=["Dashboard - Evals"])
        def get_agent_test_cases(agent_name: str, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Return all active test cases for an agent with each case's latest eval result."""
            self._require_in_workspace(ctx, agent_name=agent_name)
            if not self.db_client:
                return {"test_cases": []}
            session = self.db_client.get_session()
            if not session:
                return {"test_cases": []}
            try:
                tcs = (
                    session.query(self.TestCase)
                    .filter(
                        self.TestCase.agent_name == agent_name,
                        self.TestCase.workspace_id == ctx.workspace_id,
                        self.TestCase.is_active.is_(True),
                    )
                    .order_by(self.TestCase.id.asc())
                    .all()
                )
                result = []
                for tc in tcs:
                    latest_result = (
                        session.query(self.EvalResult)
                        .filter(self.EvalResult.test_case_id == tc.id)
                        .order_by(self.EvalResult.run_at.desc())
                        .first()
                    )
                    d = tc.to_dict()
                    d["latest_result"] = latest_result.to_dict() if latest_result else None
                    result.append(d)
                return {"test_cases": result}
            except Exception as e:
                logger.error("Error fetching test cases for %s: %s", agent_name, e)
                return {"test_cases": [], "error": str(e)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/evals/feedback", tags=["Dashboard - Evals"])
        def list_rated_down_responses(
            request: Request,
            agent_name: str = Query(""),
            ctx: RequestContext = Depends(get_request_context),
        ):
            """
            Responses rated thumbs-down, with the question and answer resolved from
            the session, so one can be turned into a test case. Admin only: this is
            what visitors said to the agent.

            Deliberately sync: it reads up to one session store per row, which
            FastAPI then runs in its threadpool instead of on the event loop.
            """
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Admin access required")
            from shared.utils.feedback_service import extract_exchange, get_feedback_service

            service = get_feedback_service()
            rows = service.list_rated_down(ctx.workspace_id, agent_name=agent_name.strip() or None)
            events_by_session: Dict[Tuple[str, str], Optional[List[Dict[str, Any]]]] = {}
            for row in rows:
                key = (row["session_id"], row["agent_name"])
                if key not in events_by_session:
                    events_by_session[key] = self._get_session_events(*key)
                events = events_by_session[key]
                question, answer = extract_exchange(events or [], row["message_id"])
                reported_question = row.pop("reported_question", None)
                reported_answer = row.pop("reported_answer", None)
                # A standalone build's session is not here; it sent the exchange instead
                row["reported"] = not (question or answer) and bool(reported_question or reported_answer)
                if row["reported"]:
                    question, answer = reported_question, reported_answer
                row["question"] = question
                row["answer"] = answer
                row["session_available"] = events is not None
            return {"responses": rows, "agents": service.rated_down_agents(ctx.workspace_id)}

        # ── Suggested fixes: propose an instruction change, check it, apply it ──
        # Only the instruction is ever changed here. The request bodies carry no
        # other config field, and apply writes nothing else.

        def _improve_context(session, body: Dict[str, Any], workspace_id: int) -> Dict[str, Any]:
            """The agent and the bad exchange a suggestion is for."""
            from shared.utils.models import EvalResult, ResponseFeedback
            test_case_id, feedback_id = body.get("test_case_id"), body.get("feedback_id")
            if isinstance(test_case_id, int) and not isinstance(test_case_id, bool):
                tc = session.query(self.TestCase).filter(
                    self.TestCase.id == test_case_id, self.TestCase.workspace_id == workspace_id).first()
                if not tc:
                    raise HTTPException(status_code=404, detail="Test case not found")
                latest = (session.query(EvalResult).filter(EvalResult.test_case_id == tc.id)
                          .order_by(EvalResult.run_at.desc()).first())
                return {"agent_name": tc.agent_name, "question": tc.input,
                        "answer": latest.actual_output if latest else None,
                        "expected": tc.expected_output, "comment": None,
                        "source": {"test_case_id": tc.id}, "blocks_read": None}
            if isinstance(feedback_id, int) and not isinstance(feedback_id, bool):
                from shared.utils.feedback_service import extract_exchange
                from shared.utils.feedback_service import of_workspace
                fb = session.query(ResponseFeedback).filter(
                    ResponseFeedback.id == feedback_id, *of_workspace(workspace_id)).first()
                if not fb or not fb.agent_name:
                    raise HTTPException(status_code=404, detail="Rating not found")
                from shared.utils.agent_improver import blocks_read
                events = self._get_session_events(fb.session_id, fb.agent_name) or []
                question, answer = extract_exchange(events, fb.message_id)
                reported = not question and bool(fb.question)
                if reported:
                    # Sent by a standalone build, whose session this server cannot read
                    question, answer = fb.question, fb.answer
                if not question:
                    raise HTTPException(status_code=400, detail="The rated conversation is no longer available")
                return {"agent_name": fb.agent_name, "question": question, "answer": answer,
                        "expected": None, "comment": fb.comment, "source": {"feedback_id": fb.id},
                        "blocks_read": blocks_read(events, fb.message_id), "reported": reported}
            online_eval_id = body.get("online_eval_id")
            if isinstance(online_eval_id, int) and not isinstance(online_eval_id, bool):
                from shared.utils.agent_improver import blocks_read
                from shared.utils.models import OnlineEvalScore
                from shared.utils.online_evals import failed_criteria, last_exchange, transcript_of
                from shared.utils.workspaces import rows_of
                row = session.query(OnlineEvalScore).filter(
                    OnlineEvalScore.id == online_eval_id, OnlineEvalScore.status == "scored",
                    *rows_of(OnlineEvalScore, workspace_id)).first()
                if not row:
                    raise HTTPException(status_code=404, detail="Scored conversation not found")
                events = self._get_session_events(row.session_id, row.agent_name) or []
                question, answer = last_exchange(events)
                if not question:
                    raise HTTPException(status_code=400, detail="The conversation is no longer available")
                # The whole conversation, and what the judge found wrong with it
                comment = "The conversation was scored against criteria. Not met:\n" + "\n".join(
                    f"- {c.get('criterion')}: {c.get('reasoning')}" for c in failed_criteria(row.details))
                return {"agent_name": row.agent_name, "question": transcript_of(events), "answer": answer,
                        "expected": None, "comment": comment, "source": {"online_eval_id": row.id},
                        "blocks_read": blocks_read(events)}
            raise HTTPException(status_code=400, detail="test_case_id, feedback_id or online_eval_id is required")

        def _agent_row(session, agent_name: str, workspace_id: int):
            config = session.query(self.AgentConfig).join(
                self.Project, self.AgentConfig.project_id == self.Project.id).filter(
                self.AgentConfig.name == agent_name, self.Project.workspace_id == workspace_id).first()
            if not config:
                raise HTTPException(status_code=404, detail=f"Agent '{agent_name}' not found")
            return config

        def _proposed_instruction(body: Dict[str, Any]) -> str:
            from shared.utils.agent_improver import MAX_INSTRUCTION_CHARS
            instruction = body.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                raise HTTPException(status_code=400, detail="instruction is required")
            if len(instruction) > MAX_INSTRUCTION_CHARS:
                raise HTTPException(status_code=400, detail="instruction is too long")
            return instruction

        def _editable_blocks(project_id: int, labels) -> Dict[str, str]:
            """{label: value} for those of *labels* that exist in the project and are not read-only."""
            if not labels:
                return {}
            session = self.db_client.get_session()
            try:
                rows = session.query(self.MemoryBlock).filter(
                    self.MemoryBlock.project_id == project_id, self.MemoryBlock.label.in_(list(labels))).all()
                values = {r.label: r.value or "" for r in rows if not (r.get_metadata() or {}).get("read_only")}
            finally:
                session.close()
            return {label: values[label] for label in labels if label in values}

        def _proposed_blocks(project_id: int, body: Dict[str, Any]) -> Dict[str, str]:
            from shared.utils.agent_improver import MAX_BLOCK_CHARS
            blocks = body.get("blocks") or {}
            if not isinstance(blocks, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in blocks.items()):
                raise HTTPException(status_code=400, detail="blocks must map labels to values")
            if any(len(v) > MAX_BLOCK_CHARS for v in blocks.values()):
                raise HTTPException(status_code=400, detail="A block value is too long")
            missing = set(blocks) - set(_editable_blocks(project_id, list(blocks)))
            if missing:
                raise HTTPException(status_code=400,
                                    detail=f"Not an editable block of this project: {', '.join(sorted(missing))}")
            return blocks

        @self.app.post("/dashboard/api/evals/improve/propose", tags=["Dashboard - Evals"])
        async def propose_improvement(request: Request, ctx: RequestContext = Depends(get_request_context),
                                      body: Dict[str, Any] = Body(...)):
            """
            Suggest a revised instruction for the agent behind a failing test case
            or a thumbs-down, and revised values for the memory blocks it read while
            answering that the admin picked (`block_labels`; by default those named
            system_instruction_*). Nothing is saved.
            """
            from shared.utils.agent_improver import ImproveError, blocks_read, propose_instruction
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                found = _improve_context(session, body, ctx.workspace_id)
                config = _agent_row(session, found["agent_name"], ctx.workspace_id)
                current = config.instruction or ""
                description = config.description or ""
                project_id = config.project_id
                try:
                    tool_config = json.loads(config.tool_config) if config.tool_config else {}
                except (json.JSONDecodeError, TypeError):
                    tool_config = {}
                uses_blocks = await run_in_threadpool(self._has_memory_blocks, tool_config or {})
                snapshot = await run_in_threadpool(self._build_config_snapshot, config)
                shared_with = []
                for other in session.query(self.AgentConfig).filter(
                        self.AgentConfig.project_id == project_id, self.AgentConfig.name != config.name):
                    try:
                        if self._has_memory_blocks(json.loads(other.tool_config) if other.tool_config else {}):
                            shared_with.append(other.name)
                    except (json.JSONDecodeError, TypeError):
                        pass
            finally:
                session.close()

            requested = body.get("block_labels")
            labels = found["blocks_read"] or []
            if isinstance(requested, list):
                # A second suggestion with other blocks ticked: the admin picks among
                # the candidates the first one listed, so the test case is not rerun.
                labels = [label for label in requested if isinstance(label, str)]
            elif found["blocks_read"] is None and uses_blocks:
                from shared.utils.eval_agent_runner import SnapshotAgent
                events: List[Dict[str, Any]] = []
                try:
                    async with SnapshotAgent(snapshot) as agent:
                        await agent.ask(found["question"], events=events)
                except Exception as e:
                    logger.info("Could not rerun the test case to find the blocks it reads: %s", e)
                labels = blocks_read(events)
            candidates = _editable_blocks(project_id, labels) if uses_blocks else {}
            if isinstance(requested, list):
                selected = candidates
            else:
                selected = {k: v for k, v in candidates.items() if k.startswith("system_instruction_")}

            try:
                proposal = await asyncio.to_thread(
                    propose_instruction, current, description, found["question"], found["answer"],
                    found["expected"], found["comment"], None, selected,
                    ModelContext(agent_name=found["agent_name"]))
            except ImproveError as e:
                raise HTTPException(status_code=400, detail=str(e))
            return {"agent_name": found["agent_name"], "source": found["source"],
                    "question": found["question"], "answer": found["answer"],
                    "reported": found.get("reported", False),
                    "current_instruction": current, **proposal,
                    "candidate_blocks": [{"label": k, "value": v, "selected": k in selected}
                                         for k, v in candidates.items()],
                    "shared_with": shared_with}

        @self.app.post("/dashboard/api/evals/improve/check", tags=["Dashboard - Evals"])
        async def check_improvement(request: Request, ctx: RequestContext = Depends(get_request_context),
                                    body: Dict[str, Any] = Body(...)):
            """
            Run the agent's active eval suite with its current config and with the
            proposed instruction and block values, both in memory, and return the
            results side by side. Block values stand in for the stored ones only
            inside the run. Nothing is deployed or saved.
            """
            from shared.utils.eval_agent_runner import SnapshotAgent
            from shared.utils.eval_runner import EvalRunner
            agent_name = body.get("agent_name")
            instruction = _proposed_instruction(body)
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                config = _agent_row(session, agent_name if isinstance(agent_name, str) else "", ctx.workspace_id)
                project_id = config.project_id
                before = await run_in_threadpool(self._build_config_snapshot, config)
                cases = (session.query(self.TestCase)
                         .filter(self.TestCase.agent_name == config.name,
                                 self.TestCase.workspace_id == ctx.workspace_id,
                                 self.TestCase.is_active.is_(True))
                         .order_by(self.TestCase.id).all())
                session.expunge_all()
            finally:
                session.close()
            if not cases:
                raise HTTPException(status_code=400, detail="This agent has no active test cases to check against")
            blocks = _proposed_blocks(project_id, body)
            after = dict(before, instruction=instruction)

            runner = EvalRunner()

            async def _score(snapshot):
                results = {}
                async with SnapshotAgent(snapshot) as agent:
                    for tc in cases:
                        events: List[Dict[str, Any]] = []
                        try:
                            output = await agent.ask(tc.input, events=events)
                        except Exception as e:
                            results[tc.id] = {"output": None, "score": None, "passed": False,
                                              "error": f"{type(e).__name__}: {e}"}
                            continue
                        r = await run_in_threadpool(runner.score_output, tc, output, None, events, snapshot)
                        results[tc.id] = {"output": output, "score": r.score, "passed": r.passed,
                                          "error": r.error}
                return results

            from shared.utils.memory_blocks_service import block_overrides
            before_results = await _score(before)
            with block_overrides(project_id, blocks):
                after_results = await _score(after)

            def _summary(results):
                scored = [r["score"] for r in results.values() if r["score"] is not None]
                return {"passed": sum(1 for r in results.values() if r["passed"]),
                        "total": len(results),
                        "avg_score": round(sum(scored) / len(scored), 3) if scored else None}

            return {
                "agent_name": config.name,
                "cases": [{"id": tc.id, "input": tc.input, "expected_output": tc.expected_output,
                           "before": before_results[tc.id], "after": after_results[tc.id]}
                          for tc in cases],
                "before": _summary(before_results),
                "after": _summary(after_results),
            }

        # ── Playground: the same prompts on 2-3 variants of an agent ──────────────

        @self.app.get("/dashboard/api/evals/playground/agents", tags=["Dashboard - Evals"])
        def playground_agents(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Agents the Playground can run, with their model and how many active test cases they have."""
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                from sqlalchemy import func
                counts = dict(session.query(self.TestCase.agent_name, func.count(self.TestCase.id))
                              .filter(self.TestCase.is_active.is_(True),
                                      self.TestCase.workspace_id == ctx.workspace_id)
                              .group_by(self.TestCase.agent_name).all())
                agents = session.query(self.AgentConfig.name, self.AgentConfig.model_name) \
                    .join(self.Project, self.AgentConfig.project_id == self.Project.id) \
                    .filter(self.AgentConfig.type == "llm", self.Project.workspace_id == ctx.workspace_id) \
                    .order_by(self.AgentConfig.name).all()
                return {"agents": [{"name": name, "model_name": model, "active_cases": counts.get(name, 0)}
                                   for name, model in agents]}
            finally:
                session.close()

        @self.app.get("/dashboard/api/evals/playground/agent/{agent_name}", tags=["Dashboard - Evals"])
        def playground_agent(agent_name: str, request: Request,
                                   ctx: RequestContext = Depends(get_request_context)):
            """An agent's current model and instructions, and its stored versions, to start variants from."""
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                config = _agent_row(session, agent_name, ctx.workspace_id)
                versions = (session.query(self.AgentConfigVersion)
                            .filter(self.AgentConfigVersion.agent_config_id == config.id)
                            .order_by(self.AgentConfigVersion.version_number.desc()).limit(50).all())
                active = session.query(self.TestCase).filter(
                    self.TestCase.agent_name == config.name, self.TestCase.workspace_id == ctx.workspace_id,
                    self.TestCase.is_active.is_(True)).count()
                return {"name": config.name, "model_name": config.model_name,
                        "instruction": config.instruction or "", "active_cases": active,
                        "versions": [{"id": v.id, "version_number": v.version_number, "tag": v.tag,
                                      "created_at": v.created_at.isoformat() if v.created_at else None}
                                     for v in versions]}
            finally:
                session.close()

        @self.app.post("/dashboard/api/evals/playground/run", tags=["Dashboard - Evals"])
        async def playground_run(request: Request, ctx: RequestContext = Depends(get_request_context),
                                 body: Dict[str, Any] = Body(...)):
            """
            Run one prompt, or the agent's active eval suite, on 2-3 variants of the
            agent and return replies, scores, latency and cost side by side. A variant
            is the current config, or a stored version, with an optional other model
            and other instructions. Nothing is saved or deployed.
            """
            from shared.utils.agent_improver import MAX_INSTRUCTION_CHARS
            from shared.utils.eval_playground import (MAX_VARIANTS, MIN_VARIANTS, Case, Variant,
                                                      add_costs, run_variant, summarize)
            from shared.utils.eval_runner import EvalRunner

            agent_name = body.get("agent_name")
            mode = body.get("mode")
            if mode not in ("prompt", "suite"):
                raise HTTPException(status_code=400, detail="mode must be prompt or suite")
            raw_variants = body.get("variants")
            if not isinstance(raw_variants, list) or not MIN_VARIANTS <= len(raw_variants) <= MAX_VARIANTS:
                raise HTTPException(status_code=400,
                                    detail=f"Give {MIN_VARIANTS} to {MAX_VARIANTS} variants")

            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                config = _agent_row(session, agent_name if isinstance(agent_name, str) else "", ctx.workspace_id)
                current = await run_in_threadpool(self._build_config_snapshot, config)
                variants = []
                for i, raw in enumerate(raw_variants):
                    if not isinstance(raw, dict):
                        raise HTTPException(status_code=400, detail="Each variant must be an object")
                    snapshot = dict(current)
                    version_id = raw.get("version_id")
                    if version_id not in (None, ""):
                        version = session.get(self.AgentConfigVersion, version_id) \
                            if isinstance(version_id, int) else None
                        if version is None or version.agent_config_id != config.id:
                            raise HTTPException(status_code=400, detail="The version is not one of this agent's")
                        snapshot = dict(version.get_snapshot(), name=config.name)
                    model = raw.get("model_name")
                    if model not in (None, ""):
                        if not isinstance(model, str) or len(model) > 255 or any(c.isspace() for c in model):
                            raise HTTPException(status_code=400, detail="model_name must be a single model name")
                        snapshot["model_name"] = model
                    instruction = raw.get("instruction")
                    if instruction not in (None, ""):
                        if not isinstance(instruction, str) or len(instruction) > MAX_INSTRUCTION_CHARS:
                            raise HTTPException(status_code=400, detail="instruction is too long")
                        snapshot["instruction"] = instruction
                    label = raw.get("label") if isinstance(raw.get("label"), str) and raw.get("label").strip() \
                        else f"Variant {chr(65 + i)}"
                    variants.append(Variant(label=label.strip()[:60], snapshot=snapshot))

                if mode == "suite":
                    rows = (session.query(self.TestCase)
                            .filter(self.TestCase.agent_name == config.name,
                                    self.TestCase.workspace_id == ctx.workspace_id,
                                    self.TestCase.is_active.is_(True))
                            .order_by(self.TestCase.id).all())
                    if not rows:
                        raise HTTPException(status_code=400, detail="This agent has no active test cases")
                    cases = [Case(id=r.id, input=r.input, expected_output=r.expected_output,
                                  eval_method=r.eval_method, threshold=r.threshold, judge_model=r.judge_model)
                             for r in rows]
                else:
                    prompt = body.get("prompt")
                    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 20000:
                        raise HTTPException(status_code=400, detail="prompt is required, at most 20000 characters")
                    expected = body.get("expected_output")
                    method = body.get("eval_method") or "semantic"
                    from shared.utils.eval_runner import EVAL_METHODS
                    if method not in EVAL_METHODS:
                        raise HTTPException(status_code=400, detail=f"eval_method must be one of {', '.join(EVAL_METHODS)}")
                    cases = [Case(input=prompt,
                                  expected_output=expected.strip() if isinstance(expected, str) and expected.strip() else None,
                                  eval_method=method)]
            finally:
                session.close()

            import hashlib
            from shared.utils.audit_service import ACTION_PLAYGROUND_RUN, RESOURCE_AGENT, log

            # Before the run, so a run that fails or never ends is recorded too.
            # Changed instructions are recorded by length and hash, not as text.
            audited = []
            for variant, raw in zip(variants, raw_variants):
                detail: Dict[str, Any] = {"label": variant.label,
                                          "model_name": variant.snapshot.get("model_name"),
                                          "version_id": raw.get("version_id") or None}
                text = variant.snapshot.get("instruction") or ""
                if text != (current.get("instruction") or ""):
                    detail["instruction_changed"] = {
                        "chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]}
                audited.append(detail)
            await run_in_threadpool(log, ctx.user_id, ACTION_PLAYGROUND_RUN, RESOURCE_AGENT, config.name,
                                    {"mode": mode, "cases": len(cases), "variants": audited}, request)

            # Have OpenRouter's prices before the runs log their calls, so a variant on
            # an openrouter model is not compared as unpriced
            from shared.utils.model_pricing import OPENROUTER_PREFIX, price_for
            from shared.utils.model_groups import answering_model
            from shared.utils.utils import model_context_of
            for model in {await run_in_threadpool(answering_model, v.snapshot.get("model_name"),
                                                  model_context_of(v.snapshot)) for v in variants}:
                if model.startswith(OPENROUTER_PREFIX):
                    await run_in_threadpool(price_for, model, True)
                    break

            scorer = EvalRunner()
            for variant in variants:
                await run_variant(variant, cases, scorer)

            session = self.db_client.get_session()
            try:
                add_costs(session, variants)
            finally:
                session.close()

            return {
                "agent_name": config.name,
                "mode": mode,
                "variants": [{"label": v.label, "model_name": v.snapshot.get("model_name"),
                              "error": v.error, "summary": summarize(v)} for v in variants],
                "cases": [{"id": c.id, "input": c.input, "expected_output": c.expected_output,
                           "results": [{k: v for k, v in variant.results[i].items() if k != "invocation_ids"}
                                       if i < len(variant.results) else None
                                       for variant in variants]}
                          for i, c in enumerate(cases)],
            }

        @self.app.post("/dashboard/api/evals/improve/apply", tags=["Dashboard - Evals"])
        async def apply_improvement(request: Request, ctx: RequestContext = Depends(get_request_context),
                                    body: Dict[str, Any] = Body(...)):
            """
            Replace the agent's instruction and block values with the reviewed ones:
            a new config version and a version per block, an audit entry naming what
            prompted it and every block version, and a runtime reload. Refused if the
            instruction or any of the blocks changed since the suggestion was made.
            """
            agent_name = body.get("agent_name")
            instruction = _proposed_instruction(body)
            base = body.get("base_instruction")
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                config = _agent_row(session, agent_name if isinstance(agent_name, str) else "", ctx.workspace_id)
                config_id, name, current = config.id, config.name, config.instruction or ""
                project_id = config.project_id
            finally:
                session.close()
            if not isinstance(base, str) or base != current:
                raise HTTPException(status_code=409,
                                    detail="The agent's instruction changed since this suggestion was made")
            blocks = _proposed_blocks(project_id, body)
            base_blocks = body.get("base_blocks") or {}
            stored = _editable_blocks(project_id, list(blocks))
            if not isinstance(base_blocks, dict) or any(base_blocks.get(k) != stored.get(k) for k in blocks):
                raise HTTPException(status_code=409,
                                    detail="A memory block changed since this suggestion was made")

            fields = []
            if instruction != current or not blocks:
                if not await run_in_threadpool(self._update_agent_config, config_id, {"instruction": instruction},
                                               changed_by=ctx.user_id):
                    raise HTTPException(status_code=500, detail="Failed to update the agent")
                fields.append("instruction")
            from shared.utils.memory_blocks_service import MemoryBlocksService
            svc = MemoryBlocksService(self.db_client)
            block_versions = {}
            for label, value in blocks.items():
                result = svc.modify_block(project_id, label, value=value, changed_by=ctx.user_id)
                if result.get("status") != "success":
                    status = 400 if result.get("error_code") in ("read_only", "too_long") else 500
                    raise HTTPException(status_code=status, detail=result.get("error_message")
                                        or f"Failed to update the block '{label}'")
                block_versions[label] = result.get("version_number")

            source = {k: body[k] for k in ("test_case_id", "feedback_id", "online_eval_id")
                      if isinstance(body.get(k), int)}
            details = {"config_id": config_id, "fields": fields, "via": "suggested_fix", **source}
            if block_versions:
                details["memory_blocks"] = block_versions
            audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_UPDATE, audit_service.RESOURCE_AGENT,
                              resource_id=name, details=details, request=request)
            try:
                import httpx
                from shared.utils.utils import get_adk_config
                adk_config = get_adk_config()
                async with httpx.AsyncClient(timeout=5.0) as client:
                    await client.post(f"http://{adk_config['adk_host']}:{adk_config['adk_port']}"
                                      f"/api/reload-agent/{name}")
            except Exception as reload_e:
                logger.info("Agent '%s' reload after suggested fix deferred: %s", name, reload_e)
            return {"success": True, "agent_name": name, "fields": fields, "memory_blocks": block_versions}

        @self.app.get("/dashboard/api/evals/agent/{agent_name}/online", tags=["Dashboard - Evals"])
        def get_online_eval_settings(agent_name: str, ctx: RequestContext = Depends(get_request_context)):
            """The agent's online eval settings (tool_config.online_evals), or null, and
            whether EVAL_JUDGE_MODEL gives a judge when the settings name none."""
            from shared.utils.online_evals import SETTINGS_KEY
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                config = _agent_row(session, agent_name, ctx.workspace_id)
                tool_config = json.loads(config.tool_config or "{}")
            except (json.JSONDecodeError, TypeError):
                tool_config = {}
            finally:
                session.close()
            settings = tool_config.get(SETTINGS_KEY) if isinstance(tool_config, dict) else None
            return {"settings": settings if isinstance(settings, dict) else None,
                    "default_judge": bool(os.environ.get("EVAL_JUDGE_MODEL"))}

        @self.app.put("/dashboard/api/evals/agent/{agent_name}/online", tags=["Dashboard - Evals"])
        def put_online_eval_settings(agent_name: str, request: Request,
                                     ctx: RequestContext = Depends(get_request_context),
                                     request_raw: bytes = Depends(raw_body)):
            """Store the agent's online eval settings in its tool_config: a new config
            version and an agent.update audit entry, as any edit of the agent."""
            from shared.utils.online_evals import SETTINGS_KEY, validated
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                # Another workspace's agent is a 404 whatever the body says
                config = _agent_row(session, agent_name, ctx.workspace_id)
                config_id, name = config.id, config.name
                try:
                    tool_config = json.loads(config.tool_config or "{}")
                except (json.JSONDecodeError, TypeError):
                    raise HTTPException(status_code=409, detail="The agent's tool_config is not valid JSON")
            finally:
                session.close()
            try:
                settings = validated(json.loads(request_raw or b"null"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise HTTPException(status_code=400, detail="The body must be JSON")
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            if not isinstance(tool_config, dict):
                raise HTTPException(status_code=409, detail="The agent's tool_config is not an object")
            tool_config[SETTINGS_KEY] = settings
            if not self._update_agent_config(config_id, {"tool_config": tool_config}, changed_by=ctx.user_id):
                raise HTTPException(status_code=500, detail="Failed to update the agent")
            audit_service.log(ctx.user_id, audit_service.ACTION_AGENT_UPDATE, audit_service.RESOURCE_AGENT,
                              resource_id=name, details={"config_id": config_id, "fields": ["tool_config"],
                                                         "via": "online_evals"}, request=request)
            return {"success": True, "settings": settings}

        @self.app.get("/dashboard/api/evals/agent/{agent_name}/online/results", tags=["Dashboard - Evals"])
        def get_online_eval_results(agent_name: str, ctx: RequestContext = Depends(get_request_context),
                                    days: int = Query(30, ge=1, le=366)):
            """The agent's online eval scores: the average per day beside the day's
            ratings, the conversations scored lowest with their last exchange, and how
            many were scored, skipped or failed. Deliberately sync: it reads a session
            store for each of the lowest."""
            from shared.utils.online_evals import results
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database not available")
            try:
                _agent_row(session, agent_name, ctx.workspace_id)
                return results(session, agent_name, ctx.workspace_id, days, self._get_session_events)
            finally:
                session.close()

        @self.app.post("/dashboard/api/evals", tags=["Dashboard - Evals"])
        def create_test_case(request: Request, ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Create a new test case."""
            body = json.loads(request_raw)
            agent_name = body.get("agent_name", "").strip()
            input_text = body.get("input", "").strip()
            expected = body.get("expected_output", "").strip()
            eval_method = body.get("eval_method", "exact_match").strip()

            if not agent_name or not input_text or not expected:
                raise HTTPException(status_code=400, detail="agent_name, input, and expected_output are required")
            from shared.utils.eval_runner import EVAL_METHODS
            if eval_method not in EVAL_METHODS:
                raise HTTPException(status_code=400, detail=f"eval_method must be one of {', '.join(EVAL_METHODS)}")

            source_feedback_id = body.get("source_feedback_id")
            if source_feedback_id is not None and (
                    isinstance(source_feedback_id, bool) or not isinstance(source_feedback_id, int)):
                raise HTTPException(status_code=400, detail="source_feedback_id must be an integer")
            if body.get("version_id") is not None:
                self._require_in_workspace(ctx, version_id=body["version_id"])

            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                workspace_id = agent_workspace_for(session, agent_name, ctx.is_platform_admin)
                if workspace_id != ctx.workspace_id:
                    raise HTTPException(status_code=404, detail="Agent not found")
                if source_feedback_id is not None:
                    from shared.utils.feedback_service import of_workspace
                    from shared.utils.models import ResponseFeedback
                    if not session.query(ResponseFeedback.id).filter(
                            ResponseFeedback.id == source_feedback_id,
                            *of_workspace(workspace_id)).first():
                        raise HTTPException(status_code=400, detail="source_feedback_id does not exist")
                    existing = session.query(self.TestCase.id).filter(
                        self.TestCase.source_feedback_id == source_feedback_id,
                        self.TestCase.is_active.is_(True)).first()
                    if existing:
                        raise HTTPException(
                            status_code=409,
                            detail=f"This response is already test case {existing[0]}")
                tc = self.TestCase(
                    agent_name=agent_name,
                    version_id=body.get("version_id"),
                    input=input_text,
                    expected_output=expected,
                    eval_method=eval_method,
                    judge_model=body.get("judge_model"),
                    threshold=float(body.get("threshold", 0.7)),
                    created_by=ctx.user_id,
                    source_feedback_id=source_feedback_id,
                    workspace_id=workspace_id,
                )
                session.add(tc)
                session.commit()
                session.refresh(tc)
                return {"test_case": tc.to_dict()}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("Error creating test case: %s", e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/evals/memory-cases", tags=["Dashboard - Evals"])
        def add_memory_cases(request: Request, ctx: RequestContext = Depends(get_request_context),
                             request_raw: bytes = Depends(raw_body)):
            """Adds the built-in cases of what an agent keeps about a person (#587, 0.7;
            shared/utils/memory_eval.py) to the agent's suite, but those it has already."""
            from shared.utils.memory_eval import BUILT_IN_CASES, METHOD
            body = json.loads(request_raw or b"{}")
            agent_name = body.get("agent_name") if isinstance(body, dict) else None
            if not isinstance(agent_name, str) or not agent_name.strip():
                raise HTTPException(status_code=400, detail="agent_name is required")
            agent_name = agent_name.strip()
            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                workspace_id = agent_workspace_for(session, agent_name, ctx.is_platform_admin)
                if workspace_id != ctx.workspace_id:
                    raise HTTPException(status_code=404, detail="Agent not found")
                have = {row[0] for row in session.query(self.TestCase.input).filter(
                    self.TestCase.agent_name == agent_name, self.TestCase.workspace_id == workspace_id,
                    self.TestCase.is_active.is_(True))}
                added = 0
                for input_text, guidance in BUILT_IN_CASES:
                    if input_text in have:
                        continue
                    session.add(self.TestCase(agent_name=agent_name, input=input_text,
                                              expected_output=guidance, eval_method=METHOD,
                                              threshold=1.0, created_by=ctx.user_id,
                                              workspace_id=workspace_id))
                    added += 1
                session.commit()
                return {"added": added}
            finally:
                session.close()

        @self.app.put("/dashboard/api/evals/{test_case_id}", tags=["Dashboard - Evals"])
        def update_test_case(test_case_id: int, request: Request, ctx: RequestContext = Depends(get_request_context), request_raw: bytes = Depends(raw_body)):
            """Update a test case's fields."""
            self._require_in_workspace(ctx, test_case_id=test_case_id)
            body = json.loads(request_raw)
            if body.get("version_id") is not None:
                self._require_in_workspace(ctx, version_id=body["version_id"])
            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                tc = session.query(self.TestCase).filter(self.TestCase.id == test_case_id).first()
                if not tc:
                    raise HTTPException(status_code=404, detail="Test case not found")
                updatable = ("input", "expected_output", "eval_method", "judge_model", "threshold", "version_id")
                for field in updatable:
                    if field in body:
                        setattr(tc, field, body[field])
                from shared.utils.eval_runner import EVAL_METHODS
                if "eval_method" in body and body["eval_method"] not in EVAL_METHODS:
                    raise HTTPException(status_code=400, detail="Invalid eval_method")
                session.commit()
                session.refresh(tc)
                return {"test_case": tc.to_dict()}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("Error updating test case %s: %s", test_case_id, e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.delete("/dashboard/api/evals/{test_case_id}", tags=["Dashboard - Evals"])
        def delete_test_case(test_case_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Soft-delete a test case (sets is_active=False)."""
            self._require_in_workspace(ctx, test_case_id=test_case_id)
            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                tc = session.query(self.TestCase).filter(self.TestCase.id == test_case_id).first()
                if not tc:
                    raise HTTPException(status_code=404, detail="Test case not found")
                tc.is_active = False
                session.commit()
                return {"success": True}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("Error deleting test case %s: %s", test_case_id, e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/evals/version/{version_id}/run", tags=["Dashboard - Evals"])
        async def run_version_eval_suite(version_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """
            Run the eval suite for all active test cases linked to the agent of this version.

            Body: {"results": [{"test_case_id": int, "actual_output": str}]}

            If results is empty, returns a dry-run response with the list of inputs
            that need to be evaluated (for the version history modal "Run Evals" flow).
            """
            await run_in_threadpool(self._require_in_workspace, ctx, version_id=version_id)
            body = await request.json()
            # submitted is optional — if absent or empty, agent is invoked automatically
            submitted = body.get("results", [])

            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                version = session.query(self.AgentConfigVersion).filter(self.AgentConfigVersion.id == version_id).first()
                if not version:
                    raise HTTPException(status_code=404, detail="Version not found")

                # Derive agent name from the version's config snapshot
                snapshot = version.get_snapshot() if hasattr(version, "get_snapshot") else {}
                agent_name = snapshot.get("name") if snapshot else None
                if not agent_name:
                    ac = session.query(self.AgentConfig).filter(self.AgentConfig.id == version.agent_config_id).first()
                    agent_name = ac.name if ac else None
                if not agent_name:
                    raise HTTPException(status_code=400, detail="Could not determine agent name for this version")

                # Fetch active test cases for this agent
                test_cases = (
                    session.query(self.TestCase)
                    .filter(self.TestCase.agent_name == agent_name, self.TestCase.is_active.is_(True),
                            self.TestCase.workspace_id == ctx.workspace_id)
                    .all()
                )

                if not test_cases:
                    return {"passed": 0, "failed": 0, "avg_score": None, "pass_rate": None, "results": []}

                # Build lookup from any manually supplied actual_outputs
                output_map = {r["test_case_id"]: r["actual_output"] for r in submitted if r.get("actual_output")}

                from shared.utils.eval_runner import EvalRunner
                from shared.utils.eval_agent_runner import SnapshotAgent
                runner = EvalRunner()

                to_invoke = [tc for tc in test_cases if not output_map.get(tc.id)]
                run_events: Dict[int, List[Dict[str, Any]]] = {}
                if to_invoke:
                    # The version's own config, not the deployed agent, answers
                    async with SnapshotAgent(snapshot) as agent:
                        for tc in to_invoke:
                            run_events[tc.id] = []
                            output_map[tc.id] = await agent.ask(tc.input, events=run_events[tc.id])
                answered = await run_in_threadpool(self._eval_answered_by, run_events, agent_name, snapshot.get("model_name"))

                persisted = []
                for tc in test_cases:
                    actual_output = output_map.get(tc.id)
                    run_result = await run_in_threadpool(runner.score_output, tc, actual_output, version_id,
                                                         run_events.get(tc.id), snapshot)
                    model_name, model_group = answered.get(tc.id, (None, None))
                    er = self.EvalResult(
                        test_case_id=run_result.test_case_id,
                        version_id=run_result.version_id,
                        actual_output=run_result.actual_output,
                        score=run_result.score,
                        passed=run_result.passed,
                        eval_method=run_result.eval_method,
                        details=run_result.details,
                        error=run_result.error,
                        model_name=model_name,
                        model_group=model_group,
                    )
                    session.add(er)
                    persisted.append(run_result)

                session.commit()

                if not persisted:
                    return {"passed": 0, "failed": 0, "avg_score": None, "pass_rate": None, "results": []}

                scored = [r for r in persisted if r.score is not None]
                passed_count = sum(1 for r in persisted if r.passed)
                failed_count = sum(1 for r in persisted if r.passed is False)
                avg_score = round(sum(r.score for r in scored) / len(scored), 3) if scored else None
                pass_rate = round(passed_count / len(persisted), 3) if persisted else None

                # Regression alert: compare against previous version's avg score
                regression_alert = False
                try:
                    prev_version = (
                        session.query(self.AgentConfigVersion)
                        .filter(
                            self.AgentConfigVersion.agent_config_id == version.agent_config_id,
                            self.AgentConfigVersion.version_number < version.version_number,
                        )
                        .order_by(self.AgentConfigVersion.version_number.desc())
                        .first()
                    )
                    if prev_version and avg_score is not None:
                        from sqlalchemy import func
                        prev_avg_row = (
                            session.query(func.avg(self.EvalResult.score))
                            .join(self.TestCase, self.EvalResult.test_case_id == self.TestCase.id)
                            .filter(
                                self.EvalResult.version_id == prev_version.id,
                                self.TestCase.agent_name == agent_name,
                                self.TestCase.workspace_id == ctx.workspace_id,
                            )
                            .scalar()
                        )
                        if prev_avg_row is not None:
                            prev_avg = float(prev_avg_row)
                            regression = prev_avg - avg_score
                            if regression > 0.05:
                                regression_alert = True
                                webhook_url = os.getenv("EVAL_REGRESSION_WEBHOOK_URL")
                                if webhook_url:
                                    try:
                                        import httpx
                                        from datetime import datetime, timezone
                                        payload = {
                                            "type": "eval_regression_alert",
                                            "timestamp": datetime.now(timezone.utc).isoformat(),
                                            "agent_name": agent_name,
                                            "version_id": version_id,
                                            "new_avg_score": avg_score,
                                            "prev_avg_score": round(prev_avg, 3),
                                            "regression": round(regression, 4),
                                        }
                                        import asyncio
                                        async with httpx.AsyncClient() as client:
                                            await client.post(webhook_url, json=payload, timeout=10.0)
                                    except Exception as wh_err:
                                        logger.warning("Regression webhook failed: %s", wh_err)
                except Exception as reg_err:
                    logger.warning("Regression check failed: %s", reg_err)

                return {
                    "passed": passed_count,
                    "failed": failed_count,
                    "avg_score": avg_score,
                    "pass_rate": pass_rate,
                    "regression_alert": regression_alert,
                    # Every model that answered, for "on <model>" beside the scores
                    "models": sorted({m for m, _ in answered.values() if m}),
                    "results": [
                        {
                            "test_case_id": r.test_case_id,
                            "score": r.score,
                            "passed": r.passed,
                            "eval_method": r.eval_method,
                            "details": r.details,
                            "error": r.error,
                            "model_name": answered.get(r.test_case_id, (None, None))[0],
                            "model_group": answered.get(r.test_case_id, (None, None))[1],
                        }
                        for r in persisted
                    ],
                }
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("Error running eval suite for version %s: %s", version_id, e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/evals/{test_case_id}/run", tags=["Dashboard - Evals"])
        async def run_single_eval(test_case_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """
            Score a single test case.
            Body: {"version_id": int, "actual_output"?: str}
            If actual_output is omitted the agent is invoked automatically.
            """
            await run_in_threadpool(self._require_in_workspace, ctx, test_case_id=test_case_id)
            body = await request.json()
            actual_output = (body.get("actual_output") or "").strip()
            version_id = body.get("version_id")

            if not version_id:
                raise HTTPException(status_code=400, detail="version_id is required")
            # The result is stored against the version, a given actual_output too
            await run_in_threadpool(self._require_in_workspace, ctx, version_id=version_id)

            if not self.db_client:
                raise HTTPException(status_code=503, detail="Database not available")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=503, detail="Database session not available")
            try:
                tc = session.query(self.TestCase).filter(self.TestCase.id == test_case_id).first()
                if not tc:
                    raise HTTPException(status_code=404, detail="Test case not found")

                if not actual_output:
                    from shared.utils.eval_agent_runner import SnapshotAgent
                    version = session.query(self.AgentConfigVersion).filter(
                        self.AgentConfigVersion.id == version_id).first()
                    if not version:
                        raise HTTPException(status_code=404, detail="Version not found")
                    snapshot = version.get_snapshot()
                    # The version now decides what runs, so it has to be this agent's
                    if snapshot.get("name") != tc.agent_name:
                        raise HTTPException(
                            status_code=400,
                            detail=f"Version {version_id} is not a version of agent '{tc.agent_name}'")
                    events: List[Dict[str, Any]] = []
                    async with SnapshotAgent(snapshot) as agent:
                        actual_output = await agent.ask(tc.input, events=events)
                    model_name, model_group = (await run_in_threadpool(
                        self._eval_answered_by, {tc.id: events}, tc.agent_name, snapshot.get("model_name")))[tc.id]
                else:
                    model_name = model_group = None
                    events, snapshot = None, None

                from shared.utils.eval_runner import EvalRunner
                runner = EvalRunner()
                run_result = await run_in_threadpool(runner.score_output, tc, actual_output, version_id,
                                                     events, snapshot)

                er = self.EvalResult(
                    test_case_id=run_result.test_case_id,
                    version_id=run_result.version_id,
                    actual_output=run_result.actual_output,
                    score=run_result.score,
                    passed=run_result.passed,
                    eval_method=run_result.eval_method,
                    details=run_result.details,
                    error=run_result.error,
                    model_name=model_name,
                    model_group=model_group,
                )
                session.add(er)
                session.commit()
                session.refresh(er)
                return {"result": er.to_dict()}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("Error running eval for test case %s: %s", test_case_id, e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        # ── Trigger Engine ────────────────────────────────────────────────────

        @self.app.get("/dashboard/triggers", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_triggers(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            projects = self._get_all_projects(ctx.workspace_id)
            from ..account_tools import names_in
            agents = self._get_all_agent_configs(workspace_id=ctx.workspace_id)
            return self.templates.TemplateResponse(request, "dashboard/triggers.html", {
                "request": request,
                "page_title": "Triggers",
                "username": ctx.user_id,
                "projects": projects,
                "agents": [{"name": a.get("name", ""), "type": a.get("type", ""), "project_id": a.get("project_id"), "parent_agents": a.get("parent_agents") or [],
                            "account_servers": names_in(a.get("mcp_servers_config"))} for a in agents],
                "is_admin": True,
            })

        # ── Chat Integrations ─────────────────────────────────────────────────

        @self.app.get("/dashboard/integrations", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_integrations(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            projects = self._get_all_projects(ctx.workspace_id)
            agents = self._get_all_agent_configs(workspace_id=ctx.workspace_id)
            return self.templates.TemplateResponse(request, "dashboard/integrations.html", {
                "request": request,
                "page_title": "Integrations",
                "username": ctx.user_id,
                "projects": projects,
                "agents": [{"name": a.get("name", ""), "type": a.get("type", ""), "project_id": a.get("project_id"), "parent_agents": a.get("parent_agents") or []} for a in agents],
                "is_admin": True,
            })

        # ── Client apps and their keys (server/client_app_routes.py) ───────────

        @self.app.get("/dashboard/app-keys", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_app_keys(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/app_keys.html", {
                "request": request,
                "page_title": "App keys",
                "username": ctx.user_id,
                "is_admin": True,
            })

        @self.app.get("/dashboard/workroom/canvas", response_class=HTMLResponse, include_in_schema=False,
                      tags=["Dashboard - Pages"])
        def dashboard_workroom_canvas(ctx: RequestContext = Depends(get_request_context)):
            """An empty page that runs the code shown in the Work Room canvas.

            The code arrives by postMessage from the Work Room (workroom-canvas-frame.js).
            The page's own policy sandboxes it, see server.csp.canvas_policy.
            The script is inline: Chrome refuses a sandboxed page's requests to a
            loopback or private address, which is where MATE often runs.
            """
            from server.csp import CSP_HEADER, canvas_policy

            script = (self.project_root / "static" / "js" / "workroom-canvas-frame.js").read_text(encoding="utf-8")
            html = ('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>'
                    f'<script>{script}</script></body></html>')
            return HTMLResponse(html, headers={CSP_HEADER: canvas_policy()})

        @self.app.get("/dashboard/workroom", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_workroom(request: Request, agent: Optional[str] = None, session: Optional[str] = None, ctx: RequestContext = Depends(get_request_context)):
            is_admin = ctx.is_admin
            agent_list = []
            for a in self._chat_agents(ctx, self._get_all_agent_configs(workspace_id=ctx.workspace_id)):
                desc = a.get("description") or ""
                if not desc:
                    instr = a.get("instruction") or ""
                    desc = instr[:120] + ("…" if len(instr) > 120 else "")
                agent_list.append({
                    "name": a.get("name", ""),
                    "display_name": a.get("display_name") or a.get("name", ""),
                    "description": desc,
                    "type": a.get("type", "llm"),
                })
            from server.invitation_routes import invitations_for
            return self.templates.TemplateResponse(request, "dashboard/workroom.html", {
                "request": request,
                "page_title": "Work Room",
                "username": ctx.user_id,
                "agents": agent_list,
                "selected_agent": agent or "",
                "selected_session": session or "",
                "is_admin": is_admin,
                "pending": not agent_list and self._is_waiting(ctx.user_id),
                "invitations": invitations_for(request, ctx.user_id) if not agent else [],
            })

        @self.app.get("/dashboard/api/palette", tags=["Dashboard - Pages"])
        async def command_palette(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """The agents and the caller's own recent sessions the command palette jumps to."""
            return await asyncio.to_thread(self._palette, ctx)

        @self.app.get("/dashboard/api/workroom/sessions", tags=["Dashboard - WorkRoom"])
        def list_workroom_sessions(request: Request, agent: str = Query(..., min_length=1),
                                   q: str = Query("", max_length=200),
                                   offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=200),
                                   ctx: RequestContext = Depends(get_request_context)):
            """A page of the caller's own sessions with an agent of their workspace, newest
            first, by title: the Work Room's sidebar. q keeps the titles that hold every
            word of it."""
            self._require_usable_agent(ctx, agent)
            return self._workroom_sessions(agent, ctx.user_id, q, offset, limit)

        @self.app.get("/dashboard/api/workroom/sessions/search", tags=["Dashboard - WorkRoom"])
        async def search_workroom_sessions(request: Request, agent: str = Query(..., min_length=1),
                                           q: str = Query(..., min_length=1, max_length=200),
                                           ctx: RequestContext = Depends(get_request_context)):
            """The caller's own sessions with an agent of their workspace whose messages
            hold every word of q: the Work Room's session search."""
            await run_in_threadpool(self._require_usable_agent, ctx, agent)
            matches = await asyncio.to_thread(self._search_session_messages, agent, ctx.user_id, q)
            return {"sessions": matches}

        @self.app.get("/dashboard/api/workroom/sessions/events", tags=["Dashboard - WorkRoom"])
        def read_workroom_session(request: Request, agent: str = Query(..., min_length=1),
                                  session: str = Query(..., min_length=1, max_length=255),
                                  before: str = Query("", max_length=255),
                                  limit: int = Query(50, ge=1, le=200),
                                  ctx: RequestContext = Depends(get_request_context)):
            """The latest part of one of the caller's own sessions with an agent of their
            workspace, whole turns, oldest event first. The answer's before, sent back,
            asks for the part before it."""
            self._require_usable_agent(ctx, agent)
            part = self._workroom_events(agent, ctx.user_id, session, before, limit)
            if part is None:
                raise HTTPException(status_code=404, detail="Session not found")
            return part

        @self.app.post("/dashboard/api/workroom/title", tags=["Dashboard - WorkRoom"])
        async def generate_session_title(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Generate and persist a descriptive title for a Work Room session."""
            import httpx
            body = await request.json()
            agent = body.get("agent", "").strip()
            user_id = body.get("user_id", "").strip()
            session_id = body.get("session_id", "").strip()
            if not agent or not user_id or not session_id:
                raise HTTPException(status_code=400, detail="agent, user_id, session_id required")
            # The session is read with the server's rights: only one of the caller's
            # own, as the proxy allows, on an agent of their workspace
            if user_id != ctx.user_id and not ctx.is_admin:
                raise HTTPException(status_code=404, detail="Session not found")
            await run_in_threadpool(self._require_in_workspace, ctx, agent_name=agent)

            # Each part escaped whole: httpx resolves '..' in a path, so an unescaped
            # session_id could name another agent's session
            from urllib.parse import quote
            adk_session_url = (f"http://{self.adk_host}:{self.adk_port}/apps/{quote(agent, safe='')}"
                               f"/users/{quote(user_id, safe='')}/sessions/{quote(session_id, safe='')}")
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(adk_session_url)
                if not resp.is_success:
                    raise HTTPException(status_code=502, detail="Failed to fetch session from ADK")
                data = resp.json()
            except httpx.RequestError as exc:
                raise HTTPException(status_code=502, detail=f"ADK unreachable: {exc}")

            # Return existing title without regenerating
            existing_title = (data.get("state") or {}).get("_title", "")
            if existing_title:
                return {"title": existing_title}

            # Extract first user message
            first_user_text = ""
            for ev in (data.get("events") or []):
                if ev.get("author") == "user":
                    parts = (ev.get("content") or {}).get("parts") or []
                    for p in parts:
                        if p.get("text"):
                            first_user_text = p["text"]
                            break
                if first_user_text:
                    break

            if not first_user_text:
                return {"title": ""}

            # Generate a short title via LiteLLM
            title = ""
            model = os.environ.get("TITLE_GEN_MODEL")
            first_words = " ".join(first_user_text.split())
            first_words = first_words[:50] + ("…" if len(first_words) > 50 else "")
            if model:
                from shared.utils.model_groups import aside_refusal
                refusal = await asyncio.to_thread(aside_refusal, model, ModelContext(agent_name=agent))
                if refusal:
                    logger.info("Session title not generated: %s", refusal)
                    model = None
            if not model:
                title = first_words
            else:
                try:
                    from shared.utils.provider_keys import completion
                    # On the key of the agent's workspace
                    gen_resp = await asyncio.to_thread(
                        completion, ModelContext(agent_name=agent),
                        model=model,
                        messages=[{"role": "user", "content": (
                            "Generate a concise 4-6 word title for this conversation. "
                            "Reply with ONLY the title, no quotes or trailing punctuation.\n\n"
                            f"First message: {first_user_text[:400]}"
                        )}],
                        temperature=0.3,
                        max_tokens=30,
                    )
                    title = gen_resp.choices[0].message.content.strip().strip('"').strip("'").rstrip(".") or first_words
                except Exception as exc:
                    logger.warning("Session title generation failed: %s", exc)
                    title = first_words

            # Persist to ADK session state
            if title:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        await client.patch(adk_session_url, json={"stateDelta": {"_title": title}})
                except Exception as exc:
                    logger.warning("Session title PATCH failed: %s", exc)

            return {"title": title}

        @self.app.get("/dashboard/api/triggers", tags=["Dashboard - Triggers"])
        def list_triggers(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            project_id: Optional[int] = None,
            agent_name: Optional[str] = None,
        ):
            """List all triggers with optional filters."""
            if not self.db_client:
                return {"triggers": []}
            session = self.db_client.get_session()
            if not session:
                return {"triggers": []}
            try:
                q = session.query(self.AgentTrigger).filter(
                    *in_projects_of(self.AgentTrigger.project_id, ctx.workspace_id))
                if project_id is not None:
                    q = q.filter(self.AgentTrigger.project_id == project_id)
                if agent_name:
                    q = q.filter(self.AgentTrigger.agent_name == agent_name)
                rows = q.order_by(self.AgentTrigger.created_at.desc()).all()
                return {"triggers": [r.to_dict() for r in rows]}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.get("/dashboard/api/system-jobs", tags=["Dashboard - Triggers"])
        def list_system_jobs(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """List all active programmatically-registered system cron jobs."""
            if not ctx.is_platform_admin:
                from fastapi import HTTPException
                raise HTTPException(status_code=403, detail="Forbidden")
            
            try:
                from shared.utils.trigger_runner import get_trigger_runner
                runner = get_trigger_runner()
                scheduler = runner._scheduler
                
                result = []
                if scheduler and scheduler.running:
                    jobs = scheduler.get_jobs()
                    for job in jobs:
                        result.append({
                            "id": job.id,
                            "name": job.name,
                            "next_run_time": job.next_run_time.isoformat() if job.next_run_time else None,
                            "trigger": str(job.trigger)
                        })
                return {"jobs": result}
            except Exception as e:
                from fastapi import HTTPException
                raise HTTPException(status_code=500, detail=str(e))

        @self.app.post("/dashboard/api/system-jobs/{job_id}/toggle", tags=["Dashboard - Triggers"])
        def toggle_system_job(
            job_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context)
        ):
            """Pause or resume a system background job."""
            if not ctx.is_platform_admin:
                from fastapi import HTTPException
                raise HTTPException(status_code=403, detail="Forbidden")
            
            try:
                from shared.utils.trigger_runner import get_trigger_runner
                runner = get_trigger_runner()
                scheduler = runner._scheduler
                if not scheduler or not scheduler.running:
                    return {"success": False, "error": "Scheduler is not running"}
                
                job = scheduler.get_job(job_id)
                if not job:
                    return {"success": False, "error": "Job not found"}
                
                if job.next_run_time is None:
                    scheduler.resume_job(job_id)
                    status = "enabled"
                else:
                    scheduler.pause_job(job_id)
                    status = "disabled"
                
                return {"success": True, "status": status}
            except Exception as e:
                return {"success": False, "error": str(e)}

        @self.app.post("/dashboard/api/system-jobs/{job_id}/reschedule", tags=["Dashboard - Triggers"])
        def reschedule_system_job(
            job_id: str,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Reschedule a system background job using a standard cron expression."""
            if not ctx.is_platform_admin:
                from fastapi import HTTPException
                raise HTTPException(status_code=403, detail="Forbidden")
            
            try:
                body = json.loads(request_raw)
                cron_expr = body.get("cron_expression")
                if not cron_expr:
                    return {"success": False, "error": "Missing cron_expression"}
                
                from shared.utils.trigger_runner import get_trigger_runner
                from apscheduler.triggers.cron import CronTrigger
                runner = get_trigger_runner()
                scheduler = runner._scheduler
                if not scheduler or not scheduler.running:
                    return {"success": False, "error": "Scheduler is not running"}
                
                job = scheduler.get_job(job_id)
                if not job:
                    return {"success": False, "error": "Job not found"}
                
                try:
                    trigger = CronTrigger.from_crontab(cron_expr, timezone="UTC")
                except Exception as pe:
                    return {"success": False, "error": f"Invalid cron expression: {pe}"}
                
                scheduler.reschedule_job(job_id, trigger=trigger)
                updated_job = scheduler.get_job(job_id)
                
                return {
                    "success": True,
                    "next_run_time": updated_job.next_run_time.isoformat() if updated_job.next_run_time else None,
                    "trigger": str(updated_job.trigger)
                }
            except Exception as e:
                return {"success": False, "error": str(e)}

        @self.app.post("/dashboard/api/triggers", tags=["Dashboard - Triggers"])
        def create_trigger(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Create a new trigger.

            Returns trigger + fire_key and signing_secret (webhook triggers only,
            both shown once).
            """
            from shared.utils.trigger_runner import (
                UNIMPLEMENTED_TRIGGER_TYPES, get_trigger_runner, generate_webhook_path,
                trigger_config_error,
            )

            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database unavailable")
            body = json.loads(request_raw)
            trigger_type = body.get("trigger_type", "cron")
            # Nothing fires these, so creating one only produces a row that looks
            # like automation and never runs. Refuse rather than store it.
            if trigger_type in UNIMPLEMENTED_TRIGGER_TYPES:
                raise HTTPException(
                    status_code=400,
                    detail=f"trigger_type '{trigger_type}' is not implemented and would never fire. "
                           "Use 'cron' or 'webhook'.",
                )
            self._keep_hidden_values(body, None)
            config_error = trigger_config_error(
                trigger_type, body.get("cron_expression"),
                body.get("output_type", "memory_block"), body.get("output_config"),
            )
            if config_error:
                raise HTTPException(status_code=400, detail=config_error)
            project_id = self._body_project_id(body.get("project_id", 0))
            self._require_in_workspace(ctx, agent_name=body.get("agent_name", ""), project_id=project_id)
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                raw_fire_key = None
                fire_key_hash = None
                signing_secret = None
                webhook_path = None

                if trigger_type == "webhook":
                    name = body.get("name", "trigger")
                    webhook_path = generate_webhook_path(name)
                    # Ensure uniqueness (collision is astronomically unlikely but safe to check)
                    for _ in range(5):
                        exists = session.query(self.AgentTrigger).filter(
                            self.AgentTrigger.webhook_path == webhook_path
                        ).first()
                        if not exists:
                            break
                        webhook_path = generate_webhook_path(name)
                    raw_fire_key, fire_key_hash = get_trigger_runner().generate_fire_key()
                    # Always minted, so enabling verification later needs no
                    # rotation dance — it is simply not used until asked for.
                    signing_secret = get_trigger_runner().generate_signing_secret()

                trigger = self.AgentTrigger(
                    name=body.get("name", "").strip(),
                    description=body.get("description", ""),
                    trigger_type=trigger_type,
                    agent_name=body.get("agent_name", ""),
                    project_id=project_id,
                    prompt=body.get("prompt", ""),
                    cron_expression=body.get("cron_expression"),
                    webhook_path=webhook_path,
                    fire_key_hash=fire_key_hash,
                    signing_secret=signing_secret,
                    require_signature=bool(body.get("require_signature", False)),
                    output_type=body.get("output_type", "memory_block"),
                    is_enabled=body.get("is_enabled", True),
                    created_by=ctx.user_id,
                )
                trigger.set_output_config(body.get("output_config") or {})
                session.add(trigger)
                session.commit()
                session.refresh(trigger)
                get_trigger_runner().sync_cron_jobs()
                result = {"trigger": trigger.to_dict()}
                if raw_fire_key:
                    result["fire_key"] = raw_fire_key
                if signing_secret:
                    result["signing_secret"] = signing_secret
                return result
            except Exception as e:
                session.rollback()
                logger.error("create_trigger error: %s", e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.put("/dashboard/api/triggers/{trigger_id}", tags=["Dashboard - Triggers"])
        def update_trigger(
            trigger_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Update a trigger.

            Pass regenerate_fire_key=true to rotate the webhook key, or
            regenerate_signing_secret=true to rotate the body-signing secret.
            """
            from shared.utils.trigger_runner import (
                UNIMPLEMENTED_TRIGGER_TYPES, get_trigger_runner, trigger_config_error,
            )

            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database unavailable")
            body = json.loads(request_raw)
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                trigger = self._workspace_trigger(session, ctx, trigger_id)
                self._keep_hidden_values(body, {"output_config": trigger.get_output_config()})
                if "agent_name" in body or "project_id" in body:
                    project_id = self._body_project_id(body.get("project_id", trigger.project_id))
                    self._require_in_workspace(
                        ctx, agent_name=body.get("agent_name", trigger.agent_name), project_id=project_id)

                # Block converting a working trigger into an unfireable type. A row
                # already stored as one may still be saved unchanged, so a legacy
                # trigger can be renamed or — the point — disabled.
                new_type = body.get("trigger_type")
                if (new_type in UNIMPLEMENTED_TRIGGER_TYPES
                        and new_type != trigger.trigger_type):
                    raise HTTPException(
                        status_code=400,
                        detail=f"trigger_type '{new_type}' is not implemented and would never fire. "
                               "Use 'cron' or 'webhook'.",
                    )

                # Validate the configuration the trigger would end up with, but only
                # when this request changes it: rotating a key on an older trigger
                # must not fail over a schedule or output nobody touched.
                if any(k in body for k in ("trigger_type", "cron_expression",
                                           "output_type", "output_config")):
                    config_error = trigger_config_error(
                        body.get("trigger_type", trigger.trigger_type),
                        body.get("cron_expression", trigger.cron_expression),
                        body.get("output_type", trigger.output_type),
                        body["output_config"] if "output_config" in body
                        else trigger.get_output_config(),
                    )
                    if config_error:
                        raise HTTPException(status_code=400, detail=config_error)

                for field in ("name", "description", "trigger_type", "agent_name", "prompt",
                              "cron_expression", "output_type"):
                    if field in body:
                        setattr(trigger, field, body[field])
                if "project_id" in body:
                    trigger.project_id = project_id
                if "is_enabled" in body:
                    trigger.is_enabled = bool(body["is_enabled"])
                if "require_signature" in body:
                    trigger.require_signature = bool(body["require_signature"])
                if "output_config" in body:
                    trigger.set_output_config(body["output_config"] or {})

                raw_fire_key = None
                if body.get("regenerate_fire_key") and trigger.trigger_type == "webhook":
                    raw_fire_key, trigger.fire_key_hash = get_trigger_runner().generate_fire_key()

                signing_secret = None
                if trigger.trigger_type == "webhook" and (
                    body.get("regenerate_signing_secret")
                    # A trigger created before signing existed has no secret, so
                    # turning verification on has to mint one or nothing can pass.
                    or (trigger.require_signature and not trigger.signing_secret)
                ):
                    signing_secret = get_trigger_runner().generate_signing_secret()
                    trigger.signing_secret = signing_secret

                session.commit()
                session.refresh(trigger)
                get_trigger_runner().sync_cron_jobs()
                result = {"trigger": trigger.to_dict()}
                if raw_fire_key:
                    result["fire_key"] = raw_fire_key
                if signing_secret:
                    result["signing_secret"] = signing_secret
                return result
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                logger.error("update_trigger %s error: %s", trigger_id, e)
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.delete("/dashboard/api/triggers/{trigger_id}", tags=["Dashboard - Triggers"])
        def delete_trigger(
            trigger_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Delete a trigger."""
            from shared.utils.trigger_runner import get_trigger_runner

            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database unavailable")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                trigger = self._workspace_trigger(session, ctx, trigger_id)
                session.delete(trigger)
                session.commit()
                get_trigger_runner().sync_cron_jobs()
                return {"success": True}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/triggers/{trigger_id}/toggle", tags=["Dashboard - Triggers"])
        def toggle_trigger(
            trigger_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Toggle a trigger's is_enabled state."""
            from shared.utils.trigger_runner import get_trigger_runner

            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database unavailable")
            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                trigger = self._workspace_trigger(session, ctx, trigger_id)
                trigger.is_enabled = not trigger.is_enabled
                session.commit()
                session.refresh(trigger)
                get_trigger_runner().sync_cron_jobs()
                return {"trigger": trigger.to_dict()}
            except HTTPException:
                raise
            except Exception as e:
                session.rollback()
                raise HTTPException(status_code=500, detail=str(e))
            finally:
                session.close()

        @self.app.post("/dashboard/api/triggers/{trigger_id}/test-fire", tags=["Dashboard - Triggers"])
        def test_fire_trigger(
            trigger_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Immediately execute a trigger and return the result.

            Accepts an optional JSON body so a prompt using {{ payload }} can be
            tested with a sample body — otherwise the only way to exercise one
            would be to fire the real webhook.
            """
            from shared.utils.trigger_runner import get_trigger_runner
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                self._workspace_trigger(session, ctx, trigger_id)
            finally:
                session.close()
            try:
                payload = json.loads(request_raw)
            except Exception:
                payload = None
            result = get_trigger_runner().execute_trigger(trigger_id, payload)
            if result.get("status") == "error":
                raise HTTPException(status_code=500, detail=result.get("message", "Trigger execution failed"))
            return {"result": result}

        # ------------------------------------------------------------------ #
        # Alert rules                                                         #
        # ------------------------------------------------------------------ #

        @self.app.get("/dashboard/approvals", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_approvals(request: Request, ctx: RequestContext = Depends(get_request_context)):
            from shared.utils import approval_service
            # A member whose agent role decides some requests opens this page, and no other
            if not ctx.is_admin and not self._decides_by_role(ctx):
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/approvals.html", {
                "request": request,
                "page_title": "Approvals",
                "username": ctx.user_id,
                "statuses": list(approval_service.STATUSES),
                "sources": list(approval_service.SOURCES),
                "is_admin": ctx.is_admin,
            })

        @self.app.get("/dashboard/handoffs", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_handoffs(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """The operator inbox: conversations agents handed to a person (server/handoff_routes.py)."""
            from server.workspace_routes import operates_handoffs
            # A member who operates some agent's conversations opens this page, and no other
            if not ctx.is_admin and not operates_handoffs(request):
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/handoffs.html", {
                "request": request,
                "page_title": "Handed over",
                "username": ctx.user_id,
                "is_admin": ctx.is_admin,
            })

        @self.app.get("/dashboard/alerts", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_alerts(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            agents = self._get_all_agent_configs(workspace_id=ctx.workspace_id)
            return self.templates.TemplateResponse(request, "dashboard/alerts.html", {
                "request": request,
                "page_title": "Alerts",
                "username": ctx.user_id,
                "projects": self._get_all_projects(ctx.workspace_id),
                "agents": [{"name": a.get("name", "")} for a in agents],
                "is_admin": True,
            })

        @self.app.get("/dashboard/knowledge", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_knowledge(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """A project's knowledge sources: their state, documents, and a search to try."""
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            from shared.utils import knowledge_store, knowledge_sync
            from shared.utils.knowledge_text import MAX_FILE_BYTES
            return self.templates.TemplateResponse(request, "dashboard/knowledge.html", {
                "request": request,
                "page_title": "Knowledge",
                "username": ctx.user_id,
                "projects": [{"id": p["id"], "name": p["name"]} for p in self._get_all_projects(ctx.workspace_id)],
                "limits": {"file_mb": MAX_FILE_BYTES // (1024 * 1024), "max_pages": knowledge_sync.MAX_PAGES,
                           "default_pages": knowledge_sync.DEFAULT_PAGES,
                           "max_results": knowledge_store.MAX_RESULTS},
                "is_admin": True,
            })

        @self.app.get("/dashboard/skills", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_skills(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            from shared.utils import skills
            from shared.utils.skill_generator import generator_model
            return self.templates.TemplateResponse(request, "dashboard/skills.html", {
                "request": request,
                "page_title": "Skills",
                "username": ctx.user_id,
                "limits": {"skill_md_kb": skills.MAX_SKILL_MD_BYTES // 1024,
                           "file_kb": skills.MAX_FILE_BYTES // 1024,
                           "total_kb": skills.MAX_TOTAL_BYTES // 1024,
                           "files": skills.MAX_FILES,
                           "zip_mb": skills.MAX_ZIP_BYTES // (1024 * 1024)},
                "generator_model": generator_model(),
                "is_admin": True,
            })

        @self.app.get("/dashboard/settings", response_class=HTMLResponse, tags=["Dashboard - Pages"])
        def dashboard_settings(request: Request, ctx: RequestContext = Depends(get_request_context)):
            if not ctx.is_platform_admin:
                return RedirectResponse(url="/dashboard/workroom", status_code=302)
            return self.templates.TemplateResponse(request, "dashboard/settings.html", {
                "request": request,
                "page_title": "Settings",
                "username": ctx.user_id,
                "is_admin": True,
            })

        def _image_model_state() -> Dict[str, Any]:
            from shared.utils.system_settings import IMAGE_MODEL, get_setting
            from shared.utils.tools.image_tools import (
                DEFAULT_IMAGE_MODEL, default_image_model, validate_image_generation_setup)
            effective, source = default_image_model()
            ok, error, details = validate_image_generation_setup()
            return {"stored": get_setting(IMAGE_MODEL) or "",
                    "env": (os.getenv("IMAGE_MODEL") or "").strip(),
                    "builtin": DEFAULT_IMAGE_MODEL,
                    "effective": effective, "source": source,
                    "check": {"ok": ok, "error": error or None,
                              "provider": details.get("provider"),
                              "missing_keys": details.get("missing_keys") or []}}

        @self.app.get("/dashboard/api/settings/image-model", tags=["Dashboard - Settings"])
        def get_image_model_setting(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """The default image model for agents that name none, where it comes from, and whether its key is set."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            return _image_model_state()

        @self.app.put("/dashboard/api/settings/image-model", tags=["Dashboard - Settings"])
        def put_image_model_setting(request: Request, ctx: RequestContext = Depends(get_request_context),
                                          body: Dict[str, Any] = Body(...)):
            """Set the default image model; an empty model falls back to IMAGE_MODEL, then dall-e-3."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.system_settings import IMAGE_MODEL, get_setting, set_setting
            model = body.get("model")
            if model is not None and not isinstance(model, str):
                raise HTTPException(status_code=400, detail="model must be a string")
            model = (model or "").strip()
            if len(model) > 255 or any(c.isspace() for c in model):
                raise HTTPException(status_code=400, detail="model must be a single name of at most 255 characters")
            if model:
                try:
                    import litellm
                    from shared.utils.tools.image_tools import image_model_name
                    litellm.get_llm_provider(image_model_name(model))
                except Exception:
                    raise HTTPException(status_code=400,
                                        detail=f"Unknown model '{model}': write it as provider/model, e.g. gemini/gemini-3.1-flash-lite-image")
            before = get_setting(IMAGE_MODEL) or ""
            if not set_setting(IMAGE_MODEL, model, ctx.user_id):
                raise HTTPException(status_code=500, detail="Could not store the setting")
            try:
                from shared.utils.audit_service import ACTION_CONFIG_CHANGE, log
                log(ctx.user_id, ACTION_CONFIG_CHANGE, "setting", resource_id=IMAGE_MODEL,
                    details={"before": before or None, "after": model or None}, request=request)
            except Exception as e:
                logger.debug("Audit log for image model setting: %s", e)
            return _image_model_state()

        # ── Model prices (cost in US dollars, see shared/utils/model_pricing.py) ──

        def _with_session(work):
            session = self.db_client.get_session() if self.db_client else None
            if session is None:
                raise HTTPException(status_code=503, detail="Database unavailable")
            try:
                return work(session)
            finally:
                session.close()

        def _price_rows(session) -> Dict[str, Any]:
            from shared.utils.model_pricing import model_price_rows
            return {"models": model_price_rows(session)}

        def _reprice(session, model_name: str) -> None:
            from shared.utils.model_pricing import forget_manual_prices, recompute_costs
            forget_manual_prices()
            recompute_costs(session, model_name=model_name, only_missing=False)

        def _audit_price(username: str, request: Request, model_name: str, before, after) -> None:
            try:
                from shared.utils.audit_service import ACTION_CONFIG_CHANGE, log
                log(username, ACTION_CONFIG_CHANGE, "model_price", resource_id=model_name,
                    details={"before": before, "after": after}, request=request)
            except Exception as e:
                logger.debug("Audit log for model price: %s", e)

        @self.app.get("/dashboard/api/settings/model-prices", tags=["Dashboard - Settings"])
        async def get_model_prices(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Every model used or priced by hand: its price per million tokens, where it comes from, and calls without a cost."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            return await run_in_threadpool(_with_session, _price_rows)

        @self.app.put("/dashboard/api/settings/model-prices", tags=["Dashboard - Settings"])
        async def put_model_price(request: Request, ctx: RequestContext = Depends(get_request_context),
                                  body: Dict[str, Any] = Body(...)):
            """Set a model's price by hand, in US dollars per million tokens, and price all its calls with it."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            import math
            model_name = body.get("model_name")
            if not isinstance(model_name, str) or not model_name.strip() or len(model_name.strip()) > 255 \
                    or any(c.isspace() for c in model_name.strip()):
                raise HTTPException(status_code=400, detail="model_name must be a single name of at most 255 characters")
            model_name = model_name.strip()
            prices = {}
            for key in ("input_usd_per_mtok", "output_usd_per_mtok"):
                value = body.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)) \
                        or not math.isfinite(value) or not 0 <= value <= 100000:
                    raise HTTPException(status_code=400, detail=f"{key} must be a number from 0 to 100000")
                prices[key] = float(value)

            def work(session):
                from shared.utils.models import ModelPrice
                row = session.get(ModelPrice, model_name)
                before = ({"input_usd_per_mtok": row.input_usd_per_mtok,
                           "output_usd_per_mtok": row.output_usd_per_mtok} if row else None)
                if row is None:
                    row = ModelPrice(model_name=model_name)
                    session.add(row)
                row.input_usd_per_mtok = prices["input_usd_per_mtok"]
                row.output_usd_per_mtok = prices["output_usd_per_mtok"]
                row.updated_by = ctx.user_id
                session.commit()
                _reprice(session, model_name)
                _audit_price(ctx.user_id, request, model_name, before, prices)
                return _price_rows(session)

            return await run_in_threadpool(_with_session, work)

        @self.app.delete("/dashboard/api/settings/model-prices", tags=["Dashboard - Settings"])
        async def delete_model_price(request: Request, model: str = Query(...),
                                     ctx: RequestContext = Depends(get_request_context)):
            """Remove a manual price: the model's calls are priced from the published lists again, or have no cost."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")

            def work(session):
                from shared.utils.models import ModelPrice
                row = session.get(ModelPrice, model)
                if row is None:
                    raise HTTPException(status_code=404, detail="No manual price for this model")
                before = {"input_usd_per_mtok": row.input_usd_per_mtok,
                          "output_usd_per_mtok": row.output_usd_per_mtok}
                session.delete(row)
                session.commit()
                _reprice(session, model)
                _audit_price(ctx.user_id, request, model, before, None)
                return _price_rows(session)

            return await run_in_threadpool(_with_session, work)

        @self.app.post("/dashboard/api/settings/model-prices/fill-missing", tags=["Dashboard - Settings"])
        async def fill_missing_costs(request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Price the calls logged without a cost whose model has a price now."""
            if not ctx.is_platform_admin:
                raise HTTPException(status_code=403, detail="Forbidden")

            def work(session):
                from shared.utils.model_pricing import recompute_costs
                priced = recompute_costs(session, only_missing=True)
                return {"priced": priced, **_price_rows(session)}

            return await run_in_threadpool(_with_session, work)

        def _validate_alert_rule(body: dict, partial: bool = False) -> dict:
            """Shared validation for create and update. Raises HTTPException on bad input."""
            from shared.utils.alert_service import CONDITION_TYPES, DESTINATION_TYPES, SCOPES, TOKEN_CONDITIONS, TOKEN_SCOPES

            fields = {}
            for key in ("name", "description", "scope", "scope_id", "condition_type",
                        "destination_type", "created_by"):
                if key in body:
                    fields[key] = body.get(key)
            if not partial:
                if not (body.get("name") or "").strip():
                    raise HTTPException(status_code=400, detail="name is required")
                for key in ("scope", "condition_type", "destination_type"):
                    if not body.get(key):
                        raise HTTPException(status_code=400, detail=f"{key} is required")

            scope = body.get("scope")
            if scope is not None and scope not in SCOPES:
                raise HTTPException(status_code=400, detail=f"scope must be one of {list(SCOPES)}")
            condition_type = body.get("condition_type")
            if condition_type is not None and condition_type not in CONDITION_TYPES:
                raise HTTPException(status_code=400,
                                    detail=f"condition_type must be one of {list(CONDITION_TYPES)}")
            destination_type = body.get("destination_type")
            if destination_type is not None and destination_type not in DESTINATION_TYPES:
                raise HTTPException(status_code=400,
                                    detail=f"destination_type must be one of {list(DESTINATION_TYPES)}")
            if scope and scope != 'global' and not (body.get("scope_id") or "").strip():
                raise HTTPException(status_code=400, detail="scope_id is required unless scope is 'global'")

            # guardrail_logs and the error rows are keyed by agent, never by user
            if condition_type == 'guardrail_count' and scope == 'user':
                raise HTTPException(status_code=400,
                                    detail="guardrail_count cannot be scoped to a user")
            # A token is a user's, of the workspace: no agent or project scope
            if condition_type in TOKEN_CONDITIONS and scope is not None and scope not in TOKEN_SCOPES:
                raise HTTPException(status_code=400,
                                    detail=f"{condition_type} covers the whole workspace or one user")

            destination_config = body.get("destination_config")
            if destination_config is not None:
                if destination_type in ('http', 'slack', 'discord') and not (destination_config.get("url") or "").strip():
                    raise HTTPException(status_code=400,
                                        detail=f"destination_config.url is required for {destination_type}")
                if destination_type == 'email' and not (destination_config.get("to") or "").strip():
                    raise HTTPException(status_code=400, detail="destination_config.to is required for email")
                fields["destination_config"] = destination_config
            if body.get("condition_config") is not None:
                config = body.get("condition_config")
                if isinstance(config, dict) and config.get("unit", "tokens") not in ("tokens", "usd"):
                    raise HTTPException(status_code=400, detail="unit must be tokens or usd")
                if isinstance(config, dict) and config.get("unit") == "usd":
                    import math
                    from shared.utils.alert_service import USD_PERIODS
                    if config.get("period", "day") not in USD_PERIODS:
                        raise HTTPException(status_code=400,
                                            detail="A budget in dollars is per day or per month")
                    limit = config.get("usd_limit")
                    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, (int, float))
                                              or not math.isfinite(limit) or limit <= 0):
                        raise HTTPException(status_code=400, detail="usd_limit must be a number of dollars above 0")
                if isinstance(config, dict) and condition_type == 'online_eval_score':
                    pct = config.get("threshold_pct", 70)
                    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 < pct <= 100:
                        raise HTTPException(status_code=400, detail="threshold_pct must be above 0 and at most 100")
                fields["condition_config"] = config
            for key in ("cooldown_seconds",):
                if key in body and body[key] is not None:
                    fields[key] = int(body[key])
            if "is_enabled" in body:
                fields["is_enabled"] = bool(body["is_enabled"])
            return fields

        @self.app.get("/dashboard/api/alert-rules", tags=["Dashboard - Alerts"])
        def list_alert_rules(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            scope: Optional[str] = None,
            condition_type: Optional[str] = None,
        ):
            """List alert rules with optional filters."""
            from shared.utils.alert_service import get_alert_service
            return {"alert_rules": get_alert_service().get_rules(
                scope=scope, condition_type=condition_type, workspace_id=ctx.workspace_id)}

        @self.app.post("/dashboard/api/alert-rules", tags=["Dashboard - Alerts"])
        def create_alert_rule(
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Create an alert rule."""
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.alert_service import get_alert_service
            body = json.loads(request_raw)
            fields = _validate_alert_rule(body)
            self._keep_hidden_values(fields, None)
            fields.setdefault("created_by", ctx.user_id)
            self._require_scope_in_workspace(ctx, fields["scope"], str(fields.get("scope_id") or ""))
            fields["workspace_id"] = ctx.workspace_id
            rule = get_alert_service().create_rule(**fields)
            if not rule:
                raise HTTPException(status_code=500, detail="Failed to create alert rule")
            return {"alert_rule": rule}

        @self.app.put("/dashboard/api/alert-rules/{rule_id}", tags=["Dashboard - Alerts"])
        def update_alert_rule(
            rule_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
            request_raw: bytes = Depends(raw_body)
        ):
            """Update an alert rule."""
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.alert_service import get_alert_service
            body = json.loads(request_raw)
            fields = _validate_alert_rule(body, partial=True)
            service = get_alert_service()
            current = service.get_rule(rule_id, workspace_id=ctx.workspace_id)
            if not current:
                raise HTTPException(status_code=404, detail="Alert rule not found")
            self._require_scope_in_workspace(ctx, fields.get("scope", current["scope"]),
                                             str(fields.get("scope_id", current["scope_id"]) or ""))
            try:
                rule = service.update_rule(rule_id, workspace_id=ctx.workspace_id, **fields)
            except config_secrets.HiddenValue as e:
                raise HTTPException(status_code=400, detail=str(e))
            if not rule:
                raise HTTPException(status_code=404, detail="Alert rule not found")
            return {"alert_rule": rule}

        @self.app.delete("/dashboard/api/alert-rules/{rule_id}", tags=["Dashboard - Alerts"])
        def delete_alert_rule(
            rule_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Delete an alert rule."""
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.alert_service import get_alert_service
            if not get_alert_service().delete_rule(rule_id, workspace_id=ctx.workspace_id):
                raise HTTPException(status_code=404, detail="Alert rule not found")
            return {"deleted": True}

        @self.app.post("/dashboard/api/alert-rules/{rule_id}/test", tags=["Dashboard - Alerts"])
        def test_alert_rule(
            rule_id: int,
            request: Request,
            ctx: RequestContext = Depends(get_request_context),
        ):
            """Measure the rule now and send a test notification.

            Runs with force so a trial cannot consume the rule's real cooldown or
            inflate fire_count.
            """
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")
            from shared.utils.alert_service import get_alert_service
            result = get_alert_service().evaluate_rule(rule_id, force=True,
                                                       workspace_id=ctx.workspace_id)
            if result.get("status") == "not_found":
                raise HTTPException(status_code=404, detail="Alert rule not found")
            if result.get("status") == "error":
                raise HTTPException(status_code=500, detail=result.get("error", "Evaluation failed"))
            return {"result": result}

        # Skills of a workspace (shared/utils/skills.py): owners and admins add them, and
        # see a skill whole (check) before it is saved

        def _skills_db():
            session = self.db_client.get_session() if self.db_client else None
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            return session

        def _skill_body(request_raw: bytes) -> Dict[str, Any]:
            try:
                body = json.loads(request_raw)
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail="The body must be JSON")
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="The body must be an object with skill_md and files")
            return body

        def _own_skill(session: Any, ctx: RequestContext, skill_id: int) -> Any:
            from shared.utils import skills
            row = skills.get_skill(session, ctx.workspace_id, skill_id)
            if not row:
                raise HTTPException(status_code=404, detail="Skill not found")
            return row

        def _require_skill_admin(ctx: RequestContext) -> None:
            if not ctx.is_admin:
                raise HTTPException(status_code=403, detail="Forbidden")

        @self.app.get("/dashboard/api/skills", tags=["Dashboard - Skills"])
        def list_skills(ctx: RequestContext = Depends(get_request_context)):
            """The workspace's skills, without their text."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            session = _skills_db()
            try:
                return {"skills": skills.list_skills(session, ctx.workspace_id)}
            finally:
                session.close()

        @self.app.get("/dashboard/api/skills/catalog", tags=["Dashboard - Skills"])
        def skill_catalog(ctx: RequestContext = Depends(get_request_context)):
            """The skills MATE ships, whole, each marked when the workspace has a skill of
            its name. Saves nothing: the page puts one in the editor to be reviewed."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            from shared.utils.models import Skill
            items = skills.catalog()
            session = _skills_db()
            try:
                names = {name for (name,) in session.query(Skill.name).filter(
                    Skill.workspace_id == ctx.workspace_id)}
            finally:
                session.close()
            return {"skills": [{**item, "in_workspace": item["name"] in names} for item in items]}

        @self.app.get("/dashboard/api/skills/{skill_id}", tags=["Dashboard - Skills"])
        def get_skill(skill_id: int, ctx: RequestContext = Depends(get_request_context)):
            """A skill with its SKILL.md and files."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            session = _skills_db()
            try:
                return {"skill": skills.whole(_own_skill(session, ctx, skill_id))}
            finally:
                session.close()

        @self.app.post("/dashboard/api/skills/check", tags=["Dashboard - Skills"])
        def check_skill(ctx: RequestContext = Depends(get_request_context),
                        request_raw: bytes = Depends(raw_body)):
            """A skill as it would be saved: its fields, errors and notes. Saves nothing."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            body = _skill_body(request_raw)
            return {"check": skills.check(body.get("skill_md"), body.get("files")).as_dict()}

        @self.app.post("/dashboard/api/skills/read-zip", tags=["Dashboard - Skills"])
        def read_skill_zip(ctx: RequestContext = Depends(get_request_context), file: UploadFile = File(...)):
            """A skill's folder from a zip, checked. Saves nothing: the page shows it to be saved."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            data = file.file.read(skills.MAX_ZIP_BYTES + 1)
            try:
                skill_md, files, notes = skills.read_zip(data)
            except skills.SkillError as e:
                raise HTTPException(status_code=400, detail=str(e))
            checked = skills.check(skill_md, files)
            checked.notes = notes + checked.notes
            return {"check": checked.as_dict()}

        @self.app.post("/dashboard/api/skills/generate", tags=["Dashboard - Skills"])
        def generate_skill(ctx: RequestContext = Depends(get_request_context),
                           request_raw: bytes = Depends(raw_body)):
            """A draft skill from what it should do (`request`), written by the generator
            model on the workspace's key, and checked. Saves nothing: the page shows it
            in the editor and the review, and a person saves it."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            from shared.utils.skill_generator import GenerateError, generate
            try:
                body = json.loads(request_raw)
            except (ValueError, TypeError):
                raise HTTPException(status_code=400, detail="The body must be JSON")
            if not isinstance(body, dict) or not isinstance(body.get("request"), str):
                raise HTTPException(status_code=400, detail="Say what the skill should do in request")
            try:
                draft = generate(body["request"], ctx.workspace_id)
            except GenerateError as e:
                raise HTTPException(status_code=400, detail=str(e))
            checked = skills.check(draft["skill_md"], draft["files"])
            checked.notes = ([f"Written by {draft['model']} from your description: check that it does what you "
                              "asked, and nothing else."]
                             + [f"The model gave {path}, which was left out: a generated skill has only "
                                "SKILL.md and references/" for path in draft["left_out"]] + checked.notes)
            return {"check": checked.as_dict(), "model": draft["model"]}

        @self.app.post("/dashboard/api/skills", tags=["Dashboard - Skills"])
        def create_skill(request: Request, ctx: RequestContext = Depends(get_request_context),
                         request_raw: bytes = Depends(raw_body)):
            """Save a new skill of the workspace."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            body = _skill_body(request_raw)
            session = _skills_db()
            try:
                row = skills.create_skill(session, ctx.workspace_id, body.get("skill_md"), body.get("files"),
                                          ctx.user_id)
                result = skills.whole(row)
            except skills.SkillError as e:
                session.rollback()
                raise HTTPException(status_code=400, detail=str(e))
            finally:
                session.close()
            audit_service.log(ctx.user_id, audit_service.ACTION_SKILL_CREATE, audit_service.RESOURCE_SKILL,
                              resource_id=result["id"], request=request, workspace_id=ctx.workspace_id,
                              details={"name": result["name"], "version": 1, "files": sorted(result["files"])})
            return {"skill": result}

        @self.app.put("/dashboard/api/skills/{skill_id}", tags=["Dashboard - Skills"])
        def update_skill(skill_id: int, request: Request, ctx: RequestContext = Depends(get_request_context),
                         request_raw: bytes = Depends(raw_body)):
            """Save a skill's new text: a new version, the earlier ones kept."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            body = _skill_body(request_raw)
            session = _skills_db()
            try:
                row = _own_skill(session, ctx, skill_id)
                before = row.name
                row = skills.update_skill(session, row, body.get("skill_md"), body.get("files"), ctx.user_id)
                result = skills.whole(row)
                using = skills.agents_using(session, ctx.workspace_id, result["name"])
            except skills.SkillError as e:
                session.rollback()
                raise HTTPException(status_code=400, detail=str(e))
            finally:
                session.close()
            details = {"name": result["name"], "version": result["version"], "files": sorted(result["files"])}
            if before != result["name"]:
                details["renamed_from"] = before
            audit_service.log(ctx.user_id, audit_service.ACTION_SKILL_UPDATE, audit_service.RESOURCE_SKILL,
                              resource_id=skill_id, request=request, workspace_id=ctx.workspace_id,
                              details=details)
            # The agents read their skills when they are built
            self._reload_agents(using)
            return {"skill": result, "agents": using}

        @self.app.delete("/dashboard/api/skills/{skill_id}", tags=["Dashboard - Skills"])
        def delete_skill(skill_id: int, request: Request, ctx: RequestContext = Depends(get_request_context)):
            """Delete a skill and its versions."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            session = _skills_db()
            try:
                row = _own_skill(session, ctx, skill_id)
                name, version = row.name, row.version
                using = skills.agents_using(session, ctx.workspace_id, name)
                if using:
                    raise HTTPException(status_code=409, detail=str(skills.in_use_refusal(name, using, "deleted")))
                skills.delete_skill(session, row)
            finally:
                session.close()
            audit_service.log(ctx.user_id, audit_service.ACTION_SKILL_DELETE, audit_service.RESOURCE_SKILL,
                              resource_id=skill_id, request=request, workspace_id=ctx.workspace_id,
                              details={"name": name, "version": version})
            return {"deleted": True}

        @self.app.get("/dashboard/api/skills/{skill_id}/versions", tags=["Dashboard - Skills"])
        def list_skill_versions(skill_id: int, ctx: RequestContext = Depends(get_request_context)):
            """A skill's saves, newest first, each whole."""
            _require_skill_admin(ctx)
            from shared.utils import skills
            session = _skills_db()
            try:
                return {"versions": skills.list_versions(session, _own_skill(session, ctx, skill_id))}
            finally:
                session.close()

        @self.app.post("/triggers/{trigger_id}/fire", tags=["Dashboard - Triggers"])
        def fire_trigger_webhook(trigger_id: int, request: Request, request_raw: bytes = Depends(raw_body)):
            """
            Webhook fire endpoint — authenticate with X-MATE-Trigger-Key header,
            ?key= query param, or standard dashboard bearer/basic auth.

            A trigger may additionally require the body to be signed; see
            docs/user/triggers.md.
            """
            from shared.utils.trigger_runner import get_trigger_runner, TriggerRunner

            if not self.db_client:
                raise HTTPException(status_code=500, detail="Database unavailable")

            # Read the raw body before anything parses it: the signature is over
            # exactly these bytes, and re-serialising parsed JSON would not
            # reproduce them. Starlette caches it, so request.json() still works.
            raw_body = request_raw

            session = self.db_client.get_session()
            if not session:
                raise HTTPException(status_code=500, detail="Database unavailable")
            try:
                trigger_row = session.query(self.AgentTrigger).filter(
                    self.AgentTrigger.id == trigger_id
                ).first()
                fire_key_hash = trigger_row.fire_key_hash if trigger_row else None
                signing_secret = trigger_row.signing_secret if trigger_row else None
                require_signature = bool(trigger_row.require_signature) if trigger_row else False
                is_enabled = bool(trigger_row.is_enabled) if trigger_row else False
            finally:
                session.close()

            # 1. Try fire key auth first (for external callers)
            raw_key = request.headers.get("X-MATE-Trigger-Key")
            if not raw_key:
                raw_key = request.query_params.get("key")
                if raw_key:
                    # Deprecated: a query param lands in access logs, proxy logs
                    # and browser history. Still honoured, but say so.
                    logger.warning(
                        "Trigger %s fired with ?key= — the secret ends up in access "
                        "logs and browser history. Use the X-MATE-Trigger-Key header "
                        "or a signed request instead.", trigger_id
                    )
            authed = False
            if raw_key:
                if fire_key_hash:
                    authed = TriggerRunner.verify_fire_key(raw_key, fire_key_hash)
                if not authed:
                    raise HTTPException(status_code=403, detail="Invalid trigger key")
            else:
                # 2. Fall back to standard dashboard auth (bearer/basic/cookie)
                try:
                    from server.auth import require_dashboard_auth
                    require_dashboard_auth(request)
                    authed = True
                except Exception:
                    raise HTTPException(
                        status_code=403,
                        detail="Authentication required: provide X-MATE-Trigger-Key header or dashboard credentials",
                    )
                # Without the trigger's key, firing it is an admin action like any
                # other trigger change. The route sits outside /dashboard/api, so the
                # admin middleware does not cover it.
                from server.auth import is_admin_user
                if not is_admin_user(request):
                    raise HTTPException(status_code=403, detail="Firing a trigger without its key requires an admin")

            # 3. A bearer secret proves nothing about who composed the body, and
            # since the body reaches the prompt, that matters. When the trigger
            # requires it, a valid fire key on its own is not enough.
            if require_signature:
                signature = (
                    request.headers.get("X-Hub-Signature-256")
                    or request.headers.get("X-MATE-Signature")
                )
                if not signature:
                    raise HTTPException(
                        status_code=401,
                        detail="Signature required: send X-Hub-Signature-256 or X-MATE-Signature",
                    )
                if not TriggerRunner.verify_signature(signing_secret, raw_body, signature):
                    raise HTTPException(status_code=401, detail="Invalid signature")

            # 4. Switching a trigger off must stop its webhook too, not only the
            # cron path. Checked here rather than in execute_trigger so that
            # test-fire from the dashboard still works on a disabled trigger.
            # After authentication, so unauthenticated callers learn nothing.
            if trigger_row and not is_enabled:
                raise HTTPException(status_code=409, detail="Trigger is disabled")

            # The firing system's body reaches the prompt through {{ payload }}.
            # A body that is absent or not JSON is not an error: plenty of
            # webhooks fire with nothing, and those triggers ran before payloads
            # existed and must keep running.
            try:
                payload = json.loads(request_raw)
            except Exception:
                payload = None

            result = get_trigger_runner().execute_trigger(trigger_id, payload)
            if result.get("status") == "error":
                raise HTTPException(status_code=500, detail=result.get("message", "Trigger execution failed"))
            return result


"""
Alert rules: evaluate recorded events against configured thresholds and notify.

Evaluation is periodic rather than inline. The budget alerting this replaces ran
inside the after-model callback and paid a DB query plus a blocking HTTP POST on
every successful response; error and guardrail conditions are window queries that
would be recomputed per request for no benefit. One scheduled pass reads two
tables instead.

The cooldown lives in `alert_rules.last_fired_at` and is claimed with a
conditional UPDATE, so it survives a restart and two processes cannot both
deliver the same alert — the previous implementation used a process-local dict
that did neither.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func

from .config_secrets import HiddenValue, require_config
from .database_client import get_database_client
from .models import DEFAULT_WORKSPACE_ID, AgentConfig, AlertRule, AuditLog, PersonalAccessToken, RateLimitConfig
from .notify import DESTINATION_TYPES, deliver
from .workspaces import rows_of

logger = logging.getLogger(__name__)

CONDITION_TYPES = ('agent_error_count', 'budget_threshold', 'guardrail_count',
                   'model_fallback_count', 'online_eval_score', 'token_expiring', 'token_refused')
# online_eval_score: an average over fewer scored conversations than this says too little
ONLINE_EVAL_MIN_SCORED = 5
# Personal access tokens belong to a user of the workspace, not to an agent or a project
TOKEN_CONDITIONS = ('token_expiring', 'token_refused')
TOKEN_SCOPES = ('global', 'user')
# token_expiring: only a token in use, one used within this many days, is worth a warning
TOKEN_IN_USE_DAYS = 30
# 'global' is the whole workspace of the rule ("Whole workspace" on the Alerts page)
SCOPES = ('user', 'agent', 'project', 'global')


# What update_rule may set; the workspace and the bookkeeping stay as they are
_RULE_FIELDS = {'name', 'description', 'scope', 'scope_id', 'condition_type',
                'destination_type', 'created_by', 'cooldown_seconds', 'is_enabled'}

# Periods a budget in US dollars can have: those Rate Limits sets dollar budgets for
USD_PERIODS = ('day', 'month')

# Budget periods and the granularity at which "already alerted" resets.
_PERIOD_WINDOWS = {
    'hour': timedelta(hours=1),
    'day': timedelta(days=1),
    'month': timedelta(days=30),
}
_PERIOD_KEY_FORMATS = {
    'hour': '%Y-%m-%dT%H',
    'day': '%Y-%m-%d',
    'month': '%Y-%m',
}


def alerts_enabled() -> bool:
    return os.getenv("ALERTS_ENABLED", "false").lower() == "true"


class AlertService:
    """CRUD plus evaluation for alert rules."""

    def __init__(self):
        self.db_client = get_database_client()

    def _get_session(self):
        if not self.db_client or not self.db_client.is_connected():
            return None
        return self.db_client.get_session()

    # ------------------------------------------------------------------ #
    # CRUD                                                                #
    # ------------------------------------------------------------------ #

    def _rule(self, session, rule_id: int, workspace_id: Optional[int]) -> Optional[AlertRule]:
        """The rule, if it is the workspace's; any workspace's for None."""
        query = session.query(AlertRule).filter(AlertRule.id == rule_id)
        if workspace_id is not None:
            query = query.filter(AlertRule.workspace_id == workspace_id)
        return query.first()

    def get_rules(self, scope: Optional[str] = None, condition_type: Optional[str] = None,
                  enabled_only: bool = False,
                  workspace_id: Optional[int] = None) -> List[Dict[str, Any]]:
        session = self._get_session()
        if not session:
            return []
        try:
            query = session.query(AlertRule)
            if workspace_id is not None:
                query = query.filter(AlertRule.workspace_id == workspace_id)
            if scope:
                query = query.filter(AlertRule.scope == scope)
            if condition_type:
                query = query.filter(AlertRule.condition_type == condition_type)
            if enabled_only:
                query = query.filter(AlertRule.is_enabled.is_(True))
            return [r.to_dict() for r in query.order_by(AlertRule.id.desc()).all()]
        except Exception as e:
            logger.error("Failed to list alert rules: %s", e)
            return []
        finally:
            session.close()

    def get_rule(self, rule_id: int, workspace_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        session = self._get_session()
        if not session:
            return None
        try:
            rule = self._rule(session, rule_id, workspace_id)
            return rule.to_dict() if rule else None
        except Exception as e:
            logger.error("Failed to get alert rule %s: %s", rule_id, e)
            return None
        finally:
            session.close()

    def create_rule(self, **kwargs) -> Optional[Dict[str, Any]]:
        session = self._get_session()
        if not session:
            return None
        try:
            condition_config = kwargs.pop('condition_config', None)
            destination_config = kwargs.pop('destination_config', None)
            rule = AlertRule(**kwargs)
            rule.set_condition_config(condition_config or {})
            rule.set_destination_config(destination_config or {})
            session.add(rule)
            session.commit()
            session.refresh(rule)
            return rule.to_dict()
        except Exception as e:
            session.rollback()
            logger.error("Failed to create alert rule: %s", e)
            return None
        finally:
            session.close()

    def update_rule(self, rule_id: int, workspace_id: Optional[int] = None,
                    **kwargs) -> Optional[Dict[str, Any]]:
        session = self._get_session()
        if not session:
            return None
        try:
            rule = self._rule(session, rule_id, workspace_id)
            if not rule:
                return None
            # A masked destination keeps what it hides
            require_config(kwargs, {'destination_config': rule.get_destination_config()})
            condition_config = kwargs.pop('condition_config', None)
            destination_config = kwargs.pop('destination_config', None)
            for key, value in kwargs.items():
                if key in _RULE_FIELDS:
                    setattr(rule, key, value)
            if condition_config is not None:
                rule.set_condition_config(condition_config)
            if destination_config is not None:
                rule.set_destination_config(destination_config)
            session.commit()
            session.refresh(rule)
            return rule.to_dict()
        except HiddenValue:
            session.rollback()
            raise
        except Exception as e:
            session.rollback()
            logger.error("Failed to update alert rule %s: %s", rule_id, e)
            return None
        finally:
            session.close()

    def delete_rule(self, rule_id: int, workspace_id: Optional[int] = None) -> bool:
        session = self._get_session()
        if not session:
            return False
        try:
            rule = self._rule(session, rule_id, workspace_id)
            if not rule:
                return False
            session.delete(rule)
            session.commit()
            return True
        except Exception as e:
            session.rollback()
            logger.error("Failed to delete alert rule %s: %s", rule_id, e)
            return False
        finally:
            session.close()

    # ------------------------------------------------------------------ #
    # Scope resolution                                                     #
    # ------------------------------------------------------------------ #

    def _agent_names_for_scope(self, session, rule: AlertRule) -> Optional[List[str]]:
        """Agent names a rule covers, or None when it is not agent-restricted.

        Neither token_usage_logs nor guardrail_logs carries project_id, so a
        project-scoped rule has to be expanded into its agents.
        """
        if rule.scope == 'agent':
            return [rule.scope_id]
        if rule.scope == 'project':
            try:
                project_id = int(rule.scope_id)
            except (TypeError, ValueError):
                return []
            return [r[0] for r in session.query(AgentConfig.name).filter(
                AgentConfig.project_id == project_id).all()]
        return None

    # ------------------------------------------------------------------ #
    # Conditions                                                           #
    # ------------------------------------------------------------------ #

    def _measure(self, session, rule: AlertRule) -> Optional[Dict[str, Any]]:
        """Return {'value', 'threshold', 'detail'} or None when not measurable."""
        config = rule.get_condition_config()
        if rule.condition_type == 'agent_error_count':
            return self._measure_error_count(rule, config)
        if rule.condition_type == 'guardrail_count':
            return self._measure_guardrail_count(session, rule, config)
        if rule.condition_type == 'budget_threshold':
            return self._measure_budget(session, rule, config)
        if rule.condition_type == 'model_fallback_count':
            return self._measure_fallback_count(session, rule, config)
        if rule.condition_type == 'online_eval_score':
            return self._measure_online_eval_score(session, rule, config)
        if rule.condition_type == 'token_expiring':
            return self._measure_token_expiring(session, rule, config)
        if rule.condition_type == 'token_refused':
            return self._measure_token_refused(session, rule, config)
        logger.warning("Unknown condition_type '%s' on rule %s", rule.condition_type, rule.id)
        return None

    def _measure_error_count(self, rule: AlertRule, config: dict) -> Optional[Dict[str, Any]]:
        from .token_usage_service import get_token_usage_service

        window_minutes = int(config.get('window_minutes', 15))
        threshold = int(config.get('threshold', 5))
        since = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
        kwargs: Dict[str, Any] = {}
        if rule.scope == 'agent':
            kwargs['agent_name'] = rule.scope_id
        elif rule.scope == 'user':
            kwargs['user_id'] = rule.scope_id
        elif rule.scope == 'project':
            try:
                kwargs['project_id'] = int(rule.scope_id)
            except (TypeError, ValueError):
                return None
        value = get_token_usage_service().get_error_count_since(
            since, workspace_id=rule.workspace_id, **kwargs)
        return {'value': value, 'threshold': threshold,
                'detail': {'window_minutes': window_minutes}}

    def _measure_guardrail_count(self, session, rule: AlertRule,
                                 config: dict) -> Optional[Dict[str, Any]]:
        from .guardrail_log_service import get_guardrail_log_service

        window_minutes = int(config.get('window_minutes', 60))
        threshold = int(config.get('threshold', 10))
        since = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
        value = get_guardrail_log_service().count_triggers_since(
            since=since,
            agent_names=self._agent_names_for_scope(session, rule),
            guardrail_type=config.get('guardrail_type') or None,
            action_taken=config.get('action_taken') or None,
            workspace_id=rule.workspace_id,
        )
        return {'value': value, 'threshold': threshold,
                'detail': {'window_minutes': window_minutes}}

    def _measure_fallback_count(self, session, rule: AlertRule,
                                config: dict) -> Optional[Dict[str, Any]]:
        """Count requests answered by an agent's fallback model.

        agent_error_count cannot tell these apart: on ADK the primary's failure is
        an ERROR row like any failed request, and on LangGraph the fallback leaves
        none. Each fallback writes one agent.model_fallback audit entry, with the
        agent in resource_id and the chatting user as actor.
        """
        from .audit_service import ACTION_MODEL_FALLBACK

        window_minutes = int(config.get('window_minutes', 15))
        threshold = int(config.get('threshold', 5))
        since = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
        query = session.query(func.count(AuditLog.id)).filter(
            AuditLog.action == ACTION_MODEL_FALLBACK, AuditLog.timestamp >= since,
            *rows_of(AuditLog, rule.workspace_id))
        if rule.scope == 'user':
            query = query.filter(AuditLog.actor == rule.scope_id)
        else:
            agent_names = self._agent_names_for_scope(session, rule)
            if agent_names is not None:
                if not agent_names:
                    return {'value': 0, 'threshold': threshold,
                            'detail': {'window_minutes': window_minutes}}
                query = query.filter(AuditLog.resource_id.in_(agent_names))
        return {'value': int(query.scalar() or 0), 'threshold': threshold,
                'detail': {'window_minutes': window_minutes}}

    def _measure_online_eval_score(self, session, rule: AlertRule,
                                   config: dict) -> Optional[Dict[str, Any]]:
        """The average online eval score, in percent, of the conversations scored in the
        window. None (not measurable) with fewer than min_scored of them. It fires when
        the average is below the threshold, not at or above it."""
        from .models import OnlineEvalScore

        window_minutes = int(config.get('window_minutes', 1440))
        threshold = float(config.get('threshold_pct', 70))
        min_scored = max(1, int(config.get('min_scored', ONLINE_EVAL_MIN_SCORED)))
        since = datetime.now(timezone.utc) - timedelta(minutes=window_minutes)
        query = session.query(func.avg(OnlineEvalScore.score), func.count(OnlineEvalScore.id)).filter(
            OnlineEvalScore.status == 'scored', OnlineEvalScore.scored_at >= since,
            *rows_of(OnlineEvalScore, rule.workspace_id))
        if rule.scope == 'user':
            query = query.filter(OnlineEvalScore.user_id == rule.scope_id)
        else:
            agent_names = self._agent_names_for_scope(session, rule)
            if agent_names is not None:
                if not agent_names:
                    return None
                query = query.filter(OnlineEvalScore.agent_name.in_(agent_names))
        average, scored = query.one()
        if not scored or scored < min_scored:
            return None
        return {'value': round(float(average) * 100, 1), 'threshold': threshold, 'below': True,
                'detail': {'window_minutes': window_minutes, 'scored': int(scored)}}

    def _tokens(self, session, rule: AlertRule):
        """The personal access tokens a token rule covers: the workspace's, or one user's
        there. None for an agent or project scope, which tokens don't have."""
        if rule.scope not in TOKEN_SCOPES:
            return None
        query = session.query(PersonalAccessToken).filter(
            PersonalAccessToken.workspace_id == rule.workspace_id)
        if rule.scope == 'user':
            query = query.filter(PersonalAccessToken.user_id == rule.scope_id)
        return query

    @staticmethod
    def _describe_token(token: PersonalAccessToken) -> Dict[str, Any]:
        def iso(value):
            return value.isoformat() if value else None
        return {'id': token.id, 'name': token.name, 'prefix': token.token_prefix, 'user_id': token.user_id,
                'expires_at': iso(token.expires_at), 'last_used_at': iso(token.last_used_at),
                'last_refused_at': iso(token.last_refused_at), 'refused_count': token.refused_count or 0}

    def _measure_token_expiring(self, session, rule: AlertRule,
                                config: dict) -> Optional[Dict[str, Any]]:
        """Tokens used within TOKEN_IN_USE_DAYS that expire within `days`, each counted
        once for its expiry: extending a token makes its new expiry count again."""
        query = self._tokens(session, rule)
        if query is None:
            return None
        days = int(config.get('days', 7))
        threshold = int(config.get('threshold', 1))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        tokens = query.filter(PersonalAccessToken.expires_at.isnot(None),
                              PersonalAccessToken.expires_at > now,
                              PersonalAccessToken.expires_at <= now + timedelta(days=days),
                              PersonalAccessToken.last_used_at >= now - timedelta(days=TOKEN_IN_USE_DAYS)
                              ).order_by(PersonalAccessToken.expires_at).all()
        notified = rule.get_last_state().get('notified') or {}
        new = [t for t in tokens if notified.get(str(t.id)) != t.expires_at.isoformat()]
        return {'value': len(new), 'threshold': threshold,
                'detail': {'days': days, 'tokens': [self._describe_token(t) for t in new],
                           'notified': {str(t.id): t.expires_at.isoformat() for t in new}}}

    def _measure_token_refused(self, session, rule: AlertRule,
                               config: dict) -> Optional[Dict[str, Any]]:
        """Expired tokens still sent within the window (server/pat_auth.py records it). A
        token extended since doesn't count."""
        query = self._tokens(session, rule)
        if query is None:
            return None
        window_minutes = int(config.get('window_minutes', 60))
        threshold = int(config.get('threshold', 1))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        tokens = query.filter(PersonalAccessToken.last_refused_at >= now - timedelta(minutes=window_minutes),
                              PersonalAccessToken.expires_at < now
                              ).order_by(PersonalAccessToken.last_refused_at.desc()).all()
        return {'value': len(tokens), 'threshold': threshold,
                'detail': {'window_minutes': window_minutes,
                           'tokens': [self._describe_token(t) for t in tokens]}}

    def _measure_budget(self, session, rule: AlertRule, config: dict) -> Optional[Dict[str, Any]]:
        from .token_usage_service import get_token_usage_service

        period = config.get('period', 'day')
        if period not in _PERIOD_WINDOWS:
            return None
        threshold_pct = int(config.get('threshold_pct', 90))
        if config.get('unit') == 'usd':
            return self._measure_usd_budget(session, rule, config, period, threshold_pct)
        limit = config.get('token_limit')
        if not limit:
            limit = self._limit_from_rate_limit_config(session, rule, period)
        if not limit:
            # A budget rule with no limit anywhere is inert; the API warns at create time
            return None

        since = datetime.now(timezone.utc) - _PERIOD_WINDOWS[period]
        service = get_token_usage_service()
        if rule.scope == 'global':
            used = service.get_workspace_tokens_since(rule.workspace_id or DEFAULT_WORKSPACE_ID, since)
        elif rule.scope == 'user':
            used = service.get_user_tokens_since(rule.scope_id, since, rule.workspace_id)
        elif rule.scope == 'agent':
            used = service.get_agent_tokens_since(rule.scope_id, since)
        elif rule.scope == 'project':
            try:
                used = service.get_project_tokens_since(int(rule.scope_id), since)
            except (TypeError, ValueError):
                return None
        else:
            return None

        pct = int(100 * used / limit) if limit else 0
        return {'value': pct, 'threshold': threshold_pct,
                'detail': {'period': period, 'used': used, 'limit': limit}}

    def _measure_usd_budget(self, session, rule: AlertRule, config: dict, period: str,
                            threshold_pct: int) -> Optional[Dict[str, Any]]:
        """A budget in US dollars: what the scope spent in the period, priced calls only.

        The calls without a price are counted too, so the alert can say the spend
        leaves them out.
        """
        from .token_usage_service import get_token_usage_service

        if period not in USD_PERIODS or rule.scope not in SCOPES:
            return None
        limit = config.get('usd_limit')
        if limit is None:
            limit = self._limit_from_rate_limit_config(session, rule, period, unit='usd')
        try:
            limit = float(limit) if limit is not None else None
        except (TypeError, ValueError):
            return None
        if not limit:
            # No limit anywhere, or 0, of which every cent would be "over 100%"
            return None
        since = datetime.now(timezone.utc) - _PERIOD_WINDOWS[period]
        scope, scope_id = self._budget_scope(rule)
        spend = get_token_usage_service().get_spend_since(scope, scope_id, since,
                                                          workspace_id=rule.workspace_id)
        if spend is None:
            return None
        used, unpriced = spend
        return {'value': int(100 * used / limit), 'threshold': threshold_pct,
                'detail': {'period': period, 'unit': 'usd', 'used': round(used, 2), 'limit': limit,
                           'unpriced_calls': unpriced}}

    def _budget_scope(self, rule: AlertRule) -> tuple:
        """The rate-limit scope a budget rule measures: a global rule's is its workspace."""
        if rule.scope == 'global':
            return 'workspace', str(rule.workspace_id or DEFAULT_WORKSPACE_ID)
        return rule.scope, rule.scope_id

    def _limit_from_rate_limit_config(self, session, rule: AlertRule,
                                      period: str, unit: str = 'tokens'):
        """Fall back to the budget already configured under Rate Limits."""
        if unit == 'usd':
            column = {'day': RateLimitConfig.usd_per_day,
                      'month': RateLimitConfig.usd_per_month}.get(period)
        else:
            column = {'hour': RateLimitConfig.tokens_per_hour,
                      'day': RateLimitConfig.tokens_per_day,
                      'month': RateLimitConfig.tokens_per_month}.get(period)
        if column is None:
            return None
        scope, scope_id = self._budget_scope(rule)
        try:
            row = session.query(column).filter(
                RateLimitConfig.scope == scope,
                RateLimitConfig.scope_id == scope_id,
                RateLimitConfig.workspace_id == rule.workspace_id,
            ).first()
            if not row or not row[0]:
                return None
            return float(row[0]) if unit == 'usd' else int(row[0])
        except Exception as e:
            logger.error("Failed to resolve budget limit for rule %s: %s", rule.id, e)
            return None

    # ------------------------------------------------------------------ #
    # Firing                                                               #
    # ------------------------------------------------------------------ #

    def _period_key(self, period: str) -> str:
        return datetime.now(timezone.utc).strftime(_PERIOD_KEY_FORMATS.get(period, '%Y-%m-%d'))

    def _in_cooldown(self, rule: AlertRule) -> bool:
        if not rule.last_fired_at:
            return False
        last = rule.last_fired_at
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - last < timedelta(seconds=rule.cooldown_seconds or 0)

    def _claim(self, session, rule: AlertRule) -> bool:
        """Take the right to deliver this alert. Returns False if someone else did.

        A conditional UPDATE is both the durable cooldown and the cross-process
        lock: exactly one caller can move last_fired_at out of the cooldown window.
        """
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=rule.cooldown_seconds or 0)
        try:
            updated = session.query(AlertRule).filter(
                AlertRule.id == rule.id,
                (AlertRule.last_fired_at.is_(None)) | (AlertRule.last_fired_at <= cutoff)
            ).update({
                AlertRule.last_fired_at: now,
                AlertRule.fire_count: AlertRule.fire_count + 1,
            }, synchronize_session=False)
            session.commit()
            return updated == 1
        except Exception as e:
            session.rollback()
            logger.error("Failed to claim alert rule %s: %s", rule.id, e)
            return False

    def _build_payload(self, rule: AlertRule, measurement: Dict[str, Any]) -> Dict[str, Any]:
        detail = measurement.get('detail') or {}
        # A global rule has no scope_id; name what it covers instead of "global None"
        subject = 'the whole workspace' if rule.scope == 'global' else f"{rule.scope} {rule.scope_id}"
        if rule.condition_type == 'budget_threshold':
            # Keep the historical event name so webhooks written against the old
            # rate-limit alert keep working after the migration.
            event = 'rate_limit_alert'
            if detail.get('unit') == 'usd':
                message = (f"{subject} has used {measurement['value']}% of its "
                           f"{detail.get('period')} budget "
                           f"(${detail.get('used'):.2f} of ${detail.get('limit'):.2f})")
                if detail.get('unpriced_calls'):
                    message += (f"; {detail['unpriced_calls']} calls without a price "
                                f"are not counted")
            else:
                message = (f"{subject} has used {measurement['value']}% of its "
                           f"{detail.get('period')} token budget "
                           f"({detail.get('used')}/{detail.get('limit')})")
        elif rule.condition_type == 'agent_error_count':
            event = 'agent_error_alert'
            message = (f"{subject} recorded {measurement['value']} errors in "
                       f"the last {detail.get('window_minutes')} minutes")
        elif rule.condition_type in TOKEN_CONDITIONS:
            names = "; ".join(
                f"{t['name']} ({t['prefix']}…, {t['user_id']}, "
                f"{'expires' if rule.condition_type == 'token_expiring' else 'expired'} "
                f"{(t['expires_at'] or '')[:10]})" for t in detail.get('tokens', []))
            if rule.condition_type == 'token_expiring':
                event = 'token_expiring_alert'
                message = (f"{measurement['value']} personal access token(s) in use expire within "
                           f"{detail.get('days')} days: {names}. Extend them in Personal Tokens before "
                           f"the clients using them start failing")
            else:
                event = 'token_refused_alert'
                message = (f"Expired personal access token(s) were sent in the last "
                           f"{detail.get('window_minutes')} minutes: {names}. The clients using them "
                           f"get 401 until the token is extended in Personal Tokens")
        elif rule.condition_type == 'online_eval_score':
            event = 'online_eval_alert'
            message = (f"{subject} averaged {measurement['value']}% on online evals over "
                       f"{detail.get('scored')} conversations in the last {detail.get('window_minutes')} "
                       f"minutes, below {measurement['threshold']}%")
        elif rule.condition_type == 'model_fallback_count':
            event = 'model_fallback_alert'
            message = (f"The fallback model answered for {subject} "
                       f"{measurement['value']} times in the last "
                       f"{detail.get('window_minutes')} minutes; check the primary model's provider")
        else:
            event = 'guardrail_alert'
            message = (f"{subject} triggered guardrails "
                       f"{measurement['value']} times in the last "
                       f"{detail.get('window_minutes')} minutes")
        return {
            'event': event,
            'rule_id': rule.id,
            'rule_name': rule.name,
            'condition_type': rule.condition_type,
            'scope': rule.scope,
            'scope_id': rule.scope_id,
            'value': measurement['value'],
            'threshold': measurement['threshold'],
            'message': message,
            'fired_at': datetime.now(timezone.utc).isoformat(),
            # notified is bookkeeping (_fire), not news
            **{key: value for key, value in detail.items() if key != 'notified'},
        }

    def _deliver(self, rule: AlertRule, payload: Dict[str, Any]) -> tuple:
        label = "MATE alert test" if payload.get('test') else "MATE alert"
        return deliver(rule.destination_type, rule.get_destination_config(),
                       text=f"[{label}] {rule.name}: {payload['message']}",
                       payload=payload, subject=f"[MATE alert] {rule.name}",
                       workspace_id=rule.workspace_id)

    def evaluate_rule(self, rule_id: int, force: bool = False,
                      workspace_id: Optional[int] = None) -> Dict[str, Any]:
        """Evaluate one rule. force=True measures and delivers without touching cooldown.

        The dashboard test button uses force so a trial run cannot consume the
        rule's real cooldown or inflate fire_count.
        """
        session = self._get_session()
        if not session:
            return {'status': 'error', 'error': 'database unavailable'}
        try:
            rule = self._rule(session, rule_id, workspace_id)
            if not rule:
                return {'status': 'not_found', 'error': 'rule not found'}
            measurement = self._measure(session, rule)
            if measurement is None:
                return {'status': 'skipped', 'reason': 'not measurable',
                        'rule_id': rule_id}
            crossed = _crossed(measurement)
            result = {'status': 'ok', 'rule_id': rule_id, 'would_fire': crossed,
                      'value': measurement['value'], 'threshold': measurement['threshold']}
            if not force:
                return {**result, 'fired': False, 'reason': 'evaluate only'}

            payload = self._build_payload(rule, measurement)
            payload['test'] = True
            ok, detail = self._deliver(rule, payload)
            return {**result, 'delivery': {'ok': ok, 'detail': detail}}
        except Exception as e:
            logger.error("Failed to evaluate alert rule %s: %s", rule_id, e)
            return {'status': 'error', 'error': str(e)}
        finally:
            session.close()

    def evaluate_all(self) -> List[Dict[str, Any]]:
        """Evaluate every enabled rule. Never raises — this runs on the scheduler."""
        session = self._get_session()
        if not session:
            return []
        fired: List[Dict[str, Any]] = []
        try:
            rules = session.query(AlertRule).filter(AlertRule.is_enabled.is_(True)).all()
            # A closed or suspended workspace's rules rest with it
            from .workspaces import open_workspace_ids
            open_ids = open_workspace_ids(session)
            for rule in rules:
                if rule.workspace_id not in open_ids:
                    continue
                try:
                    # Cooldown first: a broken agent must not cost one aggregation
                    # query per evaluation pass while it is already alerting.
                    if self._in_cooldown(rule):
                        continue
                    measurement = self._measure(session, rule)
                    if measurement is None or not _crossed(measurement):
                        continue
                    if not self._fire(session, rule, measurement):
                        continue
                    fired.append({'rule_id': rule.id, 'rule_name': rule.name,
                                  'value': measurement['value']})
                except Exception as e:
                    # One broken rule must not stop the rest of the pass
                    logger.error("Alert rule %s failed to evaluate: %s", rule.id, e)
            return fired
        except Exception as e:
            logger.error("Alert evaluation pass failed: %s", e)
            return fired
        finally:
            session.close()

    def _fire(self, session, rule: AlertRule, measurement: Dict[str, Any]) -> bool:
        """Claim, deliver, record. Returns True when this process delivered."""
        state = rule.get_last_state()
        period = (measurement.get('detail') or {}).get('period')
        if rule.condition_type == 'budget_threshold' and period:
            # Thresholds are per period, not per cooldown: crossing 90% today must
            # alert again tomorrow, and must not re-alert every cooldown until then.
            period_key = self._period_key(period)
            if state.get('period_key') != period_key:
                state = {'period_key': period_key, 'fired_thresholds': []}
            if measurement['threshold'] in state.get('fired_thresholds', []):
                return False

        if not self._claim(session, rule):
            return False

        payload = self._build_payload(rule, measurement)
        ok, detail = self._deliver(rule, payload)

        if rule.condition_type == 'budget_threshold' and period:
            state.setdefault('fired_thresholds', []).append(measurement['threshold'])
        if rule.condition_type == 'token_expiring' and ok:
            # Each token once for its expiry; a token past its expiry needs no entry
            now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
            kept = {k: v for k, v in (state.get('notified') or {}).items() if v > now}
            state['notified'] = {**kept, **((measurement.get('detail') or {}).get('notified') or {})}
        state['last_value'] = measurement['value']
        try:
            rule.set_last_state(state)
            rule.last_error = None if ok else detail[:1000]
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error("Failed to record alert result for rule %s: %s", rule.id, e)
        return ok


_alert_service: Optional[AlertService] = None


def _crossed(measurement: Dict[str, Any]) -> bool:
    """Whether a measurement fires: at or above its threshold, or below it for a
    condition that watches for a drop (online_eval_score)."""
    if measurement.get('below'):
        return measurement['value'] < measurement['threshold']
    return measurement['value'] >= measurement['threshold']


def get_alert_service() -> AlertService:
    global _alert_service
    if _alert_service is None:
        _alert_service = AlertService()
    return _alert_service

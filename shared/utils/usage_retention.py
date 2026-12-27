"""
How long the usage log is kept (#672, 3.2): USAGE_RETENTION_DAYS, a number of days. Unset,
everything is kept.

An hourly job deletes older rows of token_usage_logs and agent_responses, the two that the
Usage page reads. Budgets count up to 30 days of the first, and the judge and long-term
memory find ended conversations in the second, so nothing newer than MIN_DAYS is ever deleted.
Ratings stay: people gave them, and Rated answers shows them.
"""

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import func, select

from .database_client import get_database_client
from .models import AgentResponse, TokenUsageLog

logger = logging.getLogger(__name__)

ENV_VAR = "USAGE_RETENTION_DAYS"
MIN_DAYS = 31
PASS_SECONDS = 3600
# Rows deleted in one transaction: runs write to these tables all the time
BATCH = 5000


def days_kept() -> Optional[int]:
    """The days in force, or None when everything is kept. A number that can't be read
    deletes nothing, and one under MIN_DAYS counts as MIN_DAYS."""
    value = (os.getenv("USAGE_RETENTION_DAYS") or "").strip()
    if not value.isdecimal():
        if value:
            logger.error("%s must be a number of days: nothing is deleted", ENV_VAR)
        return None
    return max(int(value), MIN_DAYS) if int(value) else None


def kept_since(now: Optional[datetime] = None) -> Optional[datetime]:
    """The start of the oldest day that is kept whole, in naive UTC as the rows are, or None."""
    days = days_kept()
    if days is None:
        return None
    today = (now or datetime.now(timezone.utc)).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    try:
        return today - timedelta(days=days)
    except OverflowError:
        return None


def _delete_older(model: Any, when: Any, cutoff: datetime) -> int:
    deleted = 0
    while True:
        session = get_database_client().get_session()
        if session is None:
            return deleted
        try:
            oldest = select(model.id).where(when < cutoff).order_by(model.id).limit(BATCH).subquery()
            last = session.execute(select(func.max(oldest.c.id))).scalar()
            if last is None:
                return deleted
            deleted += session.query(model).filter(when < cutoff, model.id <= last).delete(synchronize_session=False)
            session.commit()
        finally:
            session.close()


def run_pass() -> None:
    """The hourly job."""
    cutoff = kept_since()
    if cutoff is None:
        return
    try:
        calls = _delete_older(TokenUsageLog, TokenUsageLog.timestamp, cutoff)
        answers = _delete_older(AgentResponse, AgentResponse.started_at, cutoff)
        if calls or answers:
            logger.info("Usage log: deleted %d calls and %d answers from before %s", calls, answers, cutoff.date())
    except Exception as e:
        logger.error("Usage log: older rows not deleted: %s", e)

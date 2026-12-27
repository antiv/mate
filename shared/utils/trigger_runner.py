"""
TriggerRunner — Background scheduler and executor for AgentTrigger rows.

Uses APScheduler BackgroundScheduler for cron triggers.
Webhook triggers are fired on-demand via the /triggers/{id}/fire route.
file_watch and event_bus triggers are stored in DB but log "not yet implemented".
"""

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import httpx

from .notify import post_json, send_email

logger = logging.getLogger(__name__)

_runner_instance: Optional["TriggerRunner"] = None
_runner_lock = threading.Lock()


def get_trigger_runner() -> "TriggerRunner":
    """Return the process-singleton TriggerRunner."""
    global _runner_instance
    with _runner_lock:
        if _runner_instance is None:
            _runner_instance = TriggerRunner()
    return _runner_instance


# A webhook body is attacker-influenced text heading straight into a prompt, so
# it is bounded before it gets there. The cap is per substituted value: a runaway
# POST costs a truncated placeholder, not an unbounded token bill.
MAX_PAYLOAD_CHARS = 4000

# Stored and loadable, but nothing ever fires them (see _execute_trigger_sync).
# Creating one is therefore always a mistake, so the API refuses it. Existing
# rows keep loading and listing — removing them is the operator's call, not ours.
UNIMPLEMENTED_TRIGGER_TYPES = ("file_watch", "event_bus")


def parse_cron_expression(expr: Optional[str]) -> Any:
    """Return an APScheduler CronTrigger (UTC) for a five-field cron expression.

    Raises ValueError naming the problem, so the API can refuse an expression
    that would otherwise be saved and then never scheduled.
    """
    from apscheduler.triggers.cron import CronTrigger as APSCronTrigger

    expr = (expr or "").strip()
    if not expr:
        raise ValueError("cron_expression is empty")
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron_expression '{expr}' must have 5 fields, not {len(parts)}")
    minute, hour, day, month, day_of_week = parts
    try:
        return APSCronTrigger(
            minute=minute, hour=hour, day=day, month=month,
            day_of_week=day_of_week, timezone="UTC",
        )
    except ValueError as exc:
        raise ValueError(f"cron_expression '{expr}' is invalid: {exc}") from exc


def trigger_config_error(trigger_type: Optional[str], cron_expression: Optional[str],
                         output_type: Optional[str], output_config: Optional[dict]) -> Optional[str]:
    """Say why a trigger saved with this configuration would never run or deliver."""
    if trigger_type == "cron":
        try:
            parse_cron_expression(cron_expression)
        except ValueError as exc:
            return str(exc)
    return output_config_error(output_type, output_config)


def output_config_error(output_type: Optional[str], cfg: Optional[dict]) -> Optional[str]:
    """Say why this output could never be delivered, or None when it can be."""
    cfg = cfg or {}
    if output_type == "http_callback" and not cfg.get("url"):
        return "http_callback output needs a 'url'"
    if output_type == "email":
        if not cfg.get("to"):
            return "email output needs a 'to' address"
        if not os.getenv("SMTP_HOST", ""):
            return "email output needs SMTP_HOST to be set on the server"
    return None


_PAYLOAD_PLACEHOLDER = re.compile(r"\{\{\s*payload(?:\.([A-Za-z0-9_.\-]+))?\s*\}\}")


def _lookup_payload_path(payload: Any, path: str) -> Any:
    """Walk a dotted path through the payload. Missing keys yield None."""
    current = payload
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _stringify(value: Any) -> str:
    """Render a payload value for inclusion in a prompt, bounded in length."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > MAX_PAYLOAD_CHARS:
        text = text[:MAX_PAYLOAD_CHARS] + f"... [truncated at {MAX_PAYLOAD_CHARS} chars]"
    return text


def render_prompt(prompt: str, payload: Any = None) -> str:
    """Substitute {{ payload }} and {{ payload.a.b }} placeholders in a prompt.

    A prompt with no placeholder is returned untouched, so triggers written
    before payloads existed behave exactly as they did. An unresolved path
    renders empty rather than raising: a trigger that fires with a field
    missing should still run, and the agent can see the field is absent.
    """
    if not prompt or payload is None or "{{" not in prompt:
        return prompt

    def replace(match: "re.Match") -> str:
        path = match.group(1)
        value = payload if path is None else _lookup_payload_path(payload, path)
        if path is not None and value is None:
            logger.debug("Trigger payload has no path %r; rendering empty", path)
        return _stringify(value)

    return _PAYLOAD_PLACEHOLDER.sub(replace, prompt)


def generate_webhook_path(name: str) -> str:
    """Generate a unique-enough webhook path slug from a trigger name."""
    slug = re.sub(r'[^a-z0-9-]', '-', name.lower().strip())[:40].strip('-') or 'trigger'
    suffix = secrets.token_hex(4)
    return f"{slug}-{suffix}"


class AgentReply(str):
    """An agent's reply text, carrying the id of the session it was given in."""

    session_id: Optional[str] = None


def collect_reply(host: str, port: Any, payload: Dict[str, Any], timeout: float = 120.0) -> str:
    """
    POST payload to the agent server's /run_sse and return the run's reply: the
    last text produced by the last author, discarding text that preceded a tool
    call. Raises RuntimeError when the server doesn't answer 200.
    """
    from .agent_invoke import ReplyCollector
    collector = ReplyCollector()

    with httpx.Client(timeout=timeout) as client:
        with client.stream(
            "POST", f"http://{host}:{port}/run_sse", json=payload,
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        ) as r:
            if r.status_code != 200:
                raise RuntimeError(f"run_sse returned HTTP {r.status_code}")
            for chunk in r.iter_bytes():
                collector.feed(chunk)

    return collector.reply


def _project_is_open(project_id: Optional[int]) -> bool:
    """True if the project's workspace is open (workspaces.project_is_open). False when
    the database can't say: a trigger doesn't fire on a guess."""
    from shared.utils.database_client import get_database_client
    from shared.utils.workspaces import project_is_open
    session = get_database_client().get_session()
    if not session:
        return False
    try:
        return project_is_open(session, project_id)
    finally:
        session.close()


class TriggerRunner:
    """
    Owns the APScheduler instance and provides:
      - start() / shutdown()        — lifecycle
      - sync_cron_jobs()            — reconcile scheduler jobs with DB state
      - execute_trigger(trigger_id) — run one trigger (webhook fire or test-fire)
      - generate_fire_key()         — create a raw key + its SHA-256 hash
      - verify_fire_key(raw, hash)  — constant-time key verification
      - generate_signing_secret()   — create a webhook body-signing secret
      - verify_signature(...)       — constant-time HMAC check over the raw body
    """

    def __init__(self) -> None:
        self._scheduler = None
        self._scheduler_lock = threading.Lock()
        self._job_ids: set = set()

    # ------------------------------------------------------------------ #
    # Lifecycle                                                            #
    # ------------------------------------------------------------------ #

    def start(self) -> None:
        """Start APScheduler and load cron jobs from DB."""
        try:
            from apscheduler.schedulers.background import BackgroundScheduler
        except ImportError:
            logger.error("apscheduler not installed — install apscheduler>=3.10 to enable cron triggers")
            return

        with self._scheduler_lock:
            if self._scheduler and self._scheduler.running:
                return
            self._scheduler = BackgroundScheduler(
                timezone="UTC",
                job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 60},
            )
            self._scheduler.start()
            logger.info("TriggerRunner: APScheduler started")

        self.sync_cron_jobs()
        self._register_wizard_cleanup()
        self._register_user_cleanup()
        self._register_connected_accounts()
        self._register_usage_retention()
        self._register_alert_evaluation()
        self._register_approval_expiry()
        self._register_handoff_expiry()
        self._register_knowledge_sync()

    def _register_knowledge_sync(self) -> None:
        """Every minute: sync the knowledge sources whose schedule is due
        (knowledge_sync.run_due), one after another."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .knowledge_sync import run_due
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    run_due,
                    trigger=IntervalTrigger(seconds=60),
                    id="knowledge_sync",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered knowledge sync every 60s")
        except Exception as exc:
            logger.warning("Could not register knowledge sync: %s", exc)

    def _register_handoff_expiry(self) -> None:
        """Every minute: give back to their agents the hand-overs no operator took in
        time (handoff.expire_due)."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .handoff import expire_due
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    expire_due,
                    trigger=IntervalTrigger(seconds=60),
                    id="handoff_expiry",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered handoff expiry every 60s")
        except Exception as exc:
            logger.warning("Could not register handoff expiry job: %s", exc)

    def _register_approval_expiry(self) -> None:
        """Every minute: expire the inbox's approval requests that are due, and
        resume each run with a rejection (approval_resume.expire_and_resume)."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .approval_resume import expire_and_resume
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    expire_and_resume,
                    trigger=IntervalTrigger(seconds=60),
                    id="approval_expiry",
                    replace_existing=True,
                )
            logger.info("TriggerRunner: registered approval expiry every 60s")
        except Exception as exc:
            logger.warning("Could not register approval expiry job: %s", exc)

    def _register_alert_evaluation(self) -> None:
        """Register the periodic alert-rule evaluation pass.

        Alerts ride this scheduler rather than evaluating inline in the model
        callbacks, which is what kept the old budget alert on the request path.
        """
        from .alert_service import alerts_enabled
        if not alerts_enabled():
            return
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .alert_service import get_alert_service
            interval = max(10, int(os.getenv("ALERTS_INTERVAL_SECONDS", "60")))
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: get_alert_service().evaluate_all(),
                    trigger=IntervalTrigger(seconds=interval),
                    id="alert_rule_evaluation",
                    replace_existing=True,
                )
            logger.info("TriggerRunner: registered alert evaluation every %ss", interval)
        except Exception as exc:
            logger.warning("Could not register alert evaluation job: %s", exc)

    def register_online_evals(self, read_events) -> None:
        """Register the pass that scores a sample of agents' finished conversations
        (shared/utils/online_evals.py). read_events(session_id, agent_name) gives a
        session's events from either runtime; the dashboard server has it."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .online_evals import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: run_pass(read_events),
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="online_evals",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered online evals every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register online evals: %s", exc)

    def register_memory_extraction(self, read_events) -> None:
        """Register the pass that reads agents' ended conversations for what to remember
        about the person, and deletes the memories that expired
        (shared/utils/memory_extraction.py). read_events as for register_online_evals."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .memory_extraction import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: run_pass(read_events),
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="memory_extraction",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered memory extraction every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register memory extraction: %s", exc)

    def register_handoff_preparation(self, read_events) -> None:
        """Register the pass that tells the team of each new hand-over and writes its
        summary (shared/utils/handoff_prepare.py). read_events(app_name, user_id,
        session_id) gives that one session's events (handoff_prepare.ReadEvents)."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .handoff_prepare import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: run_pass(read_events),
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="handoff_preparation",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered handoff preparation every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register handoff preparation: %s", exc)

    def register_conversation_retention(self, adk_engine, delete) -> None:
        """Register the pass that deletes the conversations kept for as long as their
        agent says (shared/utils/conversation_retention.py). adk_engine() gives an engine
        on ADK's session database; delete(runtime, app_name, user_id, session_id) deletes
        one conversation whole."""
        try:
            from datetime import datetime, timedelta, timezone
            from apscheduler.triggers.interval import IntervalTrigger
            from .conversation_retention import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: run_pass(adk_engine, delete),
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="conversation_retention",
                    # Soon after a start too: a server restarted every hour would never run it
                    next_run_time=datetime.now(timezone.utc) + timedelta(minutes=5),
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered conversation retention every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register conversation retention: %s", exc)

    def register_unstored_deletion(self, delete) -> None:
        """Register the pass that deletes the conversations with `store: false` whose
        request left one behind (shared/utils/unstored_conversations.py). delete as for
        register_conversation_retention."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .unstored_conversations import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    lambda: run_pass(delete),
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="unstored_conversations",
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered deletion of unstored conversations every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register deletion of unstored conversations: %s", exc)

    def _register_connected_accounts(self) -> None:
        """Register the pass that ends the accounts people connected to an agent, once the
        agent, its server or the person is gone (shared/utils/connected_accounts.py)."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .connected_accounts import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    run_pass,
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="connected_accounts",
                    # Soon after a start too: a server restarted every hour would never run it
                    next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered connected accounts every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register connected accounts: %s", exc)

    def _register_usage_retention(self) -> None:
        """Register the pass that deletes usage older than USAGE_RETENTION_DAYS
        (shared/utils/usage_retention.py)."""
        try:
            from apscheduler.triggers.interval import IntervalTrigger
            from .usage_retention import PASS_SECONDS, run_pass
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    run_pass,
                    trigger=IntervalTrigger(seconds=PASS_SECONDS),
                    id="usage_retention",
                    # Soon after a start too: a server restarted every hour would never run it
                    next_run_time=datetime.now(timezone.utc) + timedelta(minutes=3),
                    replace_existing=True,
                    max_instances=1,
                )
            logger.info("TriggerRunner: registered usage retention every %ss", PASS_SECONDS)
        except Exception as exc:
            logger.warning("Could not register usage retention: %s", exc)

    def _register_wizard_cleanup(self) -> None:
        """Register a daily job that removes expired Agent Builder Wizard trial agents."""
        if os.getenv("WIZARD_CLEANUP_ENABLED", "true").lower() not in ("1", "true", "yes"):
            return
        try:
            from apscheduler.triggers.cron import CronTrigger as APSCronTrigger
            from shared.utils.wizard.cleanup import cleanup_expired_trials
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    cleanup_expired_trials,
                    trigger=APSCronTrigger(hour=3, minute=0),  # daily 03:00 UTC
                    id="wizard_trial_cleanup",
                    replace_existing=True,
                )
            logger.info("TriggerRunner: registered daily wizard trial cleanup job")
        except Exception as exc:
            logger.warning("Could not register wizard cleanup job: %s", exc)

    def _register_user_cleanup(self) -> None:
        """Register a daily job that cleans up inactive temporary users."""
        if os.getenv("CLEANUP_USER_ENABLED", "true").lower() not in ("1", "true", "yes"):
            return
        try:
            from apscheduler.triggers.cron import CronTrigger as APSCronTrigger
            from shared.utils.user_cleanup import cleanup_inactive_users
            with self._scheduler_lock:
                if not self._scheduler:
                    return
                self._scheduler.add_job(
                    cleanup_inactive_users,
                    trigger=APSCronTrigger(hour=3, minute=30),  # daily 03:30 UTC
                    id="user_cleanup",
                    replace_existing=True,
                )
            logger.info("TriggerRunner: registered daily temporary user cleanup job")
        except Exception as exc:
            logger.warning("Could not register user cleanup job: %s", exc)

    def shutdown(self) -> None:
        """Stop the APScheduler gracefully."""
        with self._scheduler_lock:
            if self._scheduler and self._scheduler.running:
                self._scheduler.shutdown(wait=False)
                logger.info("TriggerRunner: APScheduler stopped")

    # ------------------------------------------------------------------ #
    # Cron job reconciliation                                              #
    # ------------------------------------------------------------------ #

    def sync_cron_jobs(self) -> None:
        """
        Re-read all enabled cron triggers from DB and reconcile with APScheduler.
        Idempotent — safe to call after any create/update/toggle/delete.
        """
        if not self._scheduler:
            return
        try:
            from shared.utils.database_client import get_database_client
            from shared.utils.models import AgentTrigger
            db = get_database_client()
            session = db.get_session()
            if not session:
                return
            try:
                active = session.query(AgentTrigger).filter(
                    AgentTrigger.trigger_type == 'cron',
                    AgentTrigger.is_enabled.is_(True),
                ).all()
                active_ids = {str(t.id) for t in active}

                for job_id in list(self._job_ids):
                    if job_id not in active_ids:
                        with self._scheduler_lock:
                            job = self._scheduler.get_job(job_id)
                            if job:
                                job.remove()
                        self._job_ids.discard(job_id)

                for trigger in active:
                    self._upsert_cron_job(trigger)
            finally:
                session.close()
        except Exception as exc:
            logger.error("sync_cron_jobs failed: %s", exc)

    def _upsert_cron_job(self, trigger: Any) -> None:
        """Add or reschedule a single APScheduler job for a cron trigger."""
        job_id = str(trigger.id)
        try:
            aps_trigger = parse_cron_expression(trigger.cron_expression)
        except ImportError:
            return
        except ValueError as exc:
            # The API refuses these now; rows saved before that still land here.
            logger.warning("Trigger %s: %s — skipping", trigger.id, exc)
            return

        try:
            with self._scheduler_lock:
                existing = self._scheduler.get_job(job_id)
                if existing:
                    existing.reschedule(trigger=aps_trigger)
                else:
                    self._scheduler.add_job(
                        func=self._run_trigger_by_id,
                        trigger=aps_trigger,
                        id=job_id,
                        args=[trigger.id],
                        name=trigger.name,
                    )
            self._job_ids.add(job_id)
        except Exception as exc:
            logger.error("_upsert_cron_job failed for trigger %s: %s", trigger.id, exc)

    # ------------------------------------------------------------------ #
    # Execution                                                            #
    # ------------------------------------------------------------------ #

    def _run_trigger_by_id(self, trigger_id: int) -> None:
        """APScheduler callback — runs in a background thread."""
        try:
            from shared.utils.database_client import get_database_client
            from shared.utils.models import AgentTrigger
            db = get_database_client()
            session = db.get_session()
            if not session:
                return
            try:
                trigger = session.query(AgentTrigger).filter(
                    AgentTrigger.id == trigger_id
                ).first()
                if not trigger or not trigger.is_enabled:
                    return
                result = self._execute_trigger_sync(trigger)
                trigger.last_fired_at = datetime.now(timezone.utc)
                trigger.set_last_result(result)
                session.commit()
            except Exception as exc:
                logger.error("_run_trigger_by_id %s error: %s", trigger_id, exc)
                session.rollback()
            finally:
                session.close()
        except Exception as exc:
            logger.error("_run_trigger_by_id outer %s error: %s", trigger_id, exc)

    def execute_trigger(self, trigger_id: int, payload: Any = None) -> Dict[str, Any]:
        """
        Execute one trigger immediately (webhook fire or dashboard test-fire).
        Persists last_fired_at and last_result. Returns result dict.

        ``payload`` is the decoded body of the firing request, available to the
        trigger's prompt through {{ payload }} placeholders.
        """
        from shared.utils.database_client import get_database_client
        from shared.utils.models import AgentTrigger
        db = get_database_client()
        session = db.get_session()
        if not session:
            return {"status": "error", "message": "Database unavailable"}
        try:
            trigger = session.query(AgentTrigger).filter(
                AgentTrigger.id == trigger_id
            ).first()
            if not trigger:
                return {"status": "error", "message": "Trigger not found"}
            result = self._execute_trigger_sync(trigger, payload)
            trigger.last_fired_at = datetime.now(timezone.utc)
            trigger.set_last_result(result)
            session.commit()
            return result
        except Exception as exc:
            session.rollback()
            logger.error("execute_trigger %s error: %s", trigger_id, exc)
            return {"status": "error", "message": str(exc)}
        finally:
            session.close()

    def _execute_trigger_sync(self, trigger: Any, payload: Any = None) -> Dict[str, Any]:
        """
        Core execution: invoke ADK agent then route output.
        Returns result dict with status, optional agent_response.

        Cron firings pass no payload; the prompt then renders unchanged.
        """
        if trigger.trigger_type in UNIMPLEMENTED_TRIGGER_TYPES:
            logger.info("Trigger %s type='%s' — not yet implemented", trigger.id, trigger.trigger_type)
            return {"status": "skipped", "message": f"trigger_type '{trigger.trigger_type}' not yet implemented"}
        if not _project_is_open(trigger.project_id):
            logger.info("Trigger %s skipped: its workspace is closed or suspended", trigger.id)
            return {"status": "skipped", "message": "the trigger's workspace is closed or suspended"}

        try:
            prompt = render_prompt(trigger.prompt, payload)
            agent_response = self._invoke_agent(trigger.agent_name, prompt, trigger_id=trigger.id)
        except Exception as exc:
            return {"status": "error", "message": f"Agent invocation failed: {exc}"}

        # A run that paused for approval has not finished: its output goes out
        # when the inbox has decided every request (deliver_after_approval).
        from shared.utils import approval_service
        session_id = getattr(agent_response, "session_id", None)
        waiting = approval_service.pending_in_session(session_id) if session_id else []
        if waiting:
            return {
                "status": "awaiting_approval",
                "message": "The agent is waiting for approval in the inbox.",
                "agent_response": str(agent_response),
                "session_id": session_id,
                "approval_requests": waiting,
            }

        return self._deliver(trigger, str(agent_response))

    def _deliver(self, trigger: Any, agent_response: str) -> Dict[str, Any]:
        """Route a finished run's reply and say how it went."""
        try:
            self._route_output(trigger, agent_response)
        except Exception as exc:
            return {
                "status": "error",
                "message": f"Output routing failed: {exc}",
                "agent_response": agent_response,
            }

        return {"status": "ok", "agent_response": agent_response}

    def deliver_after_approval(self, trigger_id: int, agent_response: str) -> Dict[str, Any]:
        """
        Finish a firing that waited for approval: route the reply the resumed run
        gave, and store the outcome as the trigger's last result.
        """
        from shared.utils.database_client import get_database_client
        from shared.utils.models import AgentTrigger
        db = get_database_client()
        session = db.get_session() if db else None
        if not session:
            return {"status": "error", "message": "Database unavailable"}
        try:
            trigger = session.query(AgentTrigger).filter(AgentTrigger.id == trigger_id).first()
            if not trigger:
                return {"status": "error", "message": "Trigger not found"}
            result = self._deliver(trigger, agent_response)
            result["after_approval"] = True
            trigger.set_last_result(result)
            session.commit()
            return result
        except Exception as exc:
            session.rollback()
            logger.error("deliver_after_approval %s error: %s", trigger_id, exc)
            return {"status": "error", "message": str(exc)}
        finally:
            session.close()

    # ------------------------------------------------------------------ #
    # Agent invocation                                                     #
    # ------------------------------------------------------------------ #

    def _invoke_agent(self, agent_name: str, prompt: str, trigger_id: Optional[int] = None) -> str:
        """
        Invoke an ADK agent synchronously via HTTP.
        Creates a session then streams /run_sse, collecting the last text response.
        Uses synchronous httpx because this runs in APScheduler background threads.

        The session's state names the trigger, so an approval request the run makes
        is recorded with it (approval_service.TRIGGER_STATE_KEY). The reply carries
        the session's id (AgentReply.session_id), where such a request waits.
        """
        from shared.utils.utils import get_adk_config
        cfg = get_adk_config()
        host = cfg["adk_host"]
        port = cfg["adk_port"]
        user_id = "trigger_runner"

        session_url = f"http://{host}:{port}/apps/{agent_name}/users/{user_id}/sessions"
        with httpx.Client(timeout=30.0) as client:
            from shared.utils.approval_service import TRIGGER_STATE_KEY
            state = {TRIGGER_STATE_KEY: trigger_id} if trigger_id is not None else {}
            resp = client.post(session_url, json={"state": state} if state else {})
            if resp.status_code != 200:
                raise RuntimeError(f"Session creation failed: HTTP {resp.status_code}")
            session_id = resp.json().get("id", "")

        reply = AgentReply(collect_reply(host, port, {
            "app_name": agent_name,
            "user_id": user_id,
            "session_id": session_id,
            "new_message": {"role": "user", "parts": [{"text": prompt}]},
            "streaming": True,
        }))
        reply.session_id = session_id
        return reply

    # ------------------------------------------------------------------ #
    # Output routing                                                       #
    # ------------------------------------------------------------------ #

    def _route_output(self, trigger: Any, agent_response: str) -> None:
        """Dispatch agent_response to the configured output destination."""
        output_type = trigger.output_type
        cfg = trigger.get_output_config()
        if output_type == "memory_block":
            self._output_memory_block(trigger, cfg, agent_response)
        elif output_type == "http_callback":
            self._output_http_callback(cfg, agent_response, trigger.project_id, trigger.agent_name)
        elif output_type == "email":
            self._output_email(cfg, agent_response, trigger.project_id, trigger.agent_name)
        else:
            logger.warning("Unknown output_type '%s' for trigger %s", output_type, trigger.id)

    def _output_memory_block(self, trigger: Any, cfg: dict, text: str) -> None:
        """Write agent response to a memory block (create if not exists)."""
        from shared.utils.database_client import get_database_client
        from shared.utils.memory_blocks_service import MemoryBlocksService
        label = cfg.get("label") or f"trigger_{trigger.id}_output"
        description = cfg.get("description") or f"Auto-updated by trigger '{trigger.name}'"
        svc = MemoryBlocksService(get_database_client())
        changed_by = f"trigger:{trigger.id}"
        result = svc.modify_block(trigger.project_id, label, value=text, description=description,
                                  changed_by=changed_by)
        if result.get("error_code") == "not_found":
            result = svc.create_block(trigger.project_id, label, value=text, description=description,
                                      changed_by=changed_by)
        # A read-only block or one whose limit the answer exceeds refuses the write;
        # raising records the run as an error instead of a silent success.
        if result.get("status") != "success":
            raise RuntimeError(f"memory_block output failed: {result.get('error_message')}")

    def _output_http_callback(self, cfg: dict, text: str, project_id: Optional[int] = None,
                              agent_name: Optional[str] = None) -> None:
        """POST agent response as JSON to a configured URL.

        Raises on delivery failure: _execute_trigger_sync records the trigger result
        from the exception, so swallowing it here would make failures invisible.
        """
        error = output_config_error("http_callback", cfg)
        if error:
            raise RuntimeError(error)
        url = cfg["url"]
        from shared.utils.outbound import outbound_refusal
        # The workspace of the trigger's project, else of its agent
        refusal = (outbound_refusal(url, project_id=project_id, agent_name=agent_name)
                   if project_id is not None or agent_name else None)
        if refusal:
            raise RuntimeError(f"http_callback refused: {refusal}")
        ok, detail = post_json(
            url,
            payload={"response": text, "source": "mate_trigger"},
            headers=cfg.get("headers") or {},
            timeout=float(cfg.get("timeout", 30)),
        )
        if not ok:
            raise RuntimeError(f"http_callback delivery failed: {detail}")

    def _output_email(self, cfg: dict, text: str, project_id: Optional[int] = None,
                      agent_name: Optional[str] = None) -> None:
        """Send agent response via SMTP. Raises on delivery failure (see above), and
        when the trigger's workspace may not send email: the SMTP account is the
        installation's."""
        error = output_config_error("email", cfg)
        if error:
            raise RuntimeError(error)
        from shared.utils.platform_only import FEATURE_EMAIL, may_use
        if (project_id is not None or agent_name) and not may_use(FEATURE_EMAIL, agent_name, project_id):
            raise RuntimeError("email output refused: a platform administrator hasn't enabled "
                               "email for the trigger's workspace")
        to_addr = cfg["to"]
        ok, detail = send_email(to_addr, cfg.get("subject", "MATE Trigger Result"), text)
        if not ok:
            raise RuntimeError(f"email delivery failed: {detail}")

    # ------------------------------------------------------------------ #
    # Fire key helpers                                                     #
    # ------------------------------------------------------------------ #

    @staticmethod
    def generate_fire_key() -> Tuple[str, str]:
        """Return (raw_key, hashed_key). Store hash in DB; give raw_key to caller once."""
        raw = secrets.token_urlsafe(32)
        hashed = hashlib.sha256(raw.encode()).hexdigest()
        return raw, hashed

    @staticmethod
    def verify_fire_key(raw: str, stored_hash: str) -> bool:
        """Constant-time comparison of a raw fire key against its stored SHA-256 hash."""
        return secrets.compare_digest(
            hashlib.sha256(raw.encode()).hexdigest(),
            stored_hash,
        )

    # ------------------------------------------------------------------ #
    # Body signature helpers                                              #
    # ------------------------------------------------------------------ #

    @staticmethod
    def generate_signing_secret() -> str:
        """Return a webhook signing secret. Encrypted at rest with MATE_SECRET_KEY — see the model."""
        return f"whsec_{secrets.token_urlsafe(32)}"

    @staticmethod
    def verify_signature(secret: str, raw_body: bytes, signature: str) -> bool:
        """Constant-time HMAC-SHA256 check of a signature over the raw request body.

        Accepts both shapes real senders use: `sha256=<hex>` as GitHub and GitLab
        send in X-Hub-Signature-256, and a bare hex digest for MATE's own
        X-MATE-Signature. Mirrors the Slack verifier in server/slack_routes.py,
        minus the timestamp window — replay protection is a separate concern.
        """
        if not secret or not signature:
            return False
        candidate = signature.strip()
        if candidate.lower().startswith("sha256="):
            candidate = candidate[len("sha256="):]
        computed = hmac.new(
            secret.encode("utf-8"), raw_body or b"", hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(computed, candidate.lower())

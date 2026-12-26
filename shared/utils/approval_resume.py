"""
Resuming a run after the inbox decided its approval request.

The auth server sends the answer to the agent server on the session the request
was recorded in, the same way the trigger runner sends a prompt: a function
response named adk_request_confirmation, with the request's confirmation call id
and {confirmed}. Both runtimes take it as the chat's answer would be taken
(documents/design/approvals-inbox.md, "Resuming the run").

A request an A2A run made names the task that run serves (a2a_task_id). Its answer
goes to that task instead, as message/send on the agent server's /a2a/<app>, so the
task leaves input-required and its caller finds the reply with tasks/get. A task the
agent server no longer has (it restarted, or the task ended) is answered with a
JSON-RPC error; the run is then resumed over /run_sse, as any other.

A run that had a signed-in person has them again when it is resumed (person_stamp.py), and
no other: the call they were asked about may be one in an account they connected.

Resuming runs in a thread, so a slow agent doesn't hold up the click; the row says
"resuming" until it finishes. Then:

- a trigger's run, when nothing in its session is pending or still being resumed,
  has its reply routed through the trigger's output
  (TriggerRunner.deliver_after_approval). Storing the outcome and that check happen
  under one lock, so of two resumes of one session finishing together, only the
  last routes the output;
- the reply to a person on a chat platform is posted to their conversation
  (channels.post_answer), and what the platform refused is noted on the request
  (delivery_error). Each request's reply is posted, as each is an answer in the chat;
- any other run's reply stays in its session.
"""

import logging
import threading
import uuid
from typing import Any, Dict, List, Optional

import httpx

from . import approval_service
from .person_stamp import Person, make, stamp

logger = logging.getLogger(__name__)

# Resumes run in threads of this process (the decide route, the expiry job)
_FINISH_LOCK = threading.Lock()


def answer_message(confirmation_call_id: str, confirmed: bool) -> Dict[str, Any]:
    """The new_message that answers a confirmation call."""
    return {"role": "user", "parts": [{"function_response": {
        "id": confirmation_call_id,
        "name": approval_service.CONFIRMATION_CALL_NAME,
        "response": {"confirmed": bool(confirmed)},
    }}]}


def a2a_answer(request: Dict[str, Any], confirmed: bool) -> Dict[str, Any]:
    """The message/send request that answers the confirmation call of an A2A task."""
    return {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "message/send", "params": {
        "configuration": {"blocking": True},
        "message": {
            "role": "user", "kind": "message", "messageId": str(uuid.uuid4()),
            "taskId": request["a2a_task_id"], "contextId": request["session_id"],
            "parts": [{"kind": "data", "metadata": {"adk_type": "function_response"}, "data": {
                "id": request["confirmation_call_id"],
                "name": approval_service.CONFIRMATION_CALL_NAME,
                "response": {"confirmed": bool(confirmed)},
            }}],
        }}}


def _task_reply(task: Dict[str, Any]) -> str:
    """The text of the task's last artifact, or of its status message."""
    for parts in ([(a or {}).get("parts") for a in reversed(task.get("artifacts") or [])]
                  + [((task.get("status") or {}).get("message") or {}).get("parts")]):
        text = "".join(p["text"] for p in parts or () if isinstance(p, dict) and isinstance(p.get("text"), str))
        if text:
            return text
    return ""


# A task that ended so did not do what the decision asked
_A2A_FAILED = ("failed", "canceled", "rejected")


def _resume_a2a(host: str, port: Any, request: Dict[str, Any], confirmed: bool) -> Optional[str]:
    """Answer the A2A task the request was made in; returns the reply, or None when
    the agent server has no such task to resume."""
    from .a2a_routes import A2A_USER_HEADER
    # The user the run ran as (a2a_routes.CallerAsA2AUser). An admin's request came
    # without one, and ADK named the user after the context: so does this answer, or
    # the task, kept for a caller without a name, is not found
    headers = ({} if request["user_id"] == f"A2A_USER_{request['session_id']}"
               else {A2A_USER_HEADER: request["user_id"]})
    with httpx.Client(timeout=300.0) as client:
        r = client.post(f"http://{host}:{port}/a2a/{request['app_name']}",
                        json=a2a_answer(request, confirmed), headers=headers)
    if r.status_code != 200:
        raise RuntimeError(f"/a2a/ returned HTTP {r.status_code}")
    body = r.json()
    if body.get("error"):
        logger.info("A2A task of approval request %s not resumed (%s); resuming its session",
                    request["id"], body["error"].get("message"))
        return None
    task = body.get("result") or {}
    state = (task.get("status") or {}).get("state")
    if state in _A2A_FAILED:
        raise RuntimeError(f"the A2A task ended {state}: {_task_reply(task)}")
    return _task_reply(task)


def resume(request: Dict[str, Any], confirmed: bool) -> Dict[str, Any]:
    """
    Send the decision to the paused run and wait for it to finish; returns
    {"status", "reply"}. Never raises: a failure is stored on the row.
    """
    from .trigger_runner import collect_reply, get_trigger_runner
    from .utils import get_adk_config
    try:
        cfg = get_adk_config()
        reply = None
        if request.get("a2a_task_id"):
            reply = _resume_a2a(cfg["adk_host"], cfg["adk_port"], request, confirmed)
        if reply is None:
            payload = {
                "app_name": request["app_name"],
                "user_id": request["user_id"],
                "session_id": request["session_id"],
                "new_message": answer_message(request["confirmation_call_id"], confirmed),
                "streaming": True,
            }
            if request.get("person_base") is not None:
                person = Person(request["user_id"], request["app_name"], request["person_base"] or None)
                stamp(payload, make(person, request["session_id"]))
            reply = collect_reply(cfg["adk_host"], cfg["adk_port"], payload, timeout=300.0)
    except Exception as e:
        logger.warning("Resuming the run of approval request %s failed: %s", request["id"], e)
        approval_service.finish_resume(request["id"], approval_service.RESUME_ERROR, str(e))
        return {"status": approval_service.RESUME_ERROR, "reply": None}

    with _FINISH_LOCK:
        approval_service.finish_resume(request["id"], approval_service.RESUME_OK, reply)
        deliver = (request.get("source") == "trigger" and bool(request.get("trigger_id"))
                   and not approval_service.waiting_in_session(request["session_id"]))
    if deliver:
        get_trigger_runner().deliver_after_approval(request["trigger_id"], reply)
    elif reply:
        from . import channels
        posted, why = channels.post_answer(request, reply)
        if not posted and why:
            approval_service.note_undelivered(request["id"], why)
    return {"status": approval_service.RESUME_OK, "reply": reply}


def resume_in_background(request: Dict[str, Any], confirmed: bool) -> threading.Thread:
    """resume() in a daemon thread."""
    thread = threading.Thread(target=resume, args=(request, confirmed), daemon=True,
                              name=f"approval-resume-{request['id']}")
    thread.start()
    return thread


def expire_and_resume() -> List[int]:
    """
    The periodic job: expire what is due and resume each run with a rejection, each
    in a thread of its own, so a slow agent doesn't hold up the next pass.
    """
    expired = approval_service.expire_due()
    for request in expired:
        resume_in_background(request, confirmed=False)
    return [r["id"] for r in expired]

"""
Widget routes for embeddable chat on customer websites.

Provides:
- Widget API key authentication middleware
- Chat proxy endpoint (SSE streaming to ADK /run_sse)
- Widget config / session management
- Admin endpoints for agent, memory blocks, and file management (scoped by widget key)
- Dashboard endpoints for widget key CRUD
"""

import asyncio
import json
import logging
import os
import secrets
import tempfile
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, File, Form, UploadFile, Query
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from shared.utils.database_client import get_database_client
from shared.utils.model_groups import answering_model, save_refusal
from shared.utils.models import WidgetApiKey, AgentConfig, Project
from shared.utils.utils import ModelContext
from shared.utils.ai_disclosure import DEFAULT_DISCLOSURE, resolve_disclosure
from server.csp import set_csp_header, widget_frame_ancestors
from server.request_context import RequestContext, get_api_request_context
from shared.utils.workspaces import (
    agent_in_project_workspace, in_projects_of, missing_from, project_is_open,
)

logger = logging.getLogger(__name__)

# Reject origins that do not match a key's allowlist. Off by default so operators
# can see what would be rejected (logged) before enforcing.
ORIGIN_STRICT = os.getenv("WIDGET_ORIGIN_STRICT", "false").lower() in ("true", "1", "yes")
# Transitional: let the public api_key still authorise the /widget/api admin routes.
LEGACY_ADMIN_KEY = os.getenv("WIDGET_LEGACY_ADMIN_KEY", "false").lower() in ("true", "1", "yes")
# Agent server response headers that describe its body or connection, not the
# body the chat route sends: that one gains the session event and httpx has
# already decoded any content-encoding.
_UPSTREAM_ONLY_HEADERS = {"content-length", "content-encoding", "transfer-encoding", "connection", "keep-alive"}

router = APIRouter(prefix="/widget", tags=["Widget"])
admin_api_router = APIRouter(prefix="/widget/api", tags=["Widget - Admin API"])
dashboard_widget_router = APIRouter(prefix="/dashboard/api", tags=["Dashboard - Widget Keys"])

project_root = Path(__file__).parent.parent
templates = Jinja2Templates(directory=str(project_root / "templates"))

ADK_HOST: str = "localhost"
ADK_PORT: int = 8001

# BCP-47 short code → display name used in context injection prefix
_LANG_NAMES: dict = {
    "en": "English", "sr": "Serbian", "hr": "Croatian", "bs": "Bosnian",
    "de": "German", "fr": "French", "es": "Spanish", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "pl": "Polish", "ru": "Russian",
    "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "ar": "Arabic",
    "he": "Hebrew", "fa": "Persian", "tr": "Turkish", "sv": "Swedish",
    "no": "Norwegian", "da": "Danish", "fi": "Finnish", "cs": "Czech",
    "sk": "Slovak", "hu": "Hungarian", "ro": "Romanian", "uk": "Ukrainian",
}


import base64
from server.request_body import raw_body

# Each PDF of a message may take pdf_text.TIMEOUT_SECONDS
MAX_PDFS_PER_MESSAGE = 5


def extract_text_from_pdf_base64(base64_data: str) -> str:
    from shared.utils import pdf_text
    try:
        if len(base64_data) > pdf_text.MAX_BYTES * 4 // 3 + 4:
            raise pdf_text.PdfError(f"the file is larger than {pdf_text.MAX_BYTES // (1024 * 1024)} MB")
        return pdf_text.pdf_text(base64.b64decode(base64_data))
    except Exception as e:
        return f"[Error extracting text from PDF: {str(e)}]"

def extract_text_from_text_base64(base64_data: str) -> str:
    try:
        text_bytes = base64.b64decode(base64_data)
        return text_bytes.decode("utf-8", errors="ignore").strip()
    except Exception as e:
        return f"[Error decoding text file: {str(e)}]"

def _build_context_prefix(cfg: dict, page_context: Optional[dict], lang: str) -> str:
    """Build the bracketed prefix prepended to the visitor's message.

    The language line is always included: agents must answer in the visitor's language,
    and on a multilingual page the first message (often just a button click) rarely
    reveals it. The page URL/title stay behind the ``context_injection`` opt-in.
    """
    prefix_lines = []
    if cfg.get("context_injection") and isinstance(page_context, dict):
        ctx_url = str(page_context.get("url", ""))[:500]
        ctx_title = str(page_context.get("title", ""))[:200]
        if ctx_url or ctx_title:
            prefix_lines.append(f'[Page context: user is visiting "{ctx_title}" at {ctx_url}]')
    if lang:
        lang_name = _LANG_NAMES.get(lang[:5].lower(), lang)
        prefix_lines.append(f'[User language: {lang_name} ({lang})]')
    return "\n".join(prefix_lines) + "\n\n" if prefix_lines else ""


def model_supports_vision(model_name: str) -> bool:
    """
    Whether an image may be sent to this model.

    Refuses only on positive knowledge that the model is text-only. LiteLLM
    keeps the capability map — fetched from upstream when it is imported, with
    a copy bundled in the package as the offline fallback — so there is no
    hand-kept list here to go stale.

    Anything LiteLLM does not know, or holds no opinion about, is allowed
    through: the provider is the authority on its own models, and a wrong
    refusal here is a hard 400 the caller cannot override. The substring
    allowlist this replaces refused every model it had not been taught, which
    by then included gpt-4-turbo, claude-sonnet-4-5, llama-4 and pixtral.
    """
    if not model_name:
        return True
    try:
        import litellm
        info = litellm.get_model_info(model=model_name)
    except Exception:
        # Unknown to LiteLLM: a custom or self-hosted endpoint. Let it answer
        # for itself rather than guessing from its name.
        return True
    return info.get("supports_vision") is not False


def model_reads_pdf(model_name: str) -> bool:
    """
    Whether a PDF is sent to this model as it is, on either runtime: a Gemini, or a
    model LiteLLM knows to read them. Not on OpenAI and Azure, where ADK uploads the
    file to the provider's storage with the server's own key.
    """
    if "gemini" in model_name.lower():
        return True
    try:
        import litellm
        return (litellm.get_model_info(model=model_name).get("supports_pdf_input") is True
                and litellm.get_llm_provider(model_name)[1] not in ("openai", "azure"))
    except Exception:
        return False


_TEXT_EXTENSIONS = ("txt", "md", "json", "py", "js", "css", "csv", "html", "xml", "yaml", "yml")


# What the model reads of a text file that code can open whole
_KEPT_TEXT_CHARS = 20_000


def prepare_attachments(message_parts: list, model_name: str, kept: Optional[Dict[int, str]] = None) -> list:
    """
    The message's parts ready for the model: images as they are, a PDF as it is
    for Gemini and as its text otherwise, a text file as its text. 400 for any
    other file, and for an image when the model can't take one. Used by the
    widget's chat and the proxied Work Room chat. kept has the names of the files the
    agent's code can open, by the index of their part (server/attached_files.py): the
    model is told the name, reads the start of a long text, and gets an Excel file by
    its name alone. Reading a PDF takes time: call
    it off the event loop.
    """
    pdfs = sum(1 for part in message_parts if isinstance(part, dict) and "inline_data" in part
               and part["inline_data"].get("mime_type") == "application/pdf")
    if pdfs > MAX_PDFS_PER_MESSAGE:
        raise HTTPException(status_code=400, detail=f"At most {MAX_PDFS_PER_MESSAGE} PDF files per message.")
    has_images = False
    processed_parts = []
    for i, part in enumerate(message_parts):
        if not (isinstance(part, dict) and "inline_data" in part):
            processed_parts.append(part)
            continue
        mime_type = part["inline_data"].get("mime_type", "")
        base64_data = part["inline_data"].get("data", "")
        filename = part.get("filename", "file")
        if mime_type.startswith("image/"):
            has_images = True
            processed_parts.append(part)
        elif mime_type == "application/pdf":
            if model_name and "gemini" in model_name.lower():
                # Gemini reads PDFs itself
                processed_parts.append(part)
            else:
                extracted_text = extract_text_from_pdf_base64(base64_data)
                processed_parts.append({"text": f"[Attached PDF file '{filename}']:\n{extracted_text}\n"})
        elif (mime_type.startswith("text/")
              or mime_type in ("application/json", "application/javascript")
              or filename.split(".")[-1].lower() in _TEXT_EXTENSIONS):
            extracted_text = extract_text_from_text_base64(base64_data)
            if kept and i in kept and len(extracted_text) > _KEPT_TEXT_CHARS:
                extracted_text = (f"{extracted_text[:_KEPT_TEXT_CHARS]}\n[Only the first {_KEPT_TEXT_CHARS} of "
                                  f"{len(extracted_text)} characters. Code can read the whole file.]")
            processed_parts.append({"text": f"[Attached file '{filename}']:\n{extracted_text}\n"})
        elif not (kept and i in kept and filename.lower().endswith(".xlsx")):
            also = " An Excel file needs an agent that runs code in the sandbox." if filename.lower().endswith(".xlsx") else ""
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported file type: {filename} ({mime_type or 'unknown'}). Only images, PDFs, and text files are supported.{also}"
            )
        if kept and i in kept:
            processed_parts.append({"text": f"[Attached file '{filename}', for a tool that runs code: files=['{kept[i]}']]\n"})
    if has_images and not model_supports_vision(model_name):
        raise HTTPException(
            status_code=400,
            detail=f"The configured model ({model_name or 'unknown'}) does not support vision/images. Please use a vision-enabled model (e.g. Gemini) or upload text/PDF files instead."
        )
    return processed_parts


def configure_widget_proxy(adk_host: str, adk_port: int) -> None:
    global ADK_HOST, ADK_PORT
    ADK_HOST = adk_host
    ADK_PORT = adk_port


# ---------------------------------------------------------------------------
# Widget API Key authentication
# ---------------------------------------------------------------------------

def _if_open(session: Session, wk: Optional[WidgetApiKey]) -> Optional[WidgetApiKey]:
    """The key, unless its workspace is closed or suspended, or its agent has moved to
    another workspace: then it works as no key."""
    return wk if wk and project_is_open(session, wk.project_id) and agent_in_project_workspace(
        session, wk.agent_name, wk.project_id) else None


def _lookup_widget_key(api_key: str) -> Optional[WidgetApiKey]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        return None
    try:
        return _if_open(session, session.query(WidgetApiKey).filter_by(
            api_key=api_key, is_active=True).first())
    finally:
        session.close()


def _lookup_widget_admin_key(admin_key: str) -> Optional[WidgetApiKey]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        return None
    try:
        return _if_open(session, session.query(WidgetApiKey).filter_by(
            admin_key=admin_key, is_active=True).first())
    finally:
        session.close()


def _lookup_widget_feedback_key(feedback_key: str) -> Optional[WidgetApiKey]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        return None
    try:
        return _if_open(session, session.query(WidgetApiKey).filter_by(
            feedback_key=feedback_key, is_active=True).first())
    finally:
        session.close()


def _extract_api_key(request: Request) -> str:
    key = request.headers.get("X-Widget-Key") or request.query_params.get("key")
    if not key:
        raise HTTPException(status_code=401, detail="Missing widget API key")
    return key


def _origin_host(value: str) -> Optional[tuple]:
    """Return (scheme, host, port) for an origin or referer URL, or None."""
    try:
        parsed = urlparse(value.strip())
    except ValueError:
        return None
    if not parsed.scheme or not parsed.hostname:
        return None
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return (parsed.scheme.lower(), parsed.hostname.lower(), port)


def _origin_matches(origin: str, allowed_entry: str) -> bool:
    """Exact scheme+host+port match, with optional *.domain wildcards.

    Prefix matching would let https://victim.com.evil.com pass an allowlist
    entry of https://victim.com, so hosts are compared as whole labels.
    """
    got = _origin_host(origin)
    if got is None:
        return False

    entry = allowed_entry.strip().rstrip("/")
    if entry.startswith("*."):  # bare wildcard domain, e.g. *.example.com
        suffix = entry[1:].lower()  # ".example.com"
        return got[1] == suffix[1:] or got[1].endswith(suffix)

    want = _origin_host(entry)
    if want is None:
        return False
    if want[1].startswith("*."):
        suffix = want[1][1:]
        host_ok = got[1] == suffix[1:] or got[1].endswith(suffix)
    else:
        host_ok = got[1] == want[1]
    return host_ok and got[0] == want[0] and got[2] == want[2]


def _check_origin(request: Request, widget_key: WidgetApiKey, require_origin: bool = False) -> None:
    allowed = widget_key.get_allowed_origins()
    origin = request.headers.get("origin") or request.headers.get("referer", "")

    # Always allow requests originating from the MATE server itself (e.g. admin panel preview)
    if origin and _origin_matches(origin, str(request.base_url)):
        return

    if allowed is None:
        if require_origin and not origin:
            raise HTTPException(status_code=403, detail="Origin required for this request")
        return

    if not origin:
        if require_origin:
            raise HTTPException(status_code=403, detail="Origin required for this request")
        return

    if any(isinstance(entry, str) and _origin_matches(origin, entry) for entry in allowed):
        return

    if not ORIGIN_STRICT:
        logger.warning(
            "Widget origin %s does not match the allowlist for key id=%s; allowed because "
            "WIDGET_ORIGIN_STRICT is off", origin, widget_key.id,
        )
        return
    raise HTTPException(status_code=403, detail="Origin not allowed for this widget key")


def _agent_model_and_debug(app_name: str) -> Tuple[str, Optional[int], bool]:
    """The agent's model_name ("" when none), project_id and debug_mode. Blocking: call it
    in a thread."""
    try:
        from shared.utils.database_client import get_database_client
        from shared.utils.models import AgentConfig
        session = get_database_client().get_session()
        if not session:
            return "", None, False
        try:
            agent_config = session.query(AgentConfig).filter_by(name=app_name).first()
            if not agent_config:
                return "", None, False
            return (agent_config.model_name or "", agent_config.project_id,
                    bool(getattr(agent_config, "debug_mode", False)))
        finally:
            session.close()
    except Exception:
        return "", None, False


def verify_widget_key(request: Request) -> WidgetApiKey:
    """FastAPI dependency: validate the public widget key and origin."""
    api_key = _extract_api_key(request)
    wk = _lookup_widget_key(api_key)
    if wk is None:
        raise HTTPException(status_code=401, detail="Invalid or inactive widget API key")
    _check_origin(request, wk)
    return wk


def verify_feedback_sender(request: Request) -> tuple:
    """FastAPI dependency for /api/feedback: (widget key, sent by a standalone build).

    A standalone build authenticates with the key's feedback_key in
    X-Widget-Feedback-Key; it is the only sender trusted with the rated question
    and answer. Everyone else uses the public key, as for any widget call.
    """
    feedback_key = request.headers.get("X-Widget-Feedback-Key")
    if feedback_key:
        wk = _lookup_widget_feedback_key(feedback_key)
        if wk is None:
            raise HTTPException(status_code=401, detail="Invalid or inactive widget feedback key")
        return wk, True
    return verify_widget_key(request), False


def verify_widget_admin_key(request: Request) -> WidgetApiKey:
    """FastAPI dependency for widget management routes.

    The public api_key is embedded in customer pages, so it must not authorise
    reading the agent config or changing instruction/model/memory/files. Those
    routes require the separate admin_key.
    """
    key = _extract_api_key(request)
    wk = _lookup_widget_admin_key(key)

    if wk is None and LEGACY_ADMIN_KEY:
        wk = _lookup_widget_key(key)
        if wk is not None:
            logger.warning(
                "Widget admin route accessed with the public key for key id=%s; allowed because "
                "WIDGET_LEGACY_ADMIN_KEY is on", wk.id,
            )

    if wk is None:
        raise HTTPException(status_code=401, detail="Invalid or inactive widget admin key")
    _check_origin(request, wk, require_origin=False)
    return wk


# ---------------------------------------------------------------------------
# Widget public endpoints
# ---------------------------------------------------------------------------

@router.get("/mate-widget.js", include_in_schema=False)
def serve_widget_js() -> FileResponse:
    """Serve the embeddable widget JavaScript."""
    js_path = project_root / "static" / "js" / "widget" / "mate-widget.js"
    if not js_path.exists():
        raise HTTPException(status_code=404, detail="Widget JS not found")
    # no-cache = the browser revalidates on every load (cheap 304 via ETag when
    # unchanged) instead of pinning a stale copy for an hour. The loader carries
    # the panel/button CSS, so a stale copy would keep applying old layout after
    # a deploy. FileResponse adds ETag + Last-Modified for the conditional check.
    return FileResponse(js_path, media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@router.get("/chat", response_class=HTMLResponse, include_in_schema=False)
def widget_chat_page(request: Request, key: str = Query(...)) -> Response:
    """Serve the lightweight chat page (loaded inside an iframe).

    This is where the embedding site is visible: the iframe navigation carries
    the parent page as Referer. Once the page is loaded its own API calls are
    same-origin, so the allowlist can only be enforced here and on
    /widget/public-config, not on /widget/api/chat.
    """
    # The error pages may be framed anywhere, so the embedding site shows the
    # message rather than a frame the browser refused to load.
    wk = _lookup_widget_key(key)
    if wk is None:
        return set_csp_header(HTMLResponse("<h3>Invalid widget key</h3>", status_code=401), "*")
    try:
        _check_origin(request, wk)
    except HTTPException:
        return set_csp_header(HTMLResponse(
            "<h3>This chat widget is not enabled for this site.</h3>", status_code=403
        ), "*")
    widget_cfg = dict(wk.get_widget_config())
    # Set here rather than stored in widget_config: that blob is editable through
    # the widget admin API by whoever embeds the widget, and the disclosure is not
    # theirs to remove. Overwriting on every render makes the agent row the only
    # source of truth.
    widget_cfg["ai_disclosure"] = _agent_disclosure(wk.agent_name)
    response = templates.TemplateResponse(request, "widget/chat.html", {
        "request": request,
        "api_key": key,
        "agent_name": wk.agent_name,
        # A dict, rendered with tojson: the config is written through the widget
        # admin API, and json.dumps leaves "</script>" in it intact.
        "widget_config": widget_cfg,
    })
    # Customer sites frame this page, so it cannot take the dashboard's
    # frame-ancestors 'self'. It allows the sites _check_origin lets through.
    return set_csp_header(response, widget_frame_ancestors(wk.get_allowed_origins(), ORIGIN_STRICT),
                          request)


@router.get("/public-config", include_in_schema=False)
def widget_public_config(request: Request, key: str = Query(...)) -> JSONResponse:
    """Return lightweight appearance config (button_color, theme) without full auth.

    The loader calls this from the embedding page, so the browser sends a
    truthful Origin header — the most reliable allowlist check available for
    the chat surface.
    """
    wk = _lookup_widget_key(key)
    if wk is None:
        raise HTTPException(status_code=401, detail="Invalid widget key")
    _check_origin(request, wk)
    cfg = wk.get_widget_config()
    # The widget loader calls this from the embedding site's origin, so it needs a
    # permissive CORS header of its own now that the app-wide policy is restricted.
    # Safe to open: unauthenticated, uncredentialed, and cosmetic-only.
    return JSONResponse(
        {
            "button_color": cfg.get("button_color", "#2563eb"),
            "theme": cfg.get("theme", "auto"),
            "icon_url": cfg.get("icon_url", ""),
        },
        headers={"Access-Control-Allow-Origin": "*"},
    )


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def widget_admin_page(request: Request, key: str = Query(...)) -> HTMLResponse:
    """Serve the widget admin panel page (requires the admin key, not the public one)."""
    wk = _lookup_widget_admin_key(key)
    if wk is None and LEGACY_ADMIN_KEY:
        wk = _lookup_widget_key(key)
    if wk is None:
        return HTMLResponse("<h3>Invalid widget admin key</h3>", status_code=401)
    # Two distinct keys on this page: admin_key authorises the /widget/api calls,
    # api_key is the public one the embedded preview widget needs.
    return templates.TemplateResponse(request, "widget/admin.html", {
        "request": request,
        "admin_key": wk.admin_key or key,
        "api_key": wk.api_key,
        "agent_name": wk.agent_name,
        "project_id": wk.project_id,
    })


# ---------------------------------------------------------------------------
# Widget Chat API
# ---------------------------------------------------------------------------

@router.post("/api/feedback")
def widget_feedback(request: Request, sender: tuple = Depends(verify_feedback_sender),
                    request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    """Record a visitor's thumbs up/down on one agent response.

    Rating is a visitor action, so it is scoped by the widget's public key. The agent
    and project come from the key rather than the body — a visitor must not be able to
    attribute a rating to someone else's agent.

    A standalone build forwarding its ratings also sends `question` and `answer`,
    since this server cannot read its sessions. They are taken only from a sender
    holding the key's feedback_key: the public key is in every page that embeds the
    widget, and the text reaches Suggest a fix.
    """
    from shared.utils.feedback_service import get_feedback_service

    wk, from_build = sender

    body = json.loads(request_raw)
    session_id = (body.get("session_id") or "").strip()
    message_id = (body.get("message_id") or "").strip()
    rating = (body.get("rating") or "").strip()
    comment = body.get("comment")
    question = body.get("question") if from_build else None
    answer = body.get("answer") if from_build else None

    if not session_id or not message_id:
        raise HTTPException(status_code=400, detail="session_id and message_id are required")
    if rating not in ("up", "down"):
        raise HTTPException(status_code=400, detail="rating must be 'up' or 'down'")

    result = get_feedback_service().submit(
        session_id=session_id, message_id=message_id, rating=rating,
        agent_name=wk.agent_name, project_id=wk.project_id,
        comment=comment if isinstance(comment, str) else None,
        question=question if isinstance(question, str) else None,
        answer=answer if isinstance(answer, str) else None,
    )
    if not result:
        raise HTTPException(status_code=500, detail="Failed to record feedback")
    return {"feedback": {"message_id": result["message_id"], "rating": result["rating"]}}


@router.post("/api/chat")
async def widget_chat(request: Request, wk: WidgetApiKey = Depends(verify_widget_key)) -> StreamingResponse:
    """SSE streaming chat — proxies to ADK /run_sse scoped to the widget's agent."""
    body = await request.json()
    message_text = body.get("message", "")
    user_id = body.get("user_id", "anonymous")
    session_id = body.get("session_id", "")
    new_session = body.get("new_session", False)
    # Accept pre-built parts array (with inline_data for images)
    raw_parts = body.get("parts")
    page_context = body.get("page_context")  # Optional dict: {url, title, description, lang}
    lang = body.get("lang", "") or (page_context or {}).get("lang", "")  # BCP-47 short code e.g. "de"

    scoped_user = f"widget_{wk.id}_{user_id}"
    app_name = (wk.agent_name or "").strip()

    # /memories and /forget: answered here, without the agent (server/channel_commands.py)
    from server import channel_commands
    only_text = all(isinstance(p, dict) and set(p) == {"text"} for p in (body.get("parts") or []))
    command = channel_commands.parse(message_text) if only_text else None
    if command:
        reply = await asyncio.to_thread(_visitor_command, wk, user_id, command, request)
        return StreamingResponse(_command_stream(session_id, app_name, reply),
                                 media_type="text/event-stream")

    # ADK requires a valid session — create one if missing or explicitly requested
    if not session_id or new_session:
        session_id = await _create_adk_session(app_name, scoped_user)

    # Build message parts: use raw_parts if provided, else fall back to text-only
    if raw_parts and isinstance(raw_parts, list):
        message_parts = raw_parts
    else:
        message_parts = [{"text": message_text}]

    # Tool-confirmation responses (HITL approve/reject) must stay a pure
    # function_response message — no context prefix injection
    has_function_response = any(
        isinstance(p, dict) and ("function_response" in p or "functionResponse" in p)
        for p in message_parts
    )

    cfg = wk.get_widget_config()
    if not has_function_response:
        prefix = _build_context_prefix(cfg, page_context, lang)
        if prefix:
            injected = False
            for part in message_parts:
                if "text" in part:
                    part["text"] = prefix + part["text"]
                    injected = True
                    break
            if not injected:
                message_parts.insert(0, {"text": prefix})

    # The agent's model, project and debug_mode, read off the event loop, which serves every other request
    model_name, project_id, debug_mode = await asyncio.to_thread(_agent_model_and_debug, app_name)
    if not model_name:
        model_name = os.getenv("MODEL_NAME", "")

    model_name = await asyncio.to_thread(answering_model, model_name, ModelContext(app_name, project_id))
    from server.attached_files import keep_attached
    agent_server, sent_parts = f"http://{ADK_HOST}:{ADK_PORT}", message_parts
    kept = await keep_attached(sent_parts, agent_server, app_name, scoped_user, session_id)
    message_parts = await asyncio.to_thread(prepare_attachments, message_parts, model_name, kept)

    adk_payload = {
        "app_name": app_name,
        "user_id": scoped_user,
        "session_id": session_id,
        "new_message": {
            "role": "user",
            "parts": message_parts,
        },
        "streaming": True,
    }
    # The visitor, else the IP, on the usage log (shared/utils/end_users.py)
    from server.end_users import end_user_tag
    from shared.utils.end_users import stamp
    visitor = scoped_user if isinstance(user_id, str) and user_id.strip() not in ("", "anonymous") else None
    stamp(adk_payload, await asyncio.to_thread(end_user_tag, request, f"widget_{wk.id}", visitor))
    # And where it came from (shared/utils/response_metrics.py)
    from shared.utils.response_metrics import stamp as stamp_origin
    stamp_origin(adk_payload, "widget")

    target_url = f"http://{ADK_HOST}:{ADK_PORT}/run_sse"
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }

    client = httpx.AsyncClient(timeout=900.0)
    try:
        req = client.build_request("POST", target_url, json=adk_payload, headers=headers)
        r = await client.send(req, stream=True)

        # If ADK still says session not found, try creating + retrying once
        if r.status_code == 404:
            await r.aclose()
            session_id = await _create_adk_session(app_name, scoped_user)
            adk_payload["session_id"] = session_id
            if kept:
                await keep_attached(sent_parts, agent_server, app_name, scoped_user, session_id)
            req = client.build_request("POST", target_url, json=adk_payload, headers=headers)
            r = await client.send(req, stream=True)

        # Prepend a JSON event with the session_id so the client can persist it.
        # An error reply is passed through as it is.
        is_stream = r.is_success
        async def streamer() -> AsyncGenerator[bytes, None]:
            try:
                if is_stream:
                    # Emit session_id and debug_mode as first SSE event so the client stores them
                    import json as _json
                    init_event = _json.dumps({"session_id": session_id, "debug_mode": debug_mode})
                    yield f"data: {init_event}\n\n".encode()
                async for chunk in r.aiter_bytes():
                    yield chunk
            finally:
                await r.aclose()
                await client.aclose()

        return StreamingResponse(
            streamer(),
            status_code=r.status_code,
            headers={k: v for k, v in r.headers.items() if k.lower() not in _UPSTREAM_ONLY_HEADERS},
            media_type=r.headers.get("content-type", "text/event-stream"),
        )
    except httpx.RequestError as e:
        await client.aclose()
        raise HTTPException(status_code=503, detail=f"ADK server unavailable: {e}")


@router.get("/api/approvals")
async def widget_approvals(user_id: str = Query("anonymous"), session_id: str = Query(...),
                           calls: str = Query("", description="Comma-separated confirmation call ids"),
                           wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """What the inbox decided on the cards of a visitor's session, as /api/chat scopes it
    (the key's agent, widget_<key>_<visitor>), and once their runs resumed, the events
    since (shared/utils/approval_chat.py)."""
    from shared.utils.approval_chat import chat_view, parse_calls
    return await chat_view((wk.agent_name or "").strip(), f"widget_{wk.id}_{user_id}", session_id,
                           parse_calls(calls))


@router.get("/api/handoff")
async def widget_handoff(user_id: str = Query("anonymous"), session_id: str = Query(...),
                         since: float = Query(0.0, description="The timestamp of the last event drawn"),
                         wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """While a visitor's conversation is with the team (shared/utils/handoff.py): whether
    it still is, and the operators' answers and the notices since `since`, as /api/chat
    scopes it (the key's agent, widget_<key>_<visitor>)."""
    from shared.utils import handoff
    from shared.utils.approval_chat import _session_events
    app_name, visitor = (wk.agent_name or "").strip(), f"widget_{wk.id}_{user_id}"
    is_open = await asyncio.to_thread(handoff.is_open, app_name, visitor, session_id)
    try:
        events = handoff.for_the_person(await _session_events(app_name, visitor, session_id), since)
    except (httpx.HTTPError, ValueError):
        events = []
    return {"open": is_open, "events": events}


def _visitor_command(wk: WidgetApiKey, user_id: Any, command: tuple, request: Request) -> str:
    """The reply to /memories or /forget for a visitor, as /api/memories answers them.
    Blocking."""
    from server import channel_commands
    found = _visitor_memories(wk, user_id) if isinstance(user_id, str) else None
    if found is None:
        return channel_commands.answer(command, None, "", None, f"widget_{wk.id}")
    workspace_id, agent_name, person = found
    return channel_commands.answer(command, workspace_id, agent_name, person, f"widget_{wk.id}", request)


async def _command_stream(session_id: str, app_name: str, reply: str) -> AsyncGenerator[bytes, None]:
    """The reply as the agent's one event, after the session event the client stores.
    Nothing of it goes into the conversation's history."""
    import json as _json
    if session_id:
        yield f"data: {_json.dumps({'session_id': session_id})}\n\n".encode()
    event = {"author": app_name, "content": {"role": "model", "parts": [{"text": reply}]}}
    yield f"data: {_json.dumps(event)}\n\n".encode()


def _visitor_memories(wk: WidgetApiKey, user_id: str) -> Optional[tuple]:
    """The workspace, agent and tag of a visitor, as /api/chat makes it, or None for an
    anonymous one, whom no agent remembers. Blocking."""
    from shared.utils.end_users import ANONYMOUS
    from shared.utils.person_memory import person_of_user
    if not user_id.strip() or user_id.strip() in ANONYMOUS:
        return None
    db = get_database_client()
    session = db.get_session()
    try:
        project = session.query(Project).filter(Project.id == wk.project_id).first()
        workspace_id = project.workspace_id if project else None
    finally:
        session.close()
    if workspace_id is None:
        return None
    person = person_of_user(f"widget_{wk.id}_{user_id}")
    if not person:
        raise HTTPException(status_code=503, detail="The end-user key is not available")
    return workspace_id, (wk.agent_name or "").strip(), person


@router.get("/api/memories")
def widget_memories(user_id: str = Query(..., max_length=255),
                    wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """What the key's agent remembers about a visitor (#555, 1.4), by the visitor id
    /api/chat takes, the most recently updated first."""
    from server.memory_routes import own_memories
    found = _visitor_memories(wk, user_id)
    if found is None:
        return {"memories": []}
    workspace_id, agent_name, person = found
    return {"memories": own_memories(workspace_id, person, agent_name)}


@router.delete("/api/memories")
def widget_forget(request: Request, user_id: str = Query(..., max_length=255),
                  wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """Deletes what the key's agent remembers about a visitor."""
    from server.memory_routes import forget_own
    found = _visitor_memories(wk, user_id)
    if found is None:
        return {"deleted": 0}
    workspace_id, agent_name, person = found
    return {"deleted": forget_own(f"widget_{wk.id}", workspace_id, person, request, agent_name)}


@router.delete("/api/memories/{memory_id}")
def widget_forget_one(memory_id: int, request: Request, user_id: str = Query(..., max_length=255),
                      wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """Deletes one memory the key's agent has of a visitor. Another's is a 404."""
    from server.memory_routes import forget_own
    found = _visitor_memories(wk, user_id)
    if found is None or not forget_own(f"widget_{wk.id}", found[0], found[2], request, found[1], memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"deleted": 1}


async def _create_adk_session(app_name: str, user_id: str) -> str:
    """Always create a fresh ADK session and return its id."""
    from urllib.parse import quote
    # The visitor id comes from the widget's request: escaped, so ../ in it
    # cannot move the session to another agent or user
    url = (f"http://{ADK_HOST}:{ADK_PORT}/apps/{quote(app_name, safe='')}"
           f"/users/{quote(user_id, safe='')}/sessions")
    async with httpx.AsyncClient(timeout=30.0) as c:
        resp = await c.post(url, json={})
        if resp.status_code == 200:
            return resp.json().get("id", "")
        logger.error("Failed to create ADK session: %s %s", resp.status_code, resp.text)
        raise HTTPException(status_code=502, detail="Failed to create chat session")



def _agent_disclosure(agent_name: str) -> Optional[str]:
    """
    The Art. 50 disclosure for the agent behind a widget key, or None if waived.

    Falls back to the default text if the agent row cannot be read: a widget is a
    public surface, and the failure that leaves people uninformed is worse than
    the one that tells them something true.
    """
    try:
        db = get_database_client()
        session = db.get_session()
        try:
            config = session.query(AgentConfig).filter(
                AgentConfig.name == agent_name).first()
            if config is None:
                return DEFAULT_DISCLOSURE
            return resolve_disclosure(config)
        finally:
            session.close()
    except Exception as exc:
        logger.warning(
            "Could not read the AI disclosure for agent '%s' (%s); showing the "
            "default rather than nothing.", agent_name, exc)
        return DEFAULT_DISCLOSURE


@router.get("/api/config")
def widget_config(wk: WidgetApiKey = Depends(verify_widget_key)) -> Dict[str, Any]:
    """Return widget configuration (agent name, greeting, theme)."""
    cfg = wk.get_widget_config()
    return {
        "agent_name": wk.agent_name,
        "greeting": cfg.get("greeting", ""),
        "theme": cfg.get("theme", "auto"),
        "button_color": cfg.get("button_color", ""),
        "title": cfg.get("title", wk.agent_name),
        # Art. 50 disclosure. Deliberately not part of widget_config, which the
        # embedding site can edit through the widget admin API — the disclosure
        # belongs to the agent and is changed only from the MATE dashboard.
        "ai_disclosure": _agent_disclosure(wk.agent_name),
    }


# ---------------------------------------------------------------------------
# Widget Admin API — widget config (appearance & behaviour)
# ---------------------------------------------------------------------------

_ALLOWED_WIDGET_CONFIG_FIELDS = {
    "title", "greeting", "theme", "button_color",
    "show_attachments", "icon_url", "context_injection",
}


@admin_api_router.get("/widget-config")
def get_widget_config_admin(wk: WidgetApiKey = Depends(verify_widget_admin_key)) -> Dict[str, Any]:
    """Return the full widget_config for this key.

    The public chat widget reads its appearance from /widget/api/config and
    /widget/public-config; this route is for the admin panel and the wizard's
    appearance editor, both of which hold the admin key.
    """
    return {"success": True, "widget_config": wk.get_widget_config()}


@admin_api_router.put("/widget-config")
def update_widget_config(request: Request, wk: WidgetApiKey = Depends(verify_widget_admin_key),
                         request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    """Update allowed widget appearance/behaviour fields."""
    data = json.loads(request_raw)
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        record = session.query(WidgetApiKey).filter_by(id=wk.id).first()
        if not record:
            raise HTTPException(status_code=404, detail="Widget key not found")
        current = record.get_widget_config()
        for field in _ALLOWED_WIDGET_CONFIG_FIELDS:
            if field in data:
                current[field] = data[field]
        record.set_widget_config(current)
        session.commit()
        return {"success": True, "widget_config": record.get_widget_config()}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Widget Admin API — agent settings
# ---------------------------------------------------------------------------

def _widget_agent_view(agent: AgentConfig) -> dict:
    """Only the fields the widget admin UI edits.

    Never return mcp_servers_config / tool_config / guardrail_config here —
    MCP server definitions carry credentials.
    """
    return {
        "id": agent.id,
        "name": agent.name,
        "type": agent.type,
        "model_name": agent.model_name,
        "description": agent.description,
        "instruction": agent.instruction,
        "disabled": agent.disabled,
        "project_id": agent.project_id,
    }


@admin_api_router.get("/agent")
def get_widget_agent(wk: WidgetApiKey = Depends(verify_widget_admin_key)) -> Dict[str, Any]:
    """Get the agent config scoped to this widget key."""
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        agent = session.query(AgentConfig).filter_by(
            name=wk.agent_name, project_id=wk.project_id
        ).first()
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        return {"success": True, "agent": _widget_agent_view(agent)}
    finally:
        session.close()


@admin_api_router.put("/agent")
def update_widget_agent(request: Request, wk: WidgetApiKey = Depends(verify_widget_admin_key),
                        request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    """Update limited agent fields (instruction, model_name, description)."""
    data = json.loads(request_raw)
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        agent = session.query(AgentConfig).filter_by(
            name=wk.agent_name, project_id=wk.project_id
        ).first()
        if not agent:
            raise HTTPException(status_code=404, detail="Agent not found")
        refusal = save_refusal(session, data, agent.to_dict()) if "model_name" in data else None
        if refusal:
            raise HTTPException(status_code=400, detail=refusal)
        changed = {}
        for field in ("instruction", "model_name", "description"):
            if field in data:
                setattr(agent, field, data[field])
                changed[field] = data[field]
        session.commit()

        if changed:
            # Recorded like a dashboard edit: a version to roll back to, and an
            # audit entry naming the widget key that made it
            actor = f"widget_admin:{wk.id}"
            try:
                from sqlalchemy import func
                from shared.utils.dashboard.dashboard_server import DashboardServer
                from shared.utils.models import AgentConfigVersion
                last = session.query(func.max(AgentConfigVersion.version_number)).filter(
                    AgentConfigVersion.agent_config_id == agent.id).scalar() or 0
                version = AgentConfigVersion(
                    agent_config_id=agent.id, version_number=last + 1,
                    changed_by=actor, change_type="update")
                version.set_snapshot(DashboardServer._build_config_snapshot(agent))
                session.add(version)
                session.commit()
            except Exception:
                session.rollback()
                logger.exception("Could not version the agent change from widget key id=%s", wk.id)
            try:
                from shared.utils.audit_service import log, ACTION_AGENT_UPDATE, RESOURCE_AGENT
                log(actor, ACTION_AGENT_UPDATE, RESOURCE_AGENT, resource_id=agent.name,
                    details={"fields": sorted(changed)}, request=request)
            except Exception as e:
                logger.debug("Audit log widget agent update: %s", e)
        return {"success": True, "agent": _widget_agent_view(agent)}
    except HTTPException:
        session.rollback()
        raise
    except Exception:
        session.rollback()
        logger.exception("Failed to update agent for widget key id=%s", wk.id)
        raise HTTPException(status_code=500, detail="Failed to update agent")
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Widget Admin API — memory blocks
# ---------------------------------------------------------------------------

@admin_api_router.get("/memory-blocks")
def list_widget_memory_blocks(
    wk: WidgetApiKey = Depends(verify_widget_admin_key),
    label_search: Optional[str] = None,
    value_search: Optional[str] = None,
) -> Dict[str, Any]:
    """List memory blocks scoped to this widget's project."""
    from shared.utils.memory_blocks_service import MemoryBlocksService
    db = get_database_client()
    svc = MemoryBlocksService(db)
    result = svc.list_blocks(project_id=wk.project_id, limit=1000,
                             label_search=label_search, value_search=value_search)
    if result.get("status") == "success":
        return {"success": True, "blocks": result.get("blocks", []),
                "block_count": result.get("block_count", 0)}
    return {"success": False, "error": result.get("error_message", "Failed")}


@admin_api_router.post("/memory-blocks")
def create_widget_memory_block(request: Request, wk: WidgetApiKey = Depends(verify_widget_admin_key),
                               request_raw: bytes = Depends(raw_body)) -> Dict[str, Any]:
    data = json.loads(request_raw)
    from shared.utils.memory_blocks_service import MemoryBlocksService
    db = get_database_client()
    svc = MemoryBlocksService(db)
    metadata = {}
    if data.get("character_limit"):
        metadata["limit"] = data["character_limit"]
    if data.get("read_only"):
        metadata["read_only"] = True
    result = svc.create_block(
        project_id=wk.project_id,
        label=data["label"],
        value=data.get("value", ""),
        description=data.get("description"),
        metadata=metadata if metadata else None,
        changed_by=f"widget_admin:{wk.id}",
    )
    if result.get("status") == "success":
        return {"success": True, "block": result}
    return {"success": False, "error": result.get("error_message", "Failed")}


@admin_api_router.put("/memory-blocks/{block_id}")
def update_widget_memory_block(
    block_id: str, request: Request, wk: WidgetApiKey = Depends(verify_widget_admin_key),
    request_raw: bytes = Depends(raw_body)
) -> Dict[str, Any]:
    data = json.loads(request_raw)
    from shared.utils.memory_blocks_service import MemoryBlocksService
    db = get_database_client()
    svc = MemoryBlocksService(db)
    result = svc.modify_block(
        project_id=wk.project_id,
        block_id=block_id,
        value=data.get("value"),
        description=data.get("description"),
        changed_by=f"widget_admin:{wk.id}",
    )
    if result.get("status") == "success":
        return {"success": True, "block": result}
    return {"success": False, "error": result.get("error_message", "Failed")}


@admin_api_router.delete("/memory-blocks/{block_id}")
def delete_widget_memory_block(block_id: str, wk: WidgetApiKey = Depends(verify_widget_admin_key)) -> Dict[str, Any]:
    from shared.utils.memory_blocks_service import MemoryBlocksService
    db = get_database_client()
    svc = MemoryBlocksService(db)
    result = svc.delete_block(project_id=wk.project_id, block_id=block_id,
                              changed_by=f"widget_admin:{wk.id}")
    if result.get("status") == "success":
        return {"success": True}
    return {"success": False, "error": result.get("error_message", "Failed")}


# ---------------------------------------------------------------------------
# Widget Admin API — file search
# ---------------------------------------------------------------------------

@admin_api_router.get("/files")
def list_widget_files(wk: WidgetApiKey = Depends(verify_widget_admin_key)) -> Dict[str, Any]:
    """List file search stores and their files for this widget's agent."""
    from shared.utils.file_search_service import FileSearchService
    db = get_database_client()
    service = FileSearchService(db)
    stores = service.get_stores_for_agent(wk.agent_name)
    result = []
    for store in stores:
        files = service.list_files_in_store(store["store_name"])
        result.append({**store, "files": files})
    return {"success": True, "stores": result}


def _widget_store_names(wk: WidgetApiKey) -> set:
    """The file search stores this widget's admin may change: those of its agent."""
    from shared.utils.file_search_service import FileSearchService
    return {store["store_name"] for store in FileSearchService(get_database_client()).get_stores_for_agent(wk.agent_name)}


@admin_api_router.post("/files/upload")
async def upload_widget_file(
    wk: WidgetApiKey = Depends(verify_widget_admin_key),
    file: UploadFile = File(...),
    store_name: str = Form(...),
    display_name: str = Form(None),
) -> Dict[str, Any]:
    """Upload a file to a file search store scoped to this widget."""
    from shared.utils.tools.file_search_tools import upload_file_to_store
    from shared.utils.file_search_service import FileSearchService

    if store_name not in _widget_store_names(wk):
        raise HTTPException(status_code=404, detail="Store not found")

    with tempfile.NamedTemporaryFile(delete=False, suffix=os.path.splitext(file.filename)[1]) as tmp:
        content = await file.read()
        tmp.write(content)
        tmp_path = tmp.name

    try:
        result = upload_file_to_store(file_path=tmp_path, store_name=store_name,
                                       display_name=display_name or file.filename)
        if result.get("success"):
            db = get_database_client()
            service = FileSearchService(db)
            doc_name = result.get("document_name", "")
            service.add_document(
                store_name=store_name, document_name=doc_name,
                display_name=display_name or file.filename,
                file_path=tmp_path, file_size=len(content),
                mime_type=file.content_type, status="completed",
                uploaded_by_agent=wk.agent_name,
            )
        return result
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@admin_api_router.delete("/files/{file_id}")
def delete_widget_file(file_id: int, wk: WidgetApiKey = Depends(verify_widget_admin_key)) -> Dict[str, Any]:
    """Delete a file from a file search store."""
    from shared.utils.models import FileSearchDocument, FileSearchStore
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        doc = session.query(FileSearchDocument).filter_by(id=file_id).first()
        if not doc:
            return {"success": False, "error": "File not found"}
        store = session.query(FileSearchStore).filter_by(id=doc.store_id).first()
        # A file in another agent's store is answered as if it did not exist
        if not store or store.store_name not in _widget_store_names(wk):
            return {"success": False, "error": "File not found"}
        from shared.utils.file_search_service import FileSearchService
        service = FileSearchService(db)
        success = service.delete_document(store.store_name, doc.document_name)
        return {"success": success}
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Dashboard API — widget key management
# ---------------------------------------------------------------------------

def _workspace_key(session: Session, ctx: RequestContext, key_id: int) -> WidgetApiKey:
    """The widget key, if its project is the caller's workspace's; 404 otherwise."""
    wk = session.query(WidgetApiKey).filter(
        WidgetApiKey.id == key_id, *in_projects_of(WidgetApiKey.project_id, ctx.workspace_id)).first()
    if not wk:
        raise HTTPException(status_code=404, detail="Widget key not found")
    return wk


def _require_target(session: Session, ctx: RequestContext, project_id: Optional[int] = None,
                    agent_name: Optional[str] = None) -> None:
    """404 unless the key's project and agent are the caller's workspace's."""
    missing = missing_from(session, ctx.workspace_id, is_platform_admin=ctx.is_platform_admin,
                           project_id=project_id, agent_name=agent_name)
    if missing:
        raise HTTPException(status_code=404, detail=f"{missing} not found")


def _reload_agents() -> None:
    """Which tools an agent gets depends on whether a widget key reaches it (ToolFactory), and
    an agent that is loaded keeps the tools it has. All of them, since the key reaches the
    agent's tree and the nodes of its graphs too. An agent server that isn't reached builds
    its agents when it starts."""
    try:
        httpx.post(f"http://{ADK_HOST}:{ADK_PORT}/api/reload-all-agents", timeout=30.0).raise_for_status()
    except httpx.HTTPError as e:
        logger.warning("The agents were not reloaded after a widget key changed: %s", e)


@dashboard_widget_router.get("/widget-keys", tags=["Dashboard - Widget Keys"])
def list_widget_keys(
    request: Request,
    project_id: Optional[int] = None,
    ctx: RequestContext = Depends(get_api_request_context),
) -> Dict[str, Any]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        query = session.query(WidgetApiKey).filter(
            *in_projects_of(WidgetApiKey.project_id, ctx.workspace_id))
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        keys = [k.to_dict() for k in query.order_by(WidgetApiKey.created_at.desc()).all()]
        return {"success": True, "keys": keys}
    finally:
        session.close()


@dashboard_widget_router.post("/widget-keys", tags=["Dashboard - Widget Keys"])
def create_widget_key(
    request: Request,
    ctx: RequestContext = Depends(get_api_request_context),
    request_raw: bytes = Depends(raw_body)
) -> Dict[str, Any]:
    data = json.loads(request_raw)
    project_id = data.get("project_id")
    agent_name = (data.get("agent_name") or "").strip()
    label = data.get("label", "")
    allowed_origins = data.get("allowed_origins")
    widget_config = data.get("widget_config")

    if not project_id or not agent_name:
        raise HTTPException(status_code=400, detail="project_id and agent_name are required")

    api_key = f"wk_{secrets.token_urlsafe(32)}"
    admin_key = f"wak_{secrets.token_urlsafe(32)}"
    feedback_key = f"wfk_{secrets.token_urlsafe(32)}"

    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        _require_target(session, ctx, project_id, agent_name)
        wk = WidgetApiKey(
            api_key=api_key,
            admin_key=admin_key,
            feedback_key=feedback_key,
            project_id=project_id,
            agent_name=agent_name,
            label=label,
            allowed_origins=json.dumps(allowed_origins) if allowed_origins else None,
            is_active=True,
            widget_config=json.dumps(widget_config) if widget_config else None,
        )
        session.add(wk)
        session.commit()
        session.refresh(wk)
        _reload_agents()
        try:
            from shared.utils.audit_service import log, ACTION_KEY_CREATE, RESOURCE_WIDGET_KEY
            log(ctx.user_id, ACTION_KEY_CREATE, RESOURCE_WIDGET_KEY, resource_id=str(wk.id), details={"agent_name": agent_name, "project_id": project_id}, request=request,
                project_id=wk.project_id)
        except Exception as e:
            logger.debug("Audit log widget key create: %s", e)
        return {"success": True, "key": wk.to_dict()}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        session.close()


@dashboard_widget_router.put("/widget-keys/{key_id}", tags=["Dashboard - Widget Keys"])
def update_widget_key(
    key_id: int,
    request: Request,
    ctx: RequestContext = Depends(get_api_request_context),
    request_raw: bytes = Depends(raw_body)
) -> Dict[str, Any]:
    data = json.loads(request_raw)
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        wk = _workspace_key(session, ctx, key_id)
        agent_before = wk.agent_name
        if isinstance(data.get("agent_name"), str):
            _require_target(session, ctx, agent_name=data["agent_name"].strip())
        for field in ("label", "is_active", "allowed_origins", "widget_config", "agent_name"):
            if field in data:
                val = data[field]
                if field in ("allowed_origins", "widget_config") and isinstance(val, (dict, list)):
                    val = json.dumps(val)
                elif field == "agent_name" and isinstance(val, str):
                    val = val.strip()
                setattr(wk, field, val)
        session.commit()
        session.refresh(wk)
        if wk.agent_name != agent_before:
            _reload_agents()
        try:
            from shared.utils.audit_service import log, ACTION_KEY_UPDATE, RESOURCE_WIDGET_KEY
            log(ctx.user_id, ACTION_KEY_UPDATE, RESOURCE_WIDGET_KEY, resource_id=str(key_id), details={"agent_name": wk.agent_name}, request=request,
                project_id=wk.project_id)
        except Exception as e:
            logger.debug("Audit log widget key update: %s", e)
        return {"success": True, "key": wk.to_dict()}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        session.close()


@dashboard_widget_router.delete("/widget-keys/{key_id}", tags=["Dashboard - Widget Keys"])
def delete_widget_key(
    key_id: int,
    request: Request,
    ctx: RequestContext = Depends(get_api_request_context),
) -> Dict[str, Any]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        wk = _workspace_key(session, ctx, key_id)
        agent_name, key_project = wk.agent_name, wk.project_id
        # What the agent remembers of the key's visitors (shared/utils/person_memory.py)
        from shared.utils.person_memory import delete_of_widget_key
        delete_of_widget_key(session, key_id)
        session.delete(wk)
        session.commit()
        _reload_agents()
        try:
            from shared.utils.audit_service import log, ACTION_KEY_DELETE, RESOURCE_WIDGET_KEY
            log(ctx.user_id, ACTION_KEY_DELETE, RESOURCE_WIDGET_KEY, resource_id=str(key_id), details={"agent_name": agent_name}, request=request,
                project_id=key_project)
        except Exception as e:
            logger.debug("Audit log widget key delete: %s", e)
        return {"success": True}
    except HTTPException:
        raise
    except Exception as e:
        session.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        session.close()


@dashboard_widget_router.get("/widget-keys/{key_id}/embed-code", tags=["Dashboard - Widget Keys"])
def get_embed_code(
    key_id: int,
    request: Request,
    ctx: RequestContext = Depends(get_api_request_context),
) -> Dict[str, Any]:
    db = get_database_client()
    session = db.get_session()
    if not session:
        raise HTTPException(status_code=500, detail="Database unavailable")
    try:
        wk = _workspace_key(session, ctx, key_id)

        base_url = str(request.base_url).rstrip("/")
        embed_code = (
            f'<script\n'
            f'  src="{base_url}/widget/mate-widget.js"\n'
            f'  data-key="{wk.api_key}"\n'
            f'  data-server="{base_url}"\n'
            f'></script>'
        )
        return {
            "success": True,
            "embed_code": embed_code,
            "api_key": wk.api_key,
            "admin_key": wk.admin_key,
            "feedback_key": wk.feedback_key,
        }
    finally:
        session.close()


# ---------------------------------------------------------------------------
# Widget Artifacts Proxy
# ---------------------------------------------------------------------------

public_artifacts_router = APIRouter(tags=["Widget - Artifacts"])


def _artifact_owner(request: Request, app_name: str, user_id: str) -> str:
    """
    The user id whose artifact this caller may read, or raise.

    Artifacts are conversation content, so this was never meant to be public:
    - a widget, by its key: only its own agent, and only its own visitors,
      whose ids the server scopes as widget_{key id}_{uid} as the chat does
    - a dashboard login: an admin reads any user's, anyone else only their own
    """
    key = request.headers.get("X-Widget-Key")
    if key:
        wk = _lookup_widget_key(key)
        if wk is None or (wk.agent_name or "").strip() != app_name:
            raise HTTPException(status_code=403, detail="Not allowed")
        prefix = f"widget_{wk.id}_"
        return user_id if user_id.startswith(prefix) else prefix + user_id

    from server.auth import get_dashboard_auth_user, is_admin_user
    identity = get_dashboard_auth_user(request)
    if not identity:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if not is_admin_user(request) and user_id != identity:
        raise HTTPException(status_code=403, detail="Not allowed")
    return user_id


@public_artifacts_router.get("/api/widget/artifacts/{app_name}/{user_id}/{session_id}/{filename}/{version_id}")
async def get_widget_artifact_proxy(
    request: Request,
    app_name: str,
    user_id: str,
    session_id: str,
    filename: str,
    version_id: str,
) -> StreamingResponse:
    """Proxy one artifact from the agent server, for its owner or an admin."""
    from urllib.parse import quote
    segments = (app_name, user_id, session_id, filename, version_id)
    # Dot segments would be normalised away on the way to the agent server and
    # land on a different route there
    if any(seg in ("", ".", "..") for seg in segments):
        raise HTTPException(status_code=400, detail="Invalid artifact path")
    # An app token or a single sign-on user's roles are database reads: off the event loop
    owner = await asyncio.to_thread(_artifact_owner, request, app_name, user_id)

    app_q, user_q, session_q, file_q, version_q = (
        quote(seg, safe="") for seg in (app_name, owner, session_id, filename, version_id))
    target_url = (f"http://{ADK_HOST}:{ADK_PORT}/apps/{app_q}/users/{user_q}/sessions/{session_q}"
                  f"/artifacts/{file_q}/versions/{version_q}")
    client = httpx.AsyncClient(timeout=60.0)
    try:
        req = client.build_request("GET", target_url)
        r = await client.send(req, stream=True)

        async def streamer() -> AsyncGenerator[bytes, None]:
            try:
                async for chunk in r.aiter_bytes():
                    yield chunk
            finally:
                await r.aclose()
                await client.aclose()

        return StreamingResponse(
            streamer(),
            status_code=r.status_code,
            headers=dict(r.headers),
            media_type=r.headers.get("content-type"),
        )
    except httpx.RequestError:
        await client.aclose()
        raise HTTPException(status_code=503, detail="Agent server is not available")


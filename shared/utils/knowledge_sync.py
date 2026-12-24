"""
Knowledge sources and their sync (#555, 2.1). See docs/dev/knowledge-store.md.

A source is one of four kinds:

- upload: files an admin uploads (add_upload); a sync only embeds what is pending;
- site: pages of one host, crawled with the server's browser (Playwright) from a
  start URL, within a path when one is given, up to max_pages;
- gdrive: the files of a Google Drive folder and its subfolders, read with the
  source's own service account;
- s3: the objects of a bucket under a prefix, read with the source's own access key,
  on AWS or an S3-compatible endpoint.

Credentials are the source's own (knowledge_sources.credentials, encrypted), never
the installation's. An S3 endpoint is refused where outbound.py refuses it for the
source's workspace. A site's crawl keeps off the server's own network in every
workspace, unless BROWSER_ALLOW_PRIVATE_NETWORK lets the browser reach it and the
workspace may (crawl_allows_internal). Both connect only to addresses they checked
(outbound.pinned_http_client, pinned_connections), and a URL with a user name or
password in it is refused: it would be shown, exported and copied with the config.

A sync lists the source's documents, reads only those whose version changed (a Drive
file's modified time, an S3 object's ETag; a site's pages are read every time and
re-embedded only when their text changed), stores them with knowledge_store, and
deletes the documents the source no longer has, only after a listing that finished.
It runs in the background: on a schedule (a cron expression, checked by run_due,
which the trigger engine calls every minute) or when an admin asks (claim, then
sync_source). A source is synced by one run at a time: claim sets status to syncing.
"""

import json
import logging
import posixpath
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urldefrag, urljoin, urlparse

from sqlalchemy import or_, text
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import ObjectDeletedError

from . import knowledge_store
from .knowledge_text import MAX_FILE_BYTES, TextError, document_text, supported
from .models import KnowledgeChunk, KnowledgeDocument, KnowledgeSource
from .outbound import (AddressRefused, browser_private_network_allowed, internal_address, internal_allowed,
                       outbound_refusal, pinned_connections, pinned_http_client)

logger = logging.getLogger(__name__)

KINDS = ("upload", "site", "gdrive", "s3")
# Documents a source may hold
MAX_DOCUMENTS = 5000
# A site's pages, by default and at most
DEFAULT_PAGES = 50
MAX_PAGES = 1000
# A claim older than this is taken to belong to a sync that died; a running sync
# renews its claim every HEARTBEAT
STALE_CLAIM = timedelta(hours=2)
HEARTBEAT = timedelta(minutes=1)
# The error text kept on a source
MAX_ERROR = 2000
PAGE_TIMEOUT_MS = 20000
# One request of a crawl: how long it may take, and how large its answer may be
REQUEST_TIMEOUT = 15.0
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 10
# A proxy that isn't there: whatever Chromium would send itself, past _guard (a
# WebSocket), goes to it and fails
_NO_PROXY = "http://127.0.0.1:9"
# Headers of an answer that describe how it was sent, not what it is
_HOP_HEADERS = ("content-length", "content-encoding", "transfer-encoding", "connection", "keep-alive")
# Kinds that read with a key of their own
KEYED = ("gdrive", "s3")
# Files a site's crawl doesn't open: they aren't pages
_NOT_PAGES = re.compile(r"\.(png|jpe?g|gif|webp|svg|ico|bmp|tiff?|pdf|zip|gz|tgz|rar|7z|tar|mp[34]|m4a|wav|"
                        r"avi|mov|webm|ogg|woff2?|ttf|otf|eot|css|js|json|xml|rss|atom|exe|dmg|apk|"
                        r"docx?|xlsx?|pptx?|csv)$", re.IGNORECASE)
_DRIVE_ID = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_DRIVE_EXPORTS = {
    "application/vnd.google-apps.document": ("text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": ("text/csv", ".csv"),
    "application/vnd.google-apps.presentation": ("text/plain", ".txt"),
}
_DRIVE_FOLDER = "application/vnd.google-apps.folder"


class SourceError(ValueError):
    """A source's settings or credentials that can't be used, in words for the admin."""


class SyncError(Exception):
    """Why a sync stopped."""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- settings


def _text(value: Any, name: str, required: bool = True, limit: int = 2000) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise SourceError(f"{name} is required")
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise SourceError(f"{name} must be text of at most {limit} characters")
    return value.strip()


def crawl_allows_internal(workspace_id: int) -> bool:
    """Whether a site's crawl may reach the server's own network: only where the server's
    browser may (BROWSER_ALLOW_PRIVATE_NETWORK) and the workspace may (outbound.py)."""
    return browser_private_network_allowed() and internal_allowed(workspace_id)


def _endpoint(url: str, name: str, workspace_id: int, crawled: bool = False) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise SourceError(f"{name} must be an http or https URL")
    if parsed.username is not None or parsed.password is not None:
        raise SourceError(f"{name} must not hold a user name or password: they would be shown with the "
                          f"source's settings")
    if crawled:
        reason = None if crawl_allows_internal(workspace_id) else internal_address(url)
    else:
        reason = outbound_refusal(url, workspace_id=workspace_id)
    if reason:
        raise SourceError(f"{name} can't be reached from this workspace: {reason}")
    return url


def checked_settings(kind: str, config: Any, credentials: Any, workspace_id: int,
                     stored_credentials: Optional[Dict[str, Any]] = None,
                     credentials_required: bool = True) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """A source's config and credentials, checked for its kind. credentials missing or
    None keeps stored_credentials (an edit that doesn't change them). Without
    credentials_required, a Drive or S3 source may come without them: an import makes
    it, and it waits for a key (knowledge_carry). SourceError says what is wrong."""
    if kind not in KINDS:
        raise SourceError(f"kind must be one of {', '.join(KINDS)}")
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise SourceError("config must be an object")
    if credentials is None:
        credentials = stored_credentials or {}
    if not isinstance(credentials, dict):
        raise SourceError("credentials must be an object")

    if kind == "upload":
        return {}, {}
    if kind == "site":
        url = _endpoint(_text(config.get("url"), "url"), "url", workspace_id, crawled=True)
        pages = config.get("max_pages", DEFAULT_PAGES)
        if isinstance(pages, bool) or not isinstance(pages, int) or not 1 <= pages <= MAX_PAGES:
            raise SourceError(f"max_pages must be a whole number from 1 to {MAX_PAGES}")
        prefix = _text(config.get("path_prefix"), "path_prefix", required=False, limit=500)
        if prefix and not prefix.startswith("/"):
            raise SourceError("path_prefix must start with /")
        return {"url": url, "max_pages": pages, **({"path_prefix": prefix} if prefix else {})}, {}
    if kind == "gdrive":
        folder = _text(config.get("folder_id"), "folder_id", limit=200)
        if not _DRIVE_ID.match(folder):
            raise SourceError("folder_id must be a Drive folder's id, as in its URL")
        account = credentials.get("service_account_json")
        if not account and not credentials_required:
            return {"folder_id": folder}, {}
        if not account:
            raise SourceError("credentials.service_account_json is required: the key of a service "
                              "account the folder is shared with")
        try:
            info = json.loads(account) if isinstance(account, str) else account
        except ValueError:
            raise SourceError("credentials.service_account_json is not JSON") from None
        if not isinstance(info, dict) or info.get("type") != "service_account" \
                or not info.get("client_email") or not info.get("private_key"):
            raise SourceError("credentials.service_account_json must be a service account's key file")
        return {"folder_id": folder}, {"service_account_json": json.dumps(info)}
    # s3
    bucket = _text(config.get("bucket"), "bucket", limit=255)
    settings: Dict[str, Any] = {"bucket": bucket}
    prefix = _text(config.get("prefix"), "prefix", required=False, limit=1000)
    region = _text(config.get("region"), "region", required=False, limit=50)
    endpoint = _text(config.get("endpoint_url"), "endpoint_url", required=False, limit=1000)
    if prefix:
        settings["prefix"] = prefix
    if region:
        settings["region"] = region
    if endpoint:
        settings["endpoint_url"] = _endpoint(endpoint, "endpoint_url", workspace_id)
    if not credentials_required and not credentials.get("access_key_id") and not credentials.get("secret_access_key"):
        return settings, {}
    key_id = _text(credentials.get("access_key_id"), "credentials.access_key_id", limit=256)
    secret = _text(credentials.get("secret_access_key"), "credentials.secret_access_key", limit=256)
    return settings, {"access_key_id": key_id, "secret_access_key": secret}


def config_of(source: KnowledgeSource) -> Dict[str, Any]:
    try:
        return json.loads(source.config) if source.config else {}
    except ValueError:
        return {}


def credentials_of(source: KnowledgeSource) -> Dict[str, Any]:
    try:
        return json.loads(source.credentials) if source.credentials else {}
    except ValueError:
        return {}


def next_run(schedule: Optional[str], after: Optional[datetime] = None) -> Optional[datetime]:
    """When a cron schedule (UTC) next fires after `after`, naive UTC; None without one."""
    if not schedule:
        return None
    from .trigger_runner import parse_cron_expression
    after = (after or _now()).replace(tzinfo=timezone.utc)
    fire = parse_cron_expression(schedule).get_next_fire_time(None, after + timedelta(seconds=1))
    return fire.astimezone(timezone.utc).replace(tzinfo=None) if fire else None


def checked_schedule(schedule: Any) -> Optional[str]:
    """A cron expression the trigger engine accepts, or None for none; SourceError otherwise."""
    if schedule is None or (isinstance(schedule, str) and not schedule.strip()):
        return None
    if not isinstance(schedule, str) or len(schedule) > 100:
        raise SourceError("schedule must be a cron expression")
    from .trigger_runner import parse_cron_expression
    try:
        parse_cron_expression(schedule.strip())
    except ValueError as e:
        raise SourceError(f"schedule: {e}") from None
    return schedule.strip()


# ---------------------------------------------------------------- what a source has


@dataclass
class Entry:
    """A document as its source lists it. read() gives its text, None when it has none."""
    external_id: str
    title: Optional[str]
    url: Optional[str]
    version: Optional[str]
    read: Callable[[], Optional[str]] = field(repr=False)


@dataclass
class Page:
    url: str
    title: str
    text: str
    links: List[str]


def _normal(url: str) -> str:
    url, _ = urldefrag(url)
    parsed = urlparse(url)
    return parsed._replace(scheme=parsed.scheme.lower(), netloc=parsed.netloc.lower(),
                           path=parsed.path or "/").geturl()


def crawl(start: str, max_pages: int, fetch: Callable[[str], Optional[Page]],
          path_prefix: Optional[str] = None) -> Iterator[Entry]:
    """The pages of start's host, breadth first, within path_prefix, at most max_pages.
    fetch(url) loads a page (None when it isn't one); it follows redirects, and a
    page that lands on another host is left out. The start page may redirect to
    another host (example.com to www.example.com), which is then the crawl's."""
    start = _normal(start)
    host = urlparse(start).netloc

    def inside(url: str) -> bool:
        parsed = urlparse(url)
        return (parsed.scheme in ("http", "https") and parsed.netloc == host
                and (not path_prefix or parsed.path.startswith(path_prefix))
                and not _NOT_PAGES.search(parsed.path))

    queue, queued, done = [start], {start}, 0
    while queue and done < max_pages:
        url = queue.pop(0)
        page = fetch(url)
        if page is None:
            continue
        final = _normal(page.url)
        if url == start and done == 0:
            host = urlparse(final).netloc
        if urlparse(final).netloc != host:
            continue
        done += 1
        for link in page.links:
            link = _normal(urljoin(final, link))
            if link not in queued and inside(link):
                queued.add(link)
                queue.append(link)
        if page.text.strip():
            yield Entry(external_id=final, title=page.title or final, url=final, version=None,
                        read=lambda text=page.text: text)


class BrowserFetcher:
    """Loads pages with the server's headless Chromium (Playwright's sync API: call it from a
    thread with no event loop). Chromium reaches no server itself: _guard answers each of
    its requests with one made here by a client that connects only to addresses it
    checked (outbound.pinned_http_client), for the workspace's rule (crawl_allows_internal).
    Chromium would follow a redirect it is answered with past _guard, so it never gets
    one: a page's redirect is loaded as a page of its own (__call__), anything else's is
    followed here, each hop checked. Images, media and fonts aren't loaded, service
    workers are blocked, and whatever Chromium would still send itself (a WebSocket) goes
    to a proxy that isn't there."""

    def __init__(self, workspace_id: int):
        self.workspace_id = workspace_id
        self._redirect: Optional[str] = None

    def __enter__(self) -> "BrowserFetcher":
        from playwright.sync_api import sync_playwright
        self._client = pinned_http_client(crawl_allows_internal(self.workspace_id), REQUEST_TIMEOUT)
        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                headless=True, proxy={"server": _NO_PROXY, "bypass": "<-loopback>"})
            self._context = self._browser.new_context(accept_downloads=False, service_workers="block")
            self._context.route("**/*", self._guard)
            self._page = self._context.new_page()
        except Exception:
            self._playwright.stop()
            self._client.close()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            self._browser.close()
        finally:
            self._playwright.stop()
            self._client.close()

    def _guard(self, route: Any) -> None:
        request = route.request
        scheme = urlparse(request.url).scheme
        if request.resource_type in ("image", "media", "font"):
            route.abort("blockedbyclient")
        elif scheme in ("data", "blob", "about"):
            route.continue_()
        elif scheme not in ("http", "https"):
            route.abort("blockedbyclient")
        else:
            page = request.is_navigation_request() and request.frame == self._page.main_frame
            try:
                status, headers, body = self._fetch(request, follow=not page)
            except Exception as e:
                logger.info("Knowledge crawl: %s not loaded: %s", request.url[:200], str(e)[:200])
                route.abort("blockedbyclient" if isinstance(e, AddressRefused) else "failed")
                return
            if page and 300 <= status < 400 and headers.get("location"):
                self._redirect = urljoin(request.url, headers.pop("location"))
                status, body = 200, b""
            route.fulfill(status=status, headers=headers, body=body)

    def _fetch(self, request: Any, follow: bool) -> Tuple[int, Dict[str, str], bytes]:
        """Chromium's request, made by the pinned client, its redirects followed here when
        `follow`, at most MAX_RESPONSE_BYTES read. The answer's status, headers and
        decoded body."""
        headers = {name: value for name, value in request.all_headers().items()
                   if not name.startswith(":") and name.lower() not in ("host", "content-length", "accept-encoding")}
        headers["accept-encoding"] = "gzip, deflate"
        method, url, content = request.method, request.url, request.post_data_buffer
        for _ in range(MAX_REDIRECTS):
            status, answer, body = self._send(method, url, headers, content)
            if not (follow and 300 <= status < 400 and answer.get("location")):
                return status, answer, body
            url = urljoin(url, answer["location"])
            if urlparse(url).scheme not in ("http", "https"):
                raise SyncError(f"a redirect to {url[:200]}")
            if status not in (307, 308):
                method, content = "GET", None
        raise SyncError("too many redirects")

    def _send(self, method: str, url: str, headers: Dict[str, str],
              content: Optional[bytes]) -> Tuple[int, Dict[str, str], bytes]:
        with self._client.stream(method, url, headers=headers, content=content) as response:
            body = bytearray()
            for piece in response.iter_bytes():
                body += piece
                if len(body) > MAX_RESPONSE_BYTES:
                    raise SyncError(f"larger than {MAX_RESPONSE_BYTES // (1024 * 1024)} MB")
            answer: Dict[str, str] = {}
            for name, value in response.headers.multi_items():
                name = name.lower()
                if name in _HOP_HEADERS:
                    continue
                answer[name] = f"{answer[name]}{chr(10) if name == 'set-cookie' else ', '}{value}" \
                    if name in answer else value
            return response.status_code, answer, bytes(body)

    def __call__(self, url: str) -> Optional[Page]:
        for _ in range(MAX_REDIRECTS + 1):
            self._redirect = None
            try:
                response = self._page.goto(url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            except Exception as e:
                logger.info("Knowledge crawl: %s not loaded: %s", url[:200], str(e)[:200])
                return None
            if self._redirect is None:
                break
            url = self._redirect
            if urlparse(url).scheme not in ("http", "https"):
                return None
        else:
            return None
        if response is None or not response.ok:
            return None
        if "html" not in (response.headers.get("content-type") or "text/html"):
            return None
        try:
            text = self._page.inner_text("body")
            links = self._page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)")
            return Page(url=self._page.url, title=self._page.title(), text=text, links=links)
        except Exception as e:
            logger.info("Knowledge crawl: %s not read: %s", url[:200], str(e)[:200])
            return None


def drive_service(credentials: Dict[str, Any]) -> Any:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    info = json.loads(credentials["service_account_json"])
    account = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/drive.readonly"])
    return build("drive", "v3", credentials=account, cache_discovery=False)


def drive_entries(service: Any, folder_id: str) -> Iterator[Entry]:
    """The files of a folder and its subfolders that have text."""
    folders, seen = [folder_id], {folder_id}
    while folders:
        parent = folders.pop(0)
        token = None
        while True:
            answer = service.files().list(
                q=f"'{parent}' in parents and trashed = false", pageSize=1000, pageToken=token,
                fields="nextPageToken, files(id, name, mimeType, modifiedTime, webViewLink, size)",
                supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            for item in answer.get("files", []):
                mime = item.get("mimeType", "")
                if mime == _DRIVE_FOLDER:
                    if item["id"] not in seen:
                        seen.add(item["id"])
                        folders.append(item["id"])
                    continue
                if mime not in _DRIVE_EXPORTS and not supported(item.get("name", ""), mime):
                    continue
                yield Entry(external_id=item["id"], title=item.get("name"), url=item.get("webViewLink"),
                            version=item.get("modifiedTime"),
                            read=lambda item=item: _drive_text(service, item))
            token = answer.get("nextPageToken")
            if not token:
                break


def _drive_text(service: Any, item: Dict[str, Any]) -> Optional[str]:
    mime = item.get("mimeType", "")
    if mime in _DRIVE_EXPORTS:
        export, extension = _DRIVE_EXPORTS[mime]
        data = service.files().export(fileId=item["id"], mimeType=export).execute()
        return document_text(f"export{extension}", data if isinstance(data, bytes) else str(data).encode())
    if int(item.get("size") or 0) > MAX_FILE_BYTES:
        raise TextError(f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    import io
    from googleapiclient.http import MediaIoBaseDownload
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, service.files().get_media(fileId=item["id"]))
    done = False
    while not done:
        _, done = downloader.next_chunk()
        if buffer.tell() > MAX_FILE_BYTES:
            raise TextError(f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    return document_text(item.get("name", ""), buffer.getvalue(), mime)


def s3_client(config: Dict[str, Any], credentials: Dict[str, Any]) -> Any:
    import boto3
    return boto3.client("s3", aws_access_key_id=credentials["access_key_id"],
                        aws_secret_access_key=credentials["secret_access_key"],
                        region_name=config.get("region") or None,
                        endpoint_url=config.get("endpoint_url") or None)


def s3_entries(client: Any, config: Dict[str, Any]) -> Iterator[Entry]:
    """The objects under the prefix that have text."""
    bucket = config["bucket"]
    for answer in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=config.get("prefix", "")):
        for item in answer.get("Contents", []):
            key = item["Key"]
            if key.endswith("/") or not supported(key):
                continue
            yield Entry(external_id=key, title=posixpath.basename(key), url=f"s3://{bucket}/{key}",
                        version=(item.get("ETag") or "").strip('"') or None,
                        read=lambda key=key, size=item.get("Size", 0): _s3_text(client, bucket, key, size))


def _s3_text(client: Any, bucket: str, key: str, size: int) -> Optional[str]:
    if size > MAX_FILE_BYTES:
        raise TextError(f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    body = client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        data = body.read(MAX_FILE_BYTES + 1)
    finally:
        body.close()
    return document_text(key, data)


# ---------------------------------------------------------------- uploads


def add_upload(session: Session, source: KnowledgeSource, filename: str, data: bytes) -> Tuple[KnowledgeDocument, bool]:
    """Stores an uploaded file in an upload source, replacing one of the same name.
    SourceError for a type the store doesn't read or a file without text; TextError
    for one that can't be read; KnowledgeLimitError past the scan's limit."""
    name = posixpath.basename((filename or "").replace("\\", "/")).strip()[:500]
    if not name:
        raise SourceError("the file has no name")
    if not supported(name):
        raise SourceError(f"{name}: only .txt, .md, .csv, .json, .html, .pdf, .docx, .pptx "
                          "and .xlsx files are read")
    content = document_text(name, data)
    if not content:
        raise SourceError(f"{name} has no text")
    if session.query(KnowledgeDocument.id).filter_by(source_id=source.id).count() >= MAX_DOCUMENTS \
            and not session.query(KnowledgeDocument.id).filter_by(source_id=source.id, external_id=name).first():
        raise SourceError(f"a source holds at most {MAX_DOCUMENTS} documents")
    return knowledge_store.write_document(session, source, name, content, title=name)


# ---------------------------------------------------------------- the sync


def claim_is_stale(source: KnowledgeSource) -> bool:
    """Whether a source marked as syncing has been for longer than a sync may take."""
    started = source.sync_started_at
    return started is None or started < _now() - STALE_CLAIM


def claim(session: Session, source_id: int) -> bool:
    """Marks a source as syncing, unless a sync of it is running; commits."""
    now = _now()
    claimed = session.execute(
        text("UPDATE knowledge_sources SET status = 'syncing', sync_started_at = :now"
             " WHERE id = :id AND (status <> 'syncing' OR sync_started_at IS NULL OR sync_started_at < :stale)"),
        {"id": source_id, "now": now, "stale": now - STALE_CLAIM}).rowcount == 1
    session.commit()
    return claimed


def _entries(source: KnowledgeSource) -> Optional[Iterator[Entry]]:
    config, credentials = config_of(source), credentials_of(source)
    if source.kind in ("upload", "client"):
        # Their documents come through a route: a sync embeds what is pending
        return None
    if source.kind == "site":
        return None  # crawled within sync_source, which owns the browser
    if source.kind == "gdrive":
        if not credentials.get("service_account_json"):
            raise SyncError("the source has no service account key")
        return drive_entries(drive_service(credentials), config["folder_id"])
    if source.kind == "s3":
        if not credentials.get("access_key_id"):
            raise SyncError("the source has no access key")
        if config.get("endpoint_url"):
            reason = outbound_refusal(config["endpoint_url"], workspace_id=source.workspace_id)
            if reason:
                raise SyncError(f"endpoint_url can't be reached from this workspace: {reason}")
        return s3_entries(s3_client(config, credentials), config)
    raise SyncError(f"unknown kind {source.kind}")


class Heartbeat:
    """Renews a running sync's claim, at most every HEARTBEAT, so that one longer than
    STALE_CLAIM isn't taken for dead and run twice. SyncError when the source is gone:
    deleted with its project while the sync ran."""

    def __init__(self, session: Session, source_id: int):
        self.session, self.source_id, self.last = session, source_id, _now()

    def __call__(self) -> None:
        now = _now()
        if now - self.last < HEARTBEAT:
            return
        self.last = now
        renewed = self.session.execute(text("UPDATE knowledge_sources SET sync_started_at = :now WHERE id = :id"),
                                       {"now": now, "id": self.source_id}).rowcount == 1
        self.session.commit()
        if not renewed:
            raise SyncError("the source was deleted")


def _store(session: Session, source: KnowledgeSource, entries: Iterator[Entry], report: Dict[str, Any],
           heartbeat: Callable[[], None]) -> set:
    """Stores the listed documents whose version changed; returns the ids listed."""
    existing = {d.external_id: d for d in session.query(KnowledgeDocument).filter_by(source_id=source.id)}
    listed: set = set()
    for entry in entries:
        heartbeat()
        if entry.external_id in listed:
            continue
        if len(listed) >= MAX_DOCUMENTS:
            raise SyncError(f"the source has more than {MAX_DOCUMENTS} documents")
        listed.add(entry.external_id)
        document = existing.get(entry.external_id)
        if document is not None and entry.version and document.version == entry.version:
            report["unchanged"] += 1
            continue
        try:
            content = entry.read()
        except TextError as e:
            report["skipped"].append(f"{entry.title or entry.external_id} ({e})")
            listed.discard(entry.external_id)
            continue
        if not content:
            listed.discard(entry.external_id)
            continue
        document, changed = knowledge_store.write_document(session, source, entry.external_id, content,
                                                           title=entry.title, url=entry.url)
        document.version = entry.version
        session.commit()
        if not changed:
            report["unchanged"] += 1
        else:
            report["updated" if entry.external_id in existing else "added"] += 1
    return listed


def sync_source(source_id: int, claimed: bool = False) -> Dict[str, Any]:
    """Syncs a source: claims it unless the caller did, and leaves its status ok or
    error, with what it did. Never raises."""
    from .database_client import get_database_client
    from .workspaces import project_is_open
    report: Dict[str, Any] = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0, "embedded": 0,
                              "skipped": []}
    session = get_database_client().get_session()
    if session is None:
        return {"status": "error", "error": "database unavailable"}
    try:
        if not claimed and not claim(session, source_id):
            return {"status": "busy"}
        source = session.get(KnowledgeSource, source_id)
        if source is None:
            return {"status": "error", "error": "no such source"}
        status, error = "ok", None
        try:
            if not project_is_open(session, source.project_id):
                raise SyncError("the project's workspace is closed or suspended")
            heartbeat = Heartbeat(session, source_id)
            listed = None
            if source.kind == "site":
                config = config_of(source)
                with BrowserFetcher(source.workspace_id) as fetch:
                    listed = _store(session, source, crawl(config["url"], config.get("max_pages", DEFAULT_PAGES),
                                                           fetch, config.get("path_prefix")), report, heartbeat)
            else:
                entries = _entries(source)
                if entries is not None:
                    # boto3 connects only to the addresses it checked (DNS rebinding)
                    with pinned_connections(internal_allowed(source.workspace_id)):
                        listed = _store(session, source, entries, report, heartbeat)
            if listed is not None:
                for document in session.query(KnowledgeDocument).filter_by(source_id=source.id):
                    if document.external_id not in listed:
                        knowledge_store.delete_document(session, document)
                        report["removed"] += 1
                session.commit()
            report["embedded"] = knowledge_store.embed_pending(session, source, heartbeat)
            session.commit()
            if report["skipped"]:
                error = f"{len(report['skipped'])} skipped: " + "; ".join(report["skipped"])
        except Exception as e:
            session.rollback()
            status, error = "error", str(e) or e.__class__.__name__
            # ObjectDeletedError: the source was deleted with its project while it synced
            if not isinstance(e, (SyncError, knowledge_store.KnowledgeLimitError, SourceError, ObjectDeletedError)):
                logger.exception("Knowledge source %s: sync failed", source_id)
        source = session.query(KnowledgeSource).filter_by(id=source_id).one_or_none()
        if source is None:
            # Deleted with its project while it synced: what the sync wrote goes too
            knowledge_store.delete_source_documents(session, source_id)
            session.commit()
            return {"status": "error", "error": "the source was deleted", **report}
        source.status, source.error = status, (error or None) and error[:MAX_ERROR]
        source.last_sync_at = _now()
        # A source waiting for its key (knowledge_carry) runs on its schedule once it has one
        waits = source.kind in KEYED and not source.credentials
        source.next_sync_at = None if waits else next_run(source.schedule)
        source.sync_started_at = None
        session.commit()
        logger.info("Knowledge source %s synced: %s %s", source_id, status, {k: v for k, v in report.items()
                                                                             if k != "skipped"})
        return {"status": status, "error": error, **report}
    except Exception as e:
        logger.exception("Knowledge source %s: sync failed", source_id)
        session.rollback()
        return {"status": "error", "error": str(e)}
    finally:
        session.close()


def start_sync(source_id: int) -> None:
    """Runs a claimed source's sync in a thread of its own."""
    threading.Thread(target=sync_source, args=(source_id, True), daemon=True,
                     name=f"knowledge-sync-{source_id}").start()


def run_due(limit: int = 10) -> int:
    """Syncs the sources whose schedule is due, one after another; the trigger engine calls
    it every minute. Returns how many were synced."""
    from .database_client import get_database_client
    session = get_database_client().get_session()
    if session is None:
        return 0
    try:
        now = _now()
        due = [row.id for row in session.query(KnowledgeSource.id).filter(
            KnowledgeSource.schedule.isnot(None), KnowledgeSource.next_sync_at.isnot(None),
            KnowledgeSource.next_sync_at <= now,
            or_(KnowledgeSource.status != "syncing", KnowledgeSource.sync_started_at < now - STALE_CLAIM),
        ).order_by(KnowledgeSource.next_sync_at).limit(limit)]
    finally:
        session.close()
    for source_id in due:
        sync_source(source_id)
    return len(due)


# ---------------------------------------------------------------- what the routes show


def public(session: Session, source: KnowledgeSource) -> Dict[str, Any]:
    """A source as the routes show it: never its credentials, only whether it has them."""
    chunks = session.query(KnowledgeChunk.id).filter(KnowledgeChunk.source_id == source.id)
    return {
        "id": source.id,
        "project_id": source.project_id,
        "kind": source.kind,
        "name": source.name,
        "config": config_of(source),
        "has_credentials": bool(source.credentials),
        "schedule": source.schedule,
        "embedding_model": source.embedding_model,
        "effective_embedding_model": knowledge_store.embedding_model_of(source),
        "status": source.status,
        "error": source.error,
        "last_sync_at": _iso(source.last_sync_at),
        "next_sync_at": _iso(source.next_sync_at),
        "documents": session.query(KnowledgeDocument.id).filter_by(source_id=source.id).count(),
        "chunks": chunks.count(),
        "embedded_chunks": chunks.filter(KnowledgeChunk.embedding.isnot(None)).count(),
        "created_by": source.created_by,
        # A person's own folder (kind client): theirs alone until sharing is 'yes'
        "owner_user_id": source.owner_user_id,
        "sharing": source.sharing,
        "created_at": _iso(source.created_at),
        "updated_at": _iso(source.updated_at),
    }


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None

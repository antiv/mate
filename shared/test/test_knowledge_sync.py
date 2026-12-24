#!/usr/bin/env python3
"""
Knowledge sources and their sync (shared/utils/knowledge_sync.py, knowledge_text.py,
server/knowledge_routes.py).

The sync runs on the tests' database (shared/test/__init__.py), migrated, in the
default workspace's project. Drive and S3 are fakes of the clients' calls; a site is
crawled with a fake fetch, and with the real browser where Playwright's Chromium is
installed, from a local server.
"""

import io
import json
import os
import sys
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from server.knowledge_routes import router
from shared.test.request_context_helpers import as_caller
from shared.utils import knowledge_store, knowledge_sync
from shared.utils.database_client import get_database_client
from shared.utils.knowledge_sync import Entry, Page, SourceError
from shared.utils.knowledge_text import (
    TextError, document_text, docx_text, html_text, pptx_text, xlsx_text,
)
from shared.utils.models import (
    DEFAULT_WORKSPACE_ID, KnowledgeChunk, KnowledgeDocument, KnowledgeSource, Project, Workspace,
)

SERVICE_ACCOUNT = {"type": "service_account", "client_email": "reader@p.iam.gserviceaccount.com",
                   "private_key": "-----BEGIN PRIVATE KEY-----\nx\n-----END PRIVATE KEY-----\n"}


def docx(*paragraphs: str) -> bytes:
    body = "".join(f'<w:p><w:r><w:t xml:space="preserve">{p}</w:t></w:r></w:p>' for p in paragraphs)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", f'<?xml version="1.0"?><w:document><w:body>{body}</w:body></w:document>')
    return data.getvalue()


RELATIONSHIPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def archive_of(parts: Dict[str, str]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return data.getvalue()


def pptx(slides: Dict[int, List[str]], order: Optional[List[int]] = None) -> bytes:
    """A presentation of the slides by number, shown in the given order (else as passed)."""
    parts = {
        "ppt/presentation.xml": '<p:presentation><p:sldIdLst>' + "".join(
            f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in order or slides) + "</p:sldIdLst></p:presentation>",
        "ppt/_rels/presentation.xml.rels": "<Relationships>" + "".join(
            f'<Relationship Id="rId{n}" Type="{RELATIONSHIPS}/slide" Target="slides/slide{n}.xml"/>'
            for n in slides) + "</Relationships>"}
    for n, paragraphs in slides.items():
        body = "".join(f"<a:p><a:pPr/><a:r><a:rPr/><a:t>{p}</a:t></a:r></a:p>" for p in paragraphs)
        parts[f"ppt/slides/slide{n}.xml"] = f"<p:sld><p:txBody>{body}</p:txBody></p:sld>"
    return archive_of(parts)


def xlsx(sheets: Dict[str, str], shared: str = "") -> bytes:
    """A workbook of the sheets' rows as XML, by name."""
    parts = {
        "xl/workbook.xml": "<workbook><sheets>" + "".join(
            f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(sheets, 1))
        + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": "<Relationships>" + "".join(
            f'<Relationship Id="rId{i}" Type="{RELATIONSHIPS}/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(sheets) + 1)) + "</Relationships>",
        "xl/sharedStrings.xml": f"<sst>{shared}</sst>"}
    for i, rows in enumerate(sheets.values(), 1):
        parts[f"xl/worksheets/sheet{i}.xml"] = f"<worksheet><cols><col min=\"1\"/></cols><sheetData>{rows}</sheetData></worksheet>"
    return archive_of(parts)


class TestText(unittest.TestCase):

    def test_types(self):
        self.assertEqual(document_text("a.md", "﻿# Title\nčćž".encode()), "# Title\nčćž")
        self.assertEqual(document_text("a.csv", b"a,b\n1,2"), "a,b\n1,2")
        self.assertIsNone(document_text("a.png", b"\x89PNG"))
        self.assertEqual(document_text("report", b"<p>Hi</p>", "text/html"), "Hi")

    def test_html_keeps_the_visible_text(self):
        page = ("<html><head><title>T</title><style>p{}</style></head><body><h1>Head</h1>"
                "<script>var secret = 1;</script><p>One &amp; two</p><div>Three</div></body></html>")
        self.assertEqual(html_text(page), "Head\n\nOne & two\n\nThree")

    def test_docx(self):
        self.assertEqual(docx_text(docx("First &amp; one", "Second")), "First & one\nSecond")
        with self.assertRaises(TextError):
            document_text("a.docx", b"not a zip")

    def test_too_large(self):
        with patch("shared.utils.knowledge_text.MAX_FILE_BYTES", 10):
            with self.assertRaises(TextError):
                document_text("a.txt", b"x" * 11)


class TestOfficeText(unittest.TestCase):

    def test_pptx(self):
        data = pptx({1: ["Q&amp;A", "Second"], 2: ["", " "], 3: ["Last"]})
        self.assertEqual(document_text("deck.pptx", data), "Q&A\nSecond\n\nLast")

    def test_pptx_line_break_and_table(self):
        slide = ("<p:sld><a:p><a:r><a:t>One</a:t></a:r><a:br><a:rPr/></a:br><a:r><a:t>two</a:t></a:r></a:p>"
                 "<a:tbl><a:tr><a:tc><a:p><a:r><a:t>Cell</a:t></a:r></a:p></a:tc></a:tr></a:tbl></p:sld>")
        self.assertEqual(pptx_text(archive_of({"ppt/presentation.xml": "<p:presentation/>",
                                               "ppt/slides/slide1.xml": slide})), "One\ntwo\nCell")

    def test_pptx_slides_are_in_the_presentations_order(self):
        slides = {n: [f"Slide {n}"] for n in range(1, 13)}
        self.assertEqual(pptx_text(pptx(slides)).split("\n\n"), [f"Slide {n}" for n in range(1, 13)])
        moved = [12, *range(1, 12)]
        self.assertEqual(pptx_text(pptx(slides, moved)).split("\n\n"), [f"Slide {n}" for n in moved])

    def test_pptx_without_a_list_of_slides_goes_by_number(self):
        parts = {f"ppt/slides/slide{n}.xml": f"<a:p><a:t>Slide {n}</a:t></a:p>" for n in (10, 1, 11, 9, 2)}
        text = pptx_text(archive_of({"ppt/presentation.xml": "<p:presentation/>", **parts}))
        self.assertEqual(text.split("\n\n"), [f"Slide {n}" for n in (1, 2, 9, 10, 11)])

    def test_xlsx(self):
        shared = ("<si><t>Item</t></si><si/><si><r><t>Bl</t></r><r><t xml:space=\"preserve\">ue &lt;1&gt;</t></r>"
                  "<rPh><t>phonetic</t></rPh></si>")
        first = ('<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="inlineStr"><is><t>Price</t></is></c></row>'
                 '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" s="1"/><c r="C2"><f>SUM(1,2)</f><v>3</v></c>'
                 '<c r="D2" t="b"><v>1</v></c><c r="E2" t="str"><f>A1</f><v>a&#10;b</v></c></row>'
                 '<row r="3"><c r="A3" s="1"/></row>')
        data = xlsx({"Stock &amp; co": first, "Empty": "", "Last": '<row><c><v>7</v></c></row>'}, shared)
        self.assertEqual(document_text("book.xlsx", data),
                         "Stock & co\nItem\tPrice\nBlue <1>\t\t3\tTRUE\ta b\n\nEmpty\n\nLast\n7")

    def test_xlsx_keeps_the_place_of_a_cell_left_out(self):
        """Excel doesn't write an empty cell that has no style."""
        def row(*references):
            return "<row>" + "".join(f'<c r="{r}" t="inlineStr"><is><t>{r}</t></is></c>' for r in references) + "</row>"
        for references, line in ((("A1", "C1"), "A1\t\tC1"), (("B2",), "\tB2"), (("Z3", "AB3"), "\t" * 25 + "Z3\t\tAB3"),
                                 (("XFD4",), "\t" * 16383 + "XFD4"),
                                 (("A5", "XFE5", "ZZZZ5", "5", "A5"), "A5\tXFE5\tZZZZ5\t5\tA5")):  # no valid place: next to the last
            with self.subTest(references=references):
                self.assertEqual(xlsx_text(xlsx({"S": row(*references)})), "S\n" + line)

    def test_xlsx_with_a_namespace_prefix(self):
        """As the Open XML SDK writes it."""
        data = archive_of({
            "xl/workbook.xml": '<x:workbook><x:sheets><x:sheet name="S" sheetId="1" r:id="R1"/></x:sheets></x:workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Target="/xl/worksheets/a.xml" Id="R1"/></Relationships>',
            "xl/worksheets/a.xml": '<x:row><x:c t="s"><x:v>9</x:v></x:c><x:c><x:v>1</x:v></x:c></x:row>'})
        self.assertEqual(xlsx_text(data), "S\n\t1")

    def test_an_entity_is_not_expanded(self):
        data = xlsx({"S": '<row><c t="str"><v>&boom;</v></c></row>'},
                    '<!DOCTYPE x [<!ENTITY boom "expanded">]>')
        self.assertEqual(xlsx_text(data), "S\n&boom;")

    def test_a_file_that_cannot_be_read(self):
        good = pptx({1: ["Text"]})
        for name, data in (("a.pptx", b"not a zip"), ("a.xlsx", b"not a zip"), ("a.pptx", docx("Word")),
                           ("a.xlsx", docx("Word")), ("a.pptx", good[:len(good) // 2]),
                           ("a.pptx", good.replace(b"PK\x03\x04", b"PK\x00\x00"))):
            with self.subTest(name=name, size=len(data)), self.assertRaises(TextError):
                document_text(name, data)

    def test_the_unpacked_limit_is_over_all_parts(self):
        slides, sheets = pptx({1: ["a" * 600], 2: ["b" * 600]}), xlsx({"A": " " * 600, "B": " " * 600})
        with patch("shared.utils.knowledge_text.MAX_OFFICE_XML_BYTES", 1200), \
                patch("zipfile.ZipFile.read", side_effect=AssertionError("read before the check")):
            for name, data in (("a.pptx", slides), ("a.xlsx", sheets)):
                with self.subTest(name=name), self.assertRaisesRegex(TextError, "too large"):
                    document_text(name, data)

    def test_a_string_repeated_in_every_cell_stops_at_the_texts_limit(self):
        rows = '<row><c t="s"><v>0</v></c></row>' * 1000
        with patch("shared.utils.knowledge_text.MAX_CHARS", 5000):
            self.assertLessEqual(len(xlsx_text(xlsx({"S": rows}, f"<si><t>{'x' * 1000}</t></si>"))), 5010)

    def test_a_string_repeated_in_one_row_stops_at_the_texts_limit(self):
        started = time.monotonic()
        for string in ("ab " * 300_000, " " * 1_000_000):
            data = xlsx({"S": '<row>' + '<c t="s"><v>0</v></c>' * 20_000 + '</row>'}, f"<si><t>{string}</t></si>")
            self.assertLessEqual(len(xlsx_text(data)), 1_000_010)
        self.assertLess(time.monotonic() - started, 20)

    def test_mime_types(self):
        office = "application/vnd.openxmlformats-officedocument."
        self.assertEqual(document_text("deck", pptx({1: ["Hi"]}), office + "presentationml.presentation"), "Hi")
        self.assertEqual(document_text("book", xlsx({"S": ""}), office + "spreadsheetml.sheet"), "S")


class TestSettings(unittest.TestCase):

    def test_each_kind(self):
        check = knowledge_sync.checked_settings
        self.assertEqual(check("upload", {"x": 1}, {"y": 2}, 1), ({}, {}))
        self.assertEqual(check("site", {"url": "https://docs.example.com/guide", "max_pages": 10,
                                        "path_prefix": "/guide"}, None, 1),
                         ({"url": "https://docs.example.com/guide", "max_pages": 10, "path_prefix": "/guide"}, {}))
        config, credentials = check("gdrive", {"folder_id": "1AbC_d-9"},
                                    {"service_account_json": json.dumps(SERVICE_ACCOUNT)}, 1)
        self.assertEqual((config, json.loads(credentials["service_account_json"])),
                         ({"folder_id": "1AbC_d-9"}, SERVICE_ACCOUNT))
        self.assertEqual(check("s3", {"bucket": "docs", "prefix": "kb/"}, {"access_key_id": "AK",
                                                                           "secret_access_key": "S"}, 1),
                         ({"bucket": "docs", "prefix": "kb/"}, {"access_key_id": "AK", "secret_access_key": "S"}))

    def test_what_is_refused(self):
        check = knowledge_sync.checked_settings
        for kind, config, credentials in (
                ("ftp", {}, {}),
                ("site", {"url": "file:///etc/passwd"}, {}),
                ("site", {"url": "https://a.example", "max_pages": 0}, {}),
                ("site", {"url": "https://a.example", "path_prefix": "docs"}, {}),
                ("gdrive", {"folder_id": "x' or '1'='1"}, {"service_account_json": json.dumps(SERVICE_ACCOUNT)}),
                ("gdrive", {"folder_id": "abc"}, {}),
                ("gdrive", {"folder_id": "abc"}, {"service_account_json": '{"type": "user"}'}),
                ("s3", {"bucket": "b"}, {"access_key_id": "AK"}),
        ):
            with self.subTest(kind=kind, config=config), self.assertRaises(SourceError):
                check(kind, config, credentials, 1)

    def test_an_edit_keeps_the_stored_credentials(self):
        stored = {"access_key_id": "AK", "secret_access_key": "S"}
        self.assertEqual(knowledge_sync.checked_settings("s3", {"bucket": "b"}, None, 1, stored)[1], stored)

    def test_private_addresses_outside_the_default_workspace(self):
        with patch.dict(os.environ, {"OUTBOUND_ALLOW_PRIVATE_NETWORK": "false",
                                     "BROWSER_ALLOW_PRIVATE_NETWORK": "true"}):
            for kind, config, credentials in (
                    ("site", {"url": "http://127.0.0.1:8000/"}, {}),
                    ("s3", {"bucket": "b", "endpoint_url": "http://127.0.0.1:9000"},
                     {"access_key_id": "AK", "secret_access_key": "S"})):
                with self.subTest(kind=kind):
                    with self.assertRaises(SourceError):
                        knowledge_sync.checked_settings(kind, config, credentials, 2)
                    knowledge_sync.checked_settings(kind, config, credentials, DEFAULT_WORKSPACE_ID)

    def test_a_site_on_the_servers_network_needs_the_browsers_permission(self):
        # In the default workspace too: the crawl follows the browser's rule (#555, 2.6)
        site = {"url": "http://127.0.0.1:8000/"}
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "false"}):
            with self.assertRaises(SourceError):
                knowledge_sync.checked_settings("site", site, None, DEFAULT_WORKSPACE_ID)
            # An S3 endpoint follows the workspace's outbound rule
            knowledge_sync.checked_settings("s3", {"bucket": "b", "endpoint_url": "http://127.0.0.1:9000"},
                                            {"access_key_id": "AK", "secret_access_key": "S"}, DEFAULT_WORKSPACE_ID)

    def test_a_url_with_a_user_or_password(self):
        # It would be shown, exported and copied with the source's settings
        for kind, config in (("site", {"url": "https://reader:secret@docs.example.com/"}),
                             ("s3", {"bucket": "b", "endpoint_url": "https://key:secret@s3.example.com"}),
                             ("site", {"url": "https://reader@docs.example.com/"})):
            with self.subTest(config=config), self.assertRaises(SourceError):
                knowledge_sync.checked_settings(kind, config, {"access_key_id": "AK", "secret_access_key": "S"}, 1)

    def test_schedule(self):
        self.assertIsNone(knowledge_sync.checked_schedule(""))
        self.assertEqual(knowledge_sync.checked_schedule(" 0 3 * * * "), "0 3 * * *")
        with self.assertRaises(SourceError):
            knowledge_sync.checked_schedule("every day")
        self.assertEqual(knowledge_sync.next_run("0 3 * * *", datetime(2026, 12, 7, 3, 0)), datetime(2026, 12, 8, 3, 0))
        self.assertEqual(knowledge_sync.next_run("*/15 * * * *", datetime(2026, 12, 7, 3, 1)),
                         datetime(2026, 12, 7, 3, 15))
        self.assertIsNone(knowledge_sync.next_run(None))


class TestCrawl(unittest.TestCase):

    def site(self, pages: Dict[str, tuple], redirects: Optional[Dict[str, str]] = None):
        fetched = []

        def fetch(url: str) -> Optional[Page]:
            fetched.append(url)
            final = (redirects or {}).get(url, url)
            if final not in pages:
                return None
            text, links = pages[final]
            return Page(url=final, title=final.rsplit("/", 1)[-1] or "home", text=text, links=links)
        return fetch, fetched

    def test_one_host_within_the_path(self):
        fetch, fetched = self.site({
            "https://a.example/docs/": ("Home", ["/docs/one#top", "two", "https://b.example/docs/x",
                                                 "/blog/post", "/docs/logo.png", "mailto:x@a.example"]),
            "https://a.example/docs/one": ("One", ["/docs/"]),
            "https://a.example/docs/two": ("", ["/docs/three"]),
            "https://a.example/docs/three": ("Three", []),
        })
        entries = list(knowledge_sync.crawl("https://a.example/docs/", 10, fetch, "/docs"))
        self.assertEqual([e.external_id for e in entries],
                         ["https://a.example/docs/", "https://a.example/docs/one", "https://a.example/docs/three"])
        self.assertEqual(entries[1].read(), "One")
        self.assertNotIn("https://b.example/docs/x", fetched)
        self.assertNotIn("https://a.example/blog/post", fetched)
        self.assertNotIn("https://a.example/docs/logo.png", fetched)

    def test_at_most_max_pages(self):
        pages = {f"https://a.example/{i}": (f"Page {i}", [f"/{i + 1}"]) for i in range(20)}
        pages["https://a.example/"] = ("Home", ["/0"])
        fetch, _ = self.site(pages)
        self.assertEqual(len(list(knowledge_sync.crawl("https://a.example/", 5, fetch))), 5)

    def test_the_start_may_redirect_to_another_host_and_then_stays_there(self):
        fetch, _ = self.site({
            "https://www.a.example/": ("Home", ["/about", "https://a.example/old"]),
            "https://www.a.example/about": ("About", ["https://evil.example/"]),
        }, redirects={"https://a.example/": "https://www.a.example/",
                      "https://www.a.example/about": "https://www.a.example/about"})
        entries = list(knowledge_sync.crawl("https://a.example", 10, fetch))
        self.assertEqual([e.external_id for e in entries], ["https://www.a.example/", "https://www.a.example/about"])


class FakeDrive:
    """files().list / export / get_media of Drive's API, over a dict of folders."""

    def __init__(self, folders: Dict[str, List[dict]], contents: Dict[str, bytes]):
        self.folders, self.contents, self.reads = folders, contents, []

    def files(self):
        return self

    def list(self, q: str, **kwargs):
        parent = q.split("'")[1]
        return MagicMock(execute=lambda: {"files": self.folders.get(parent, [])})

    def export(self, fileId: str, mimeType: str):
        self.reads.append(fileId)
        return MagicMock(execute=lambda: self.contents[fileId])

    def get_media(self, fileId: str):
        self.reads.append(fileId)
        return fileId


class FakeDownloader:
    def __init__(self, buffer, request):
        buffer.write(FakeDownloader.drive.contents[request])

    def next_chunk(self):
        return None, True


class TestDrive(unittest.TestCase):

    def test_a_folder_and_its_subfolders(self):
        drive = FakeDrive({
            "root": [
                {"id": "doc", "name": "Policy", "mimeType": "application/vnd.google-apps.document",
                 "modifiedTime": "t1", "webViewLink": "https://docs.google.com/doc"},
                {"id": "sub", "name": "Sub", "mimeType": "application/vnd.google-apps.folder"},
                {"id": "img", "name": "a.png", "mimeType": "image/png"},
            ],
            "sub": [{"id": "word", "name": "Notes.docx", "mimeType":
                     "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                     "modifiedTime": "t2", "size": "100"}],
        }, {"doc": b"Refunds take five days.", "word": docx("Notes here")})
        FakeDownloader.drive = drive
        entries = list(knowledge_sync.drive_entries(drive, "root"))
        self.assertEqual([(e.external_id, e.title, e.version) for e in entries],
                         [("doc", "Policy", "t1"), ("word", "Notes.docx", "t2")])
        with patch("googleapiclient.http.MediaIoBaseDownload", FakeDownloader):
            self.assertEqual([e.read() for e in entries], ["Refunds take five days.", "Notes here"])


class TestS3(unittest.TestCase):

    def test_the_objects_under_the_prefix(self):
        client = MagicMock()
        client.get_paginator.return_value.paginate.return_value = [{"Contents": [
            {"Key": "kb/", "Size": 0},
            {"Key": "kb/a.md", "Size": 5, "ETag": '"e1"'},
            {"Key": "kb/b.bin", "Size": 5, "ETag": '"e2"'},
            {"Key": "kb/big.txt", "Size": 10 ** 9, "ETag": '"e3"'},
        ]}]
        client.get_object.return_value = {"Body": io.BytesIO(b"# Doc")}
        entries = list(knowledge_sync.s3_entries(client, {"bucket": "docs", "prefix": "kb/"}))
        self.assertEqual([(e.external_id, e.version, e.url) for e in entries],
                         [("kb/a.md", "e1", "s3://docs/kb/a.md"), ("kb/big.txt", "e3", "s3://docs/kb/big.txt")])
        client.get_paginator.return_value.paginate.assert_called_with(Bucket="docs", Prefix="kb/")
        self.assertEqual(entries[0].read(), "# Doc")
        with self.assertRaises(TextError):
            entries[1].read()


class _Database:
    """The tests' database, and a source in the default workspace's project."""

    def setUp(self):
        self.session = get_database_client().get_session()
        self.addCleanup(self.session.close)
        self.project_id = self.session.query(Project.id).filter_by(workspace_id=DEFAULT_WORKSPACE_ID).order_by(
            Project.id).first()[0]
        for model in (KnowledgeChunk, KnowledgeDocument, KnowledgeSource):
            self.session.query(model).delete()
        self.session.execute(knowledge_store.text("DELETE FROM knowledge_chunks_fts"))
        self.session.commit()
        env = patch.dict(os.environ, {"KNOWLEDGE_EMBEDDING_MODEL": "off"})
        env.start()
        self.addCleanup(env.stop)

    def source(self, kind: str = "s3", **fields) -> KnowledgeSource:
        source = KnowledgeSource(workspace_id=DEFAULT_WORKSPACE_ID, project_id=self.project_id, kind=kind,
                                 name=fields.pop("name", "Docs"), status="idle", **fields)
        self.session.add(source)
        self.session.commit()
        return source

    def fresh(self, source_id: int) -> KnowledgeSource:
        self.session.expire_all()
        return self.session.get(KnowledgeSource, source_id)

    def documents(self, source_id: int) -> Dict[str, Optional[str]]:
        self.session.expire_all()
        return {d.external_id: d.version for d in self.session.query(KnowledgeDocument).filter_by(source_id=source_id)}


def listing(*items: tuple, fail_after: Optional[int] = None):
    """A fake listing: (id, version, text) items; text may be a TextError."""
    def entries(source):
        def generate():
            for i, (external_id, version, content) in enumerate(items):
                if fail_after is not None and i == fail_after:
                    raise ConnectionError("the listing broke")

                def read(content=content):
                    if isinstance(content, Exception):
                        raise content
                    return content
                yield Entry(external_id=external_id, title=external_id, url=None, version=version, read=read)
        return generate()
    return patch.object(knowledge_sync, "_entries", side_effect=entries)


class TestSync(_Database, unittest.TestCase):

    def test_added_unchanged_updated_and_removed(self):
        source = self.source()
        with listing(("a.md", "1", "Alpha"), ("b.md", "1", "Beta"), ("c.md", "1", "Gamma")):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual((report["status"], report["added"]), ("ok", 3))
        with listing(("a.md", "1", "Alpha"), ("b.md", "2", "Beta two"), ("d.md", None, "Delta")):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual({k: report[k] for k in ("added", "updated", "unchanged", "removed")},
                         {"added": 1, "updated": 1, "unchanged": 1, "removed": 1})
        self.assertEqual(self.documents(source.id), {"a.md": "1", "b.md": "2", "d.md": None})
        source = self.fresh(source.id)
        self.assertEqual((source.status, source.error, source.sync_started_at), ("ok", None, None))
        self.assertIsNotNone(source.last_sync_at)
        self.assertEqual([r["title"] for r in knowledge_store.search(
            self.session, DEFAULT_WORKSPACE_ID, self.project_id, "beta")], ["b.md"])

    def test_a_listing_that_breaks_removes_nothing(self):
        source = self.source()
        with listing(("a.md", "1", "Alpha"), ("b.md", "1", "Beta")):
            knowledge_sync.sync_source(source.id)
        with listing(("a.md", "2", "Alpha two"), ("b.md", "1", "Beta"), fail_after=1):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual(report["status"], "error")
        self.assertEqual(self.documents(source.id), {"a.md": "2", "b.md": "1"})
        self.assertEqual(self.fresh(source.id).error, "the listing broke")

    def test_a_file_that_cant_be_read_is_skipped_and_said(self):
        source = self.source()
        with listing(("a.md", "1", "Alpha"), ("b.pdf", "1", TextError("it could not be read")), ("c.md", "1", "")):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual((report["status"], report["skipped"]), ("ok", ["b.pdf (it could not be read)"]))
        self.assertEqual(self.documents(source.id), {"a.md": "1"})
        self.assertEqual(self.fresh(source.id).error, "1 skipped: b.pdf (it could not be read)")

    def test_one_sync_at_a_time(self):
        source = self.source()
        self.assertTrue(knowledge_sync.claim(self.session, source.id))
        self.assertFalse(knowledge_sync.claim(self.session, source.id))
        self.assertEqual(knowledge_sync.sync_source(source.id), {"status": "busy"})
        # A claim left by a sync that died is taken over
        self.session.query(KnowledgeSource).filter_by(id=source.id).update(
            {"sync_started_at": knowledge_sync._now() - timedelta(hours=3)})
        self.session.commit()
        with listing(("a.md", "1", "Alpha")):
            self.assertEqual(knowledge_sync.sync_source(source.id)["status"], "ok")

    def test_the_schedule(self):
        due = self.source(name="due", schedule="0 3 * * *", next_sync_at=datetime(2026, 1, 1),
                          credentials=json.dumps({"access_key_id": "AK", "secret_access_key": "S"}))
        later = self.source(name="later", schedule="0 3 * * *", next_sync_at=datetime(2999, 1, 1))
        unscheduled = self.source(name="manual")
        with listing(("a.md", "1", "Alpha")):
            self.assertEqual(knowledge_sync.run_due(), 1)
        self.assertEqual(self.fresh(due.id).status, "ok")
        self.assertGreater(self.fresh(due.id).next_sync_at, datetime(2026, 1, 1))
        self.assertEqual((self.fresh(later.id).status, self.fresh(unscheduled.id).status), ("idle", "idle"))

    def test_a_source_without_its_key_keeps_no_schedule(self):
        # Sync now on a source that arrived from another workspace: it waits for its key
        source = self.source(name="waits", schedule="0 3 * * *", next_sync_at=None)
        report = knowledge_sync.sync_source(source.id)
        self.assertEqual((report["status"], report["error"]), ("error", "the source has no access key"))
        self.assertIsNone(self.fresh(source.id).next_sync_at)

    def test_a_long_sync_renews_its_claim(self):
        source = self.source()
        old = knowledge_sync._now() - timedelta(hours=1)
        self.assertTrue(knowledge_sync.claim(self.session, source.id))
        self.session.query(KnowledgeSource).filter_by(id=source.id).update({"sync_started_at": old})
        self.session.commit()
        seen = []

        def read_claim():
            other = get_database_client().get_session()
            try:
                seen.append(other.get(KnowledgeSource, source.id).sync_started_at)
            finally:
                other.close()
            return "Beta"
        items = [Entry("a.md", "a.md", None, "1", lambda: "Alpha"), Entry("b.md", "b.md", None, "1", read_claim)]
        with patch.object(knowledge_sync, "HEARTBEAT", timedelta(0)), \
                patch.object(knowledge_sync, "_entries", return_value=iter(items)):
            self.assertEqual(knowledge_sync.sync_source(source.id, claimed=True)["status"], "ok")
        self.assertGreater(seen[0], old)

    def test_a_source_deleted_while_it_syncs_leaves_nothing(self):
        source = self.source()
        source_id = source.id

        def delete_the_project_knowledge():
            other = get_database_client().get_session()
            try:
                knowledge_store.delete_project_knowledge(other, self.project_id)
                other.commit()
            finally:
                other.close()
            return "Beta"
        items = [Entry("a.md", "a.md", None, "1", lambda: "Alpha"),
                 Entry("b.md", "b.md", None, "1", delete_the_project_knowledge),
                 Entry("c.md", "c.md", None, "1", lambda: "Gamma")]
        with patch.object(knowledge_sync, "HEARTBEAT", timedelta(0)), \
                patch.object(knowledge_sync, "_entries", return_value=iter(items)):
            report = knowledge_sync.sync_source(source_id)
        self.assertEqual(report["status"], "error")
        self.session.expire_all()
        for model in (KnowledgeDocument, KnowledgeChunk):
            self.assertEqual(self.session.query(model).filter_by(source_id=source_id).count(), 0)

    def test_s3_connects_where_the_workspace_may(self):
        source = self.source()
        rules = []

        class Pinned:
            def __init__(self, allow_internal):
                rules.append(allow_internal)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        with patch.object(knowledge_sync, "pinned_connections", Pinned), listing(("a.md", "1", "Alpha")):
            knowledge_sync.sync_source(source.id)
        self.assertEqual(rules, [True])  # the default workspace's own network is allowed

    def test_a_closed_workspace_isnt_synced(self):
        source = self.source()
        with patch("shared.utils.workspaces.project_is_open", return_value=False), listing(("a.md", "1", "A")):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual(report["status"], "error")
        self.assertEqual(self.documents(source.id), {})

    def test_naming_a_model_embeds_in_the_sync(self):
        source = self.source(kind="upload")
        knowledge_sync.add_upload(self.session, source, "notes.txt", b"Some notes")
        self.session.commit()
        source.embedding_model = "test/embedder"
        self.session.commit()
        with patch("shared.utils.embedding_service.embed_texts", return_value=[[1.0, 0.0]]):
            report = knowledge_sync.sync_source(source.id)
        self.assertEqual((report["status"], report["embedded"]), ("ok", 1))
        # An upload source keeps its documents: the sync lists nothing
        self.assertEqual(self.documents(source.id), {"notes.txt": None})

    def test_an_upload(self):
        source = self.source(kind="upload")
        document, changed = knowledge_sync.add_upload(self.session, source, "../dir/Notes.docx",
                                                      docx("Line one", "Line two"))
        self.assertEqual((document.external_id, changed), ("Notes.docx", True))
        for name, data in (("a.png", b"x"), ("empty.txt", b"  ")):
            with self.subTest(name=name), self.assertRaises(SourceError):
                knowledge_sync.add_upload(self.session, source, name, data)


class TestRoutes(_Database, unittest.TestCase):

    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(router)
        as_caller(app, "admin", True)
        self.client = TestClient(app)
        self.audit = patch("shared.utils.audit_service.log").start()
        self.started = patch.object(knowledge_sync, "start_sync").start()
        self.addCleanup(patch.stopall)

    def create(self, **body) -> Dict[str, Any]:
        response = self.client.post("/dashboard/api/knowledge/sources", json={
            "project_id": self.project_id, "name": "Docs", **body})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_credentials_are_written_and_never_read(self):
        made = self.create(kind="s3", config={"bucket": "docs"},
                           credentials={"access_key_id": "AK", "secret_access_key": "SECRET"}, schedule="0 3 * * *")
        self.assertTrue(made["has_credentials"])
        self.assertIsNotNone(made["next_sync_at"])
        for response in (self.client.get(f"/dashboard/api/knowledge/sources/{made['id']}"),
                         self.client.get("/dashboard/api/knowledge/sources"),
                         self.client.put(f"/dashboard/api/knowledge/sources/{made['id']}",
                                         json={"config": {"bucket": "docs", "prefix": "kb/"}})):
            self.assertEqual(response.status_code, 200, response.text)
            self.assertNotIn("SECRET", response.text)
        # Stored encrypted where a key is set, kept by an edit that leaves them out
        self.session.expire_all()
        stored = self.session.get(KnowledgeSource, made["id"])
        self.assertEqual(json.loads(stored.credentials)["secret_access_key"], "SECRET")
        self.assertEqual(json.loads(stored.config), {"bucket": "docs", "prefix": "kb/"})
        self.assertNotIn("SECRET", json.dumps([c.kwargs for c in self.audit.call_args_list], default=str))

    def test_what_is_refused(self):
        for body, status in (({"kind": "site", "config": {"url": "ftp://x"}}, 400),
                             ({"kind": "upload", "schedule": "nope"}, 400),
                             ({"kind": "upload", "project_id": 999999}, 404),
                             ({"kind": "upload", "name": ""}, 400)):
            with self.subTest(body=body):
                response = self.client.post("/dashboard/api/knowledge/sources",
                                            json={"project_id": self.project_id, "name": "Docs", **body})
                self.assertEqual(response.status_code, status, response.text)

    def test_upload_sync_documents_search_and_delete(self):
        made = self.create(kind="upload")
        path = f"/dashboard/api/knowledge/sources/{made['id']}"
        uploaded = self.client.post(f"{path}/files", files={"file": ("refunds.md", b"Refunds take five days.")})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        refused = self.client.post(f"{path}/files", files={"file": ("a.png", b"x")})
        self.assertEqual(refused.status_code, 400)
        self.assertEqual(refused.json()["detail"].count("a.png"), 1, refused.json()["detail"])
        documents = self.client.get(f"{path}/documents").json()
        self.assertEqual([(d["title"], d["chunks"]) for d in documents["documents"]], [("refunds.md", 1)])

        found = self.client.post("/dashboard/api/knowledge/search",
                                 json={"project_id": self.project_id, "query": "refunds"}).json()
        self.assertEqual([r["title"] for r in found["results"]], ["refunds.md"])

        self.assertEqual(self.client.post(f"{path}/sync").status_code, 202)
        self.started.assert_called_once_with(made["id"])
        self.assertEqual(self.client.post(f"{path}/sync").status_code, 409)
        self.assertEqual(self.client.delete(path).status_code, 409)
        self.session.query(KnowledgeSource).filter_by(id=made["id"]).update({"status": "ok"})
        self.session.commit()

        document_id = documents["documents"][0]["id"]
        self.assertEqual(self.client.delete(f"{path}/documents/{document_id}").status_code, 200)
        self.assertEqual(self.client.get(f"{path}/documents").json()["total"], 0)
        self.assertEqual(self.client.delete(path).status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 404)
        actions = [c.args[1] for c in self.audit.call_args_list]
        self.assertEqual(actions, ["knowledge_source.create", "knowledge_source.upload", "knowledge_source.sync",
                                   "knowledge_source.delete_document", "knowledge_source.delete"])

    def test_a_new_embedding_model_starts_a_sync(self):
        made = self.create(kind="upload")
        response = self.client.put(f"/dashboard/api/knowledge/sources/{made['id']}",
                                   json={"embedding_model": "ollama/nomic-embed-text"})
        self.assertEqual(response.json()["effective_embedding_model"], "ollama/nomic-embed-text")
        self.started.assert_called_once_with(made["id"])

    def test_another_workspaces_source_is_a_404(self):
        other = self.session.query(Workspace.id).filter(Workspace.id != DEFAULT_WORKSPACE_ID).first()
        source = self.source(kind="upload")
        source.workspace_id = (other[0] if other else 999)
        self.session.commit()
        for method in ("get", "delete"):
            self.assertEqual(getattr(self.client, method)(f"/dashboard/api/knowledge/sources/{source.id}").status_code,
                             404)


class _Site(BaseHTTPRequestHandler):
    """A site on this machine. Every request is noted with the address it reached."""
    PAGES = {"/": '<a href="/a">A</a><a href="/b.png">img</a><a href="http://elsewhere.invalid/">x</a>Home page',
             "/a": "<title>Page A</title><p>About refunds</p>"}
    # Where /reach leads, past the crawl's host: set per test
    inside = ""

    def do_GET(self):
        self.server.hits.append(f"{self.connection.getsockname()[0]} {self.path}")
        moved = {"/old": "/", "/jump": f"{self.inside}/jumped", "/script.js": f"{self.inside}/script"}.get(self.path)
        if moved:
            self.send_response(302)
            self.send_header("Location", moved)
            self.end_headers()
            return
        body = self.PAGES.get(self.path)
        if self.path == "/reach":
            # A page that leads the crawl to the server's network every way a page can
            body = (f'<p>Reach</p><a href="/jump">a redirect</a><a href="{self.inside}/linked">a link</a>'
                    f'<script src="/script.js"></script><script>fetch("{self.inside}/fetched");'
                    f'try {{ new WebSocket("{self.inside.replace("http", "ws")}/socket") }} catch (e) {{}}'
                    f'navigator.serviceWorker && navigator.serviceWorker.register("/sw.js");</script>')
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((body or "").encode())

    def log_message(self, *args):
        pass


def _serve(host: str) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, 0), _Site)
    server.hits = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class TestBrowserCrawl(unittest.TestCase):
    """The real browser on a local site, where Playwright's Chromium is installed."""

    def setUp(self):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                p.chromium.launch().close()
        except Exception as e:
            if os.getenv("MATE_BROWSER_TESTS"):
                raise  # CI's browser job has it: a skip there would hide a broken crawl
            self.skipTest(f"no Chromium for Playwright: {e}")
        self.server = _serve("127.0.0.1")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"

    def crawl(self, workspace_id: int, start: str = "") -> List[Entry]:
        result: List[Entry] = []

        def run():  # Playwright's sync API wants a thread without an event loop
            with knowledge_sync.BrowserFetcher(workspace_id) as fetch:
                result.extend(knowledge_sync.crawl(self.base + start, 10, fetch))
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(90)
        return result

    def test_the_browsers_permission_lets_the_default_workspace_crawl_a_local_site(self):
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "true"}):
            entries = self.crawl(DEFAULT_WORKSPACE_ID, "old")  # a redirect to the home page
        self.assertEqual([(e.external_id, e.title) for e in entries],
                         [(self.base, self.base), (self.base + "a", "Page A")])
        self.assertIn("About refunds", entries[1].read())

    def test_without_it_no_workspace_reaches_the_servers_network(self):
        # The default workspace included (#555, 2.6)
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "false"}):
            self.assertEqual(self.crawl(DEFAULT_WORKSPACE_ID), [])
        self.assertEqual(self.server.hits, [])

    def test_another_workspace_cant_reach_the_servers_network(self):
        with patch.dict(os.environ, {"OUTBOUND_ALLOW_PRIVATE_NETWORK": "false",
                                     "BROWSER_ALLOW_PRIVATE_NETWORK": "true"}):
            self.assertEqual(self.crawl(2), [])
        self.assertEqual(self.server.hits, [])

    def test_a_page_cant_lead_the_crawl_to_the_servers_network(self):
        # 127.0.0.2 stands for the server's network, 127.0.0.1 for the internet: a redirect
        # of the page or of a script, a link, a fetch, a WebSocket and a service worker
        # all reach for it, and none gets there
        try:
            inside = _serve("127.0.0.2")
        except OSError as e:
            self.skipTest(f"no 127.0.0.2 here: {e}")
        self.addCleanup(inside.server_close)
        self.addCleanup(inside.shutdown)
        _Site.inside = f"http://127.0.0.2:{inside.server_address[1]}"
        self.addCleanup(setattr, _Site, "inside", "")
        with patch.dict(os.environ, {"BROWSER_ALLOW_PRIVATE_NETWORK": "false"}), \
                patch("shared.utils.outbound.is_internal_address", side_effect=lambda ip: ip == "127.0.0.2"):
            entries = self.crawl(DEFAULT_WORKSPACE_ID, "reach")
        self.assertEqual([e.external_id for e in entries], [self.base + "reach"])
        self.assertEqual(inside.hits, [])
        self.assertIn("127.0.0.1 /script.js", self.server.hits)


class TestPage(unittest.TestCase):
    """The Knowledge page: admins only, with the projects of the caller's workspace."""

    def setUp(self):
        from pathlib import Path
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        from starlette.middleware.sessions import SessionMiddleware
        from shared.utils.dashboard.dashboard_server import DashboardServer
        from shared.utils.models import Base
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine, tables=[Workspace.__table__, Project.__table__])
        session = sessionmaker(bind=engine)()
        session.add_all([Workspace(id=2, name="Other", slug="other"),
                         Project(name="Ours", workspace_id=1), Project(name="Theirs", workspace_id=2)])
        session.commit()
        session.close()
        db = MagicMock()
        db.get_session.side_effect = sessionmaker(bind=engine)
        patcher = patch("shared.utils.database_client.get_database_client", return_value=db)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = FastAPI()
        app.add_middleware(SessionMiddleware, secret_key="test")
        server = DashboardServer(app, Path(__file__).resolve().parent.parent.parent)
        server.db_client = db
        self.admin = True
        as_caller(app, "admin", lambda: self.admin, workspace_id=1)
        self.client = TestClient(app)

    def test_the_page_lists_the_workspaces_projects(self):
        page = self.client.get("/dashboard/knowledge")
        self.assertEqual(page.status_code, 200)
        for shown in ("Add source", "/static/js/knowledge-page.js", 'href="/dashboard/knowledge"', ">Ours<", "25 MB"):
            self.assertIn(shown, page.text)
        self.assertNotIn("Theirs", page.text)

    def test_only_an_admin(self):
        self.admin = False
        page = self.client.get("/dashboard/knowledge", follow_redirects=False)
        self.assertEqual((page.status_code, page.headers["location"]), (302, "/dashboard/workroom"))


if __name__ == "__main__":
    unittest.main()

"""
The text of a file for the knowledge store: an upload, a Drive file, an S3 object.

Plain text, Markdown, CSV and JSON are decoded; HTML is stripped to its text; a PDF
is read by pdf_text (in a process of its own); a DOCX is read from its
word/document.xml with a pattern, never an XML parser, so no entity is expanded.
Another type has no text (None), and the sync skips it.
"""

import html
import io
import os
import re
import zipfile
from html.parser import HTMLParser
from typing import Optional

from .pdf_text import PdfError, pdf_text

# A file larger than this is skipped
MAX_FILE_BYTES = 25 * 1024 * 1024
# A document's text is cut here, as a PDF's is
MAX_CHARS = 1_000_000
# word/document.xml, unpacked, at most
MAX_DOCX_XML_BYTES = 50 * 1024 * 1024

TEXT_TYPES = (".txt", ".md", ".markdown", ".csv", ".json", ".log", ".rst")
HTML_TYPES = (".html", ".htm")
EXTENSIONS = TEXT_TYPES + HTML_TYPES + (".pdf", ".docx")

_MIME_EXTENSIONS = {
    "text/plain": ".txt", "text/markdown": ".md", "text/csv": ".csv", "application/json": ".json",
    "text/html": ".html", "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
}


class TextError(Exception):
    """Why a file of a known type has no text, in words for the source's error."""


def extension_of(name: str, mime_type: Optional[str] = None) -> str:
    """The file's type as an extension: its name's, else its MIME type's."""
    extension = os.path.splitext(name or "")[1].lower()
    if extension in EXTENSIONS:
        return extension
    return _MIME_EXTENSIONS.get((mime_type or "").split(";")[0].strip().lower(), extension)


def supported(name: str, mime_type: Optional[str] = None) -> bool:
    return extension_of(name, mime_type) in EXTENSIONS


def document_text(name: str, data: bytes, mime_type: Optional[str] = None) -> Optional[str]:
    """The file's text; None for a type the store doesn't read. TextError when a file of
    a known type is too large or can't be read."""
    extension = extension_of(name, mime_type)
    if extension not in EXTENSIONS:
        return None
    if len(data) > MAX_FILE_BYTES:
        raise TextError(f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    if extension in TEXT_TYPES:
        text = _decode(data)
    elif extension in HTML_TYPES:
        text = html_text(_decode(data))
    elif extension == ".pdf":
        try:
            text = pdf_text(data, max_bytes=MAX_FILE_BYTES)
        except PdfError as e:
            raise TextError(str(e)) from None
    else:
        text = docx_text(data)
    return text[:MAX_CHARS].strip()


def _decode(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


class _Text(HTMLParser):
    _SKIP = {"script", "style", "noscript", "template", "svg", "head"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
              "article", "header", "footer", "pre", "blockquote", "table", "ul", "ol", "dd", "dt"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def html_text(markup: str) -> str:
    """The visible text of an HTML page, a paragraph a line."""
    parser = _Text()
    parser.feed(markup)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


_PARAGRAPH = re.compile(rb"</w:p>")
_RUN_TEXT = re.compile(rb"<w:t(?:\s[^>]*)?>([^<]*)</w:t>|<w:tab/>|<w:br/>")


def docx_text(data: bytes) -> str:
    """The text of a DOCX's body, a paragraph a line."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCX_XML_BYTES:
                raise TextError("its text is too large")
            xml = archive.read(info)
    except (KeyError, zipfile.BadZipFile):
        raise TextError("it is not a DOCX file") from None
    paragraphs = []
    for chunk in _PARAGRAPH.split(xml):
        pieces = []
        for match in _RUN_TEXT.finditer(chunk):
            if match.group(1) is not None:
                pieces.append(html.unescape(match.group(1).decode("utf-8", "replace")))
            else:
                pieces.append("\t" if match.group(0) == b"<w:tab/>" else "\n")
        paragraphs.append("".join(pieces))
    return "\n".join(p for p in paragraphs if p.strip())

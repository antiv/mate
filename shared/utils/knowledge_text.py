"""
The text of a file for the knowledge store: an upload, a Drive file, an S3 object.

Plain text, Markdown, CSV and JSON are decoded; HTML is stripped to its text; a PDF
is read by pdf_text (in a process of its own); a DOCX, a PPTX and an XLSX are read from
their XML with patterns, never an XML parser, so no entity is expanded.
Another type has no text (None), and the sync skips it.
"""

import html
import io
import os
import posixpath
import re
import zipfile
import zlib
from html.parser import HTMLParser
from typing import Callable, Dict, Iterator, List, Optional, Tuple

from .pdf_text import PdfError, pdf_text

# A file larger than this is skipped
MAX_FILE_BYTES = 25 * 1024 * 1024
# A document's text is cut here, as a PDF's is
MAX_CHARS = 1_000_000
# word/document.xml, unpacked, at most
MAX_DOCX_XML_BYTES = 50 * 1024 * 1024
# The parts read from a PPTX or an XLSX, unpacked, at most, all together
MAX_OFFICE_XML_BYTES = 50 * 1024 * 1024

TEXT_TYPES = (".txt", ".md", ".markdown", ".csv", ".json", ".log", ".rst")
HTML_TYPES = (".html", ".htm")
EXTENSIONS = TEXT_TYPES + HTML_TYPES + (".pdf", ".docx", ".pptx", ".xlsx")

_MIME_EXTENSIONS = {
    "text/plain": ".txt", "text/markdown": ".md", "text/csv": ".csv", "application/json": ".json",
    "text/html": ".html", "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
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
    elif extension == ".pptx":
        text = pptx_text(data)
    elif extension == ".xlsx":
        text = xlsx_text(data)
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


# Office's other files: read with patterns too, a tag at a time. A tag's pattern stops at
# the next "<", so the time a part takes grows with its size, whatever is in it.
_TAG = re.compile(r"<([^<>]+)>([^<]*)")
_ATTRIBUTE = re.compile(r"(?<![\w:.-])([\w:.-]{1,64})\s{0,8}=\s{0,8}(?:\"([^\"]*)\"|'([^']*)')")
_SLIDE = re.compile(r"ppt/slides/slide(\d+)\.xml")
_CELL_COLUMN = re.compile(r"([A-Z]{1,3})[0-9]")
_MAX_COLUMNS = 16384  # Excel's own limit, column XFD
_WORKSHEET = re.compile(r"xl/worksheets/[^/]+\.xml")


class _Lines:
    """The lines of a text, up to MAX_CHARS: one shared string can be in every cell, so a
    small file can hold a text far larger than its parts."""

    def __init__(self) -> None:
        self.lines: List[str] = []
        self._left = MAX_CHARS

    @property
    def full(self) -> bool:
        return self._left <= 0

    @property
    def left(self) -> int:
        return self._left

    def add(self, line: str) -> None:
        self.lines.append(line[:max(self._left, 0)])
        self._left -= len(line) + 1


def _tags(xml: str) -> Iterator[Tuple[str, str, str, str]]:
    """Each tag as (kind, name, attributes, the text after it). The kind is "open", "close"
    or "empty", and the name is without its namespace's prefix, which a writer picks."""
    for match in _TAG.finditer(xml):
        tag, text = match.groups()
        kind = "close" if tag[0] == "/" else "empty" if tag[-1] == "/" else "open"
        name, *attributes = tag.strip("/").split(None, 1) or [""]
        yield kind, name.rsplit(":", 1)[-1], "".join(attributes), text


def _attributes(source: str) -> Dict[str, str]:
    """A tag's attributes, by their names as written."""
    return {name: html.unescape(double or single) for name, double, single in _ATTRIBUTE.findall(source)}


def _relationship_id(attributes: Dict[str, str]) -> str:
    """The r:id of a slide or a sheet, whatever the prefix; its own id has none."""
    return next((value for name, value in attributes.items() if name.endswith(":id")), "")


def _office_parts(data: bytes, wanted: Callable[[str], bool], kind: str) -> Dict[str, str]:
    """The wanted parts of an Office file, by name. TextError when it can't be read, or when
    the parts together are over MAX_OFFICE_XML_BYTES unpacked, which is checked first."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = {info.filename: info for info in archive.infolist() if wanted(info.filename)}
            if sum(info.file_size for info in infos.values()) > MAX_OFFICE_XML_BYTES:
                raise TextError("its text is too large")
            return {name: archive.read(info).decode("utf-8", "replace") for name, info in infos.items()}
    except (zipfile.BadZipFile, zlib.error, EOFError):
        raise TextError(f"it is not {kind} file, or it is damaged") from None
    except RuntimeError:  # a password, or a compression Python doesn't know
        raise TextError("it is encrypted or packed in a way that can't be read") from None


def _targets(relationships: str, folder: str) -> Dict[str, str]:
    """The parts a part refers to, by relationship id."""
    targets = {}
    for _, name, source, _ in _tags(relationships):
        if name == "Relationship":
            attributes = _attributes(source)
            target = posixpath.normpath(posixpath.join("/" + folder, attributes.get("Target", "")))
            targets[attributes.get("Id", "")] = target.lstrip("/")
    return targets


def pptx_text(data: bytes) -> str:
    """The text of a PPTX's slides in the presentation's order, a paragraph a line, with an
    empty line between slides."""
    main, relationships = "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"
    parts = _office_parts(data, lambda name: name in (main, relationships) or bool(_SLIDE.fullmatch(name)), "a PPTX")
    if main not in parts:
        raise TextError("it is not a PPTX file")
    targets = _targets(parts.get(relationships, ""), "ppt")
    listed = [targets.get(_relationship_id(_attributes(source)))
              for _, name, source, _ in _tags(parts[main]) if name == "sldId"]
    slides = [name for name in dict.fromkeys(listed) if name in parts]
    if not slides:  # no list to follow: by number, so slide10 comes after slide9
        slides = sorted((name for name in parts if _SLIDE.fullmatch(name)),
                        key=lambda name: int(_SLIDE.fullmatch(name).group(1)))
    result = _Lines()
    for slide in slides:
        if result.full:
            break
        paragraphs = _slide_paragraphs(parts[slide])
        if paragraphs and result.lines:
            result.add("")
        for paragraph in paragraphs:
            result.add(paragraph)
    return "\n".join(result.lines)


def _slide_paragraphs(xml: str) -> List[str]:
    paragraphs, pieces = [], []
    for kind, name, _, text in _tags(xml):
        if name == "t" and kind == "open":
            pieces.append(html.unescape(text))
        elif name == "br" and kind != "close":
            pieces.append("\n")
        elif name == "p" and kind == "close":
            paragraphs.append("".join(pieces))
            pieces = []
    return [paragraph for paragraph in paragraphs if paragraph.strip()]


def xlsx_text(data: bytes) -> str:
    """The text of an XLSX: each sheet's name, then a line per row with its cells separated
    by tabs, and an empty line between sheets. A formula's cell gives its stored value."""
    main, relationships, strings = "xl/workbook.xml", "xl/_rels/workbook.xml.rels", "xl/sharedStrings.xml"
    parts = _office_parts(
        data, lambda name: name in (main, relationships, strings) or bool(_WORKSHEET.fullmatch(name)), "an XLSX")
    if main not in parts:
        raise TextError("it is not an XLSX file")
    targets = _targets(parts.get(relationships, ""), "xl")
    shared = _shared_strings(parts.get(strings, ""))
    result = _Lines()
    for _, tag, source, _ in _tags(parts[main]):
        if tag != "sheet" or result.full:
            continue
        attributes = _attributes(source)
        sheet = parts.pop(targets.get(_relationship_id(attributes), ""), None)
        if sheet is None:  # a chart's sheet, or one listed twice
            continue
        if result.lines:
            result.add("")
        result.add(attributes.get("name", ""))
        _add_rows(sheet, shared, result)
    return "\n".join(result.lines)


def _shared_strings(xml: str) -> List[str]:
    """The strings the cells refer to by index, each on one line. The phonetic reading of one is left out."""
    strings, pieces, phonetic = [], [], False
    for kind, name, _, text in _tags(xml):
        if name == "rPh":
            phonetic = kind == "open"
        elif name == "t" and kind == "open" and not phonetic:
            pieces.append(html.unescape(text))
        elif name == "si" and kind != "open":
            strings.append(_one_line("".join(pieces)))
            pieces = []
    return strings


def _add_rows(xml: str, shared: List[str], result: _Lines) -> None:
    cells: List[str] = []
    length = 0  # of the row's cells: one row can repeat a shared string without end too
    cell_type, column, value, phonetic = "", 0, "", False
    for kind, name, source, text in _tags(xml):
        if name == "c" and kind != "close":
            attributes = _attributes(source)
            cell_type, column, value = attributes.get("t", ""), _column(attributes.get("r", "")), ""
        if name == "rPh":
            phonetic = kind == "open"
        elif name in ("v", "t") and kind == "open" and not phonetic:
            value += html.unescape(text)
        elif name == "c" and kind != "open":
            cell = _cell_text(cell_type, value, shared)
            if cell:  # an empty cell without a style isn't in the file: keep its place in the row
                cells.extend([""] * (column - len(cells)))
            cells.append(cell)
            length += len(cell)
            if length > result.left:
                result.add("\t".join(cells))
                return
        elif name == "row" and kind == "close":
            line = "\t".join(cells).rstrip()
            if line:
                result.add(line)
            cells, length = [], 0
            if result.full:
                return


def _column(reference: str) -> int:
    """The index of a cell's column (0 for `A1`, 26 for `AA1`), 0 when it isn't a valid one."""
    match = _CELL_COLUMN.match(reference)
    column = 0
    for letter in match.group(1) if match else "A":
        column = column * 26 + ord(letter) - ord("A") + 1
    return column - 1 if column <= _MAX_COLUMNS else 0


def _cell_text(cell_type: str, value: str, shared: List[str]) -> str:
    if cell_type == "s":
        index = int(value) if value.strip().isdecimal() and len(value) < 10 else len(shared)
        return shared[index] if index < len(shared) else ""
    elif cell_type == "b":
        value = {"1": "TRUE", "0": "FALSE"}.get(value.strip(), value)
    return _one_line(value)


def _one_line(value: str) -> str:
    return " ".join(value.split())  # a line break in a cell would end its row

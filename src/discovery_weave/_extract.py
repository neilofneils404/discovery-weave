"""Byte-in, text-unit-out readers. No original paths, plug-ins, OCR, or URL fetches.

Text units are contiguous slices of one decoded document, paragraph, cell, MIME
part/header, or native PDF page. The 2,400-character chunk ceiling is not a page
boundary. ZIP members are inspected in memory, never unpacked onto a filesystem.
The optional PDF worker takes bytes on stdin; its executable, code and arguments
are fixed by this module, not by the delivery. This is not a malware sandbox.
"""

from __future__ import annotations

import codecs
import io
import json
import re
import stat
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from email import policy
from email.errors import MissingHeaderBodySeparatorDefect
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path

TEXT_SUFFIXES = frozenset({".txt", ".text", ".md", ".markdown", ".log", ".ocr"})
SUPPORTED = TEXT_SUFFIXES | {
    ".pdf",
    ".eml",
    ".csv",
    ".tsv",
    ".html",
    ".htm",
    ".docx",
    ".xlsx",
}
MAX_TEXT_CHARS = 4 * 1024 * 1024
MAX_UNITS = 20_000
CHUNK = 2400
MAX_COLUMNS = 512
MAX_ROWS = 50_000
MAX_ZIP_MEMBERS = 1024
MAX_EXPANDED_BYTES = 32 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_XML_NODES = 120_000
MAX_PDF_PAGES = 400


class Held(ValueError):
    """Over the format budget or outside the accepted rendition policy."""


class Invalid(ValueError):
    """Input does not conform to this reader's supported representation."""


def decode(data: bytes, *, control=False) -> str:
    """BOM UTF-8/16/32, otherwise strict UTF-8 then Windows-1252. No NULs."""
    for mark, codec in (
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    ):
        if data.startswith(mark):
            text = data.decode(codec)
            break
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252")
    # Do not launder arbitrary binary files through the single-byte fallback.
    forbidden = (
        r"[\x00-\x08\x0b\x0e-\x13\x15-\x1f]" if control else r"[\x00-\x08\x0b\x0e-\x1f]"
    )
    if re.search(forbidden, text):
        raise Invalid()
    return text


def rows(text: str, delimiter: str, quote: str = '"'):
    """Bounded CSV records, doubled quotes and real quoted newlines; no global dialect state."""
    term = re.compile("[" + re.escape(delimiter) + "\r\n]")
    i = count = 0
    n = len(text)
    while i < n:
        row = []
        while True:
            if len(row) >= MAX_COLUMNS:
                raise Held()
            start = i
            if i < n and text[i] == quote:
                i += 1
                out = io.StringIO()
                while True:
                    end = text.find(quote, i)
                    if end < 0 or end - start > MAX_TEXT_CHARS:
                        raise Invalid()
                    out.write(text[i:end])
                    i = end + 1
                    if i == n or text[i] != quote:
                        break
                    out.write(quote)
                    i += 1
                field = out.getvalue()
            else:
                stop = term.search(text, i)
                i = stop.start() if stop else n
                if i - start > MAX_TEXT_CHARS:
                    raise Held()
                field = text[start:i]
            row.append(field)
            if i == n:
                break
            c = text[i]
            i += 1
            if c == delimiter:
                continue
            if c in "\r\n":
                if c == "\r" and i < n and text[i] == "\n":
                    i += 1
                break
            raise Invalid()
        count += 1
        if count > MAX_ROWS:
            raise Held()
        yield row


class Units:
    def __init__(self):
        self.passages = []
        self.size = 0
        self.partial = False
        self.meta = {}

    def add(self, locator: str, text: str):
        if not text.strip():
            return
        if "\x00" in text or re.search(r"[\ud800-\udfff]", text):
            raise Invalid()
        self.size += len(text)
        if self.size > MAX_TEXT_CHARS:
            raise Held()
        for i in range(0, len(text), CHUNK):
            if len(self.passages) >= MAX_UNITS:
                raise Held()
            piece = text[i : i + CHUNK]
            if piece.strip():
                loc = (
                    locator
                    if len(text) <= CHUNK
                    else f"{locator} [chars {i}:{i + len(piece)}]"
                )
                self.passages.append({"locator": loc, "text": piece})

    def result(self, status=None):
        if status is None:
            status = (
                ("partial" if self.partial else "text")
                if self.passages
                else "metadata_only"
            )
        return status, self.passages, self.meta


def document_text(text, locator):
    units = Units()
    units.add(locator, text)
    return units.result()


class _HTML(HTMLParser):
    omit = frozenset(("head", "script", "style", "template", "noscript", "svg", "math"))
    blocks = frozenset(
        [
            "address",
            "article",
            "aside",
            "blockquote",
            "br",
            "dd",
            "div",
            "dl",
            "dt",
            "figcaption",
            "figure",
            "footer",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "header",
            "hr",
            "li",
            "main",
            "ol",
            "p",
            "pre",
            "section",
            "table",
            "td",
            "th",
            "tr",
            "ul",
        ]
    )
    void = frozenset(
        [
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        ]
    )

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.buf = io.StringIO()
        self.nodes = 0

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > MAX_XML_NODES or len(self.stack) > 128:
            raise Held()
        hidden = (
            bool(self.stack and self.stack[-1][1])
            or tag in self.omit
            or any(k == "hidden" for k, _ in attrs)
        )
        if not hidden and tag in self.blocks:
            self.buf.write("\n")
        if tag not in self.void:
            self.stack.append((tag, hidden))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                hidden = self.stack[i][1]
                del self.stack[i:]
                if not hidden and tag in self.blocks:
                    self.buf.write("\n")
                break

    def handle_data(self, data):
        if not self.stack or not self.stack[-1][1]:
            self.buf.write(data)


def _html(text):
    parser = _HTML()
    parser.feed(text)
    parser.close()
    return parser.buf.getvalue().strip()


def _email(data):
    if (
        len(data) > 4 * 1024 * 1024
        or data.count(b"\n--") > 512
        or max(data.count(b"\n"), data.count(b"\r")) > 50_000
    ):
        raise Held()
    root = BytesParser(policy=policy.default).parsebytes(data)
    u = Units()
    for name in (
        "From",
        "Sender",
        "To",
        "Cc",
        "Bcc",
        "Reply-To",
        "Date",
        "Subject",
        "Message-ID",
        "In-Reply-To",
        "References",
    ):
        for j, value in enumerate(root.get_all(name, []), 1):
            u.add(f"email header {name} {j}", str(value))
    headers = len(u.passages)
    attachments = []
    attached_count = 0
    total = 0

    def visit(part, loc, depth):
        nonlocal total, attached_count
        total += 1
        if depth > 24 or total > 256:
            raise Held()
        if any(
            not isinstance(d, MissingHeaderBodySeparatorDefect) or part.keys()
            for d in part.defects
        ):
            # An unadorned body at EOF is supported. A missing closing boundary
            # is different: keep usable parts but do not claim complete delivery.
            u.partial = True
        typ = part.get_content_type()
        filename = part.get_filename()
        if (
            filename
            or part.get_content_disposition() == "attachment"
            or typ.startswith("message/")
        ):
            attached_count += 1
            if filename:
                attachments.append(str(filename))
            return []
        if part.is_multipart():
            children = list(part.iter_parts())
            if typ == "multipart/related":
                start = part.get_param("start")
                root_index = (
                    next(
                        (
                            i
                            for i, c in enumerate(children)
                            if start == str(c.get("Content-ID", ""))
                        ),
                        None,
                    )
                    if start
                    else 0
                )
                if root_index is None:
                    u.partial = True
                kept = []
                for i, child in enumerate(children):
                    # Ancillary related parts never become parent body.
                    if i == root_index:
                        kept = visit(child, f"{loc}.{i + 1}", depth + 1)
                    elif child.get_filename():
                        attached_count += 1
                        attachments.append(str(child.get_filename()))
                return kept
            groups = [
                visit(c, f"{loc}.{i}", depth + 1) for i, c in enumerate(children, 1)
            ]
            if typ == "multipart/alternative":
                for preferred in ("text/plain", "text/html"):
                    for group in groups:
                        if any(p[0] == preferred for p in group):
                            return group
                return []
            if typ != "multipart/mixed":
                # Don't turn delivery reports, signatures or encrypted bytes into body.
                u.partial = True
                return []
            return [p for group in groups for p in group]
        if typ not in ("text/plain", "text/html"):
            u.partial = True
            return []
        charset = part.get_content_charset()
        try:
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                raise Invalid()
            if any(type(d).__name__.startswith("InvalidBase64") for d in part.defects):
                raise Invalid()
            transfer = str(part.get("Content-Transfer-Encoding", "")).strip().lower()
            if transfer not in (
                "",
                "7bit",
                "8bit",
                "binary",
                "base64",
                "quoted-printable",
            ):
                raise Invalid()
            body = payload.decode(charset) if charset else decode(payload)
            if "\x00" in body:
                raise Invalid()
            if typ == "text/html":
                body = _html(body)
        except (LookupError, UnicodeError, Invalid, TypeError):
            u.partial = True
            return []
        return [(typ, loc, body)] if body.strip() else []

    for _, loc, body in visit(root, "1", 0):
        u.add(f"email body part {loc}", body)
    if attached_count:
        u.meta.update(attachments=attachments, attachment_count=attached_count)
    if len(u.passages) == headers:
        if u.partial:
            u.meta["body_incomplete"] = True
        return u.result("headers_only" if root.keys() else "metadata_only")
    return u.result()


class _Tree(ET.TreeBuilder):
    def __init__(self):
        super().__init__()
        self.depth = self.nodes = 0

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 96 or self.nodes > MAX_XML_NODES:
            raise Held()
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)

    def doctype(self, name, pubid, system):
        raise Held()


def _directory(data):
    """Bound actual central-header count before ZipFile allocates its member roster."""
    mark = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if mark < 0 or mark + 22 > len(data):
        raise Invalid()
    disk, start_disk, on_disk, count, size, start, comment = struct.unpack_from(
        "<4H2IH", data, mark + 4
    )
    if (
        disk
        or start_disk
        or on_disk != count
        or count > MAX_ZIP_MEMBERS
        or size > 1024 * 1024
    ):
        raise Held()
    if mark + 22 + comment != len(data) or start + size != mark:
        raise Invalid()
    pos = start
    for _ in range(count):
        if pos + 46 > mark or data[pos : pos + 4] != b"PK\x01\x02":
            raise Invalid()
        pos += 46 + sum(struct.unpack_from("<3H", data, pos + 28))
    if pos != mark:
        raise Invalid()


class _Office:
    def __init__(self, data):
        _directory(data)
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.names = set()
        self.remaining = MAX_EXPANDED_BYTES
        total = 0
        for item in self.z.infolist():
            name = item.orig_filename
            total += item.file_size
            if (
                name in self.names
                or "\\" in name
                or "\x00" in name
                or ":" in name
                or any(p in ("", ".", "..") for p in name.removesuffix("/").split("/"))
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.flag_bits & 1
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or item.file_size > MAX_MEMBER_BYTES
                or total > MAX_EXPANDED_BYTES
                or item.file_size > max(256 * 1024, item.compress_size * 200)
            ):
                raise Held()
            self.names.add(name)

    def xml(self, name):
        member = self.z.getinfo(name)
        self.remaining -= member.file_size
        if self.remaining < 0:
            raise Held()
        return ET.fromstring(self.z.read(member), parser=ET.XMLParser(target=_Tree()))


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _word(z, u):
    root = z.xml("word/document.xml")
    body = root.find(W + "body")
    if root.tag != W + "document" or body is None:
        raise Invalid()
    omitted = {
        W + t for t in ("del", "moveFrom", "drawing", "pict", "object", "altChunk")
    }
    u.partial = any(
        n.startswith(
            (
                "word/header",
                "word/footer",
                "word/comments",
                "word/footnotes",
                "word/endnotes",
                "word/embeddings/",
                "word/media/",
            )
        )
        for n in z.names
    )
    index = 0

    def walk(node, buf=None):
        nonlocal index
        if node.tag in omitted or node.tag.endswith("}AlternateContent"):
            u.partial = True
            return
        if node.tag == W + "p":
            index += 1
            text = io.StringIO()
            for child in node:
                walk(child, text)
            u.add(f"word/document.xml paragraph {index}", text.getvalue())
        elif buf is not None and node.tag == W + "t":
            buf.write(node.text or "")
        elif buf is not None and node.tag in (W + "tab", W + "br", W + "cr"):
            buf.write("\t" if node.tag == W + "tab" else "\n")
        else:
            for child in node:
                walk(child, buf)

    walk(body)


def _rich_text(node):
    if node is None:
        return ""
    return "".join(
        t.text or ""
        for child in node
        for t in (
            [child]
            if child.tag == S + "t"
            else child.findall(S + "t")
            if child.tag == S + "r"
            else []
        )
    )


def _excel(z, u):
    book = z.xml("xl/workbook.xml")
    rels = z.xml("xl/_rels/workbook.xml.rels")
    if book.tag != S + "workbook" or rels.tag != PR + "Relationships":
        raise Invalid()
    links = {}
    for rel in rels.findall(PR + "Relationship"):
        key = rel.get("Id")
        if not key or key in links:
            raise Invalid()
        links[key] = rel
    strings = []
    if "xl/sharedStrings.xml" in z.names:
        sst = z.xml("xl/sharedStrings.xml")
        if sst.tag != S + "sst":
            raise Invalid()
        strings = [_rich_text(si) for si in sst.findall(S + "si")]
    used = set()
    sheet_names = set()
    for sheet in book.findall(S + "sheets/" + S + "sheet"):
        label = sheet.get("name", "")
        if not label or len(label) > 31 or label.casefold() in sheet_names:
            raise Invalid()
        sheet_names.add(label.casefold())
        rel = links.get(sheet.get("{" + R + "}id"))
        if (
            rel is None
            or rel.get("Type") != R + "/worksheet"
            or rel.get("TargetMode", "Internal") != "Internal"
        ):
            u.partial = True
            continue
        target = rel.get("Target", "")
        name = target[1:] if target.startswith("/") else "xl/" + target
        if (
            not re.fullmatch(r"xl/worksheets/[^/:\\]+\.xml", name)
            or name in used
            or name not in z.names
        ):
            u.partial = True
            continue
        used.add(name)
        ws = z.xml(name)
        if ws.tag != S + "worksheet":
            raise Invalid()
        seen = set()
        for cell in ws.iterfind(S + "sheetData/" + S + "row/" + S + "c"):
            coord = cell.get("r", "")
            if not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", coord) or coord in seen:
                raise Invalid()
            seen.add(coord)
            typ = cell.get("t", "n")
            value = cell.findtext(S + "v")
            if typ == "inlineStr":
                value = _rich_text(cell.find(S + "is"))
            elif typ == "s":
                if (
                    value is None
                    or not re.fullmatch(r"[0-9]{1,8}", value)
                    or int(value) >= len(strings)
                ):
                    raise Invalid()
                value = strings[int(value)]
            elif typ not in ("n", "str", "d", "b", "e"):
                u.partial = True
                continue
            if value is None or value == "":
                if cell.find(S + "f") is not None:
                    u.partial = True
            else:
                u.add(f"sheet {label}!{coord}", value)


def _pdf_child(data):
    """Native text only. A blank page is not proof that no words are pictured."""
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (8, 9))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]  # optional extra
    except ImportError:
        return "unsupported", [], {"reason": "pdf_reader_unavailable"}

    def deny_external(event, args):
        if event.startswith(
            ("socket.", "subprocess.", "os.exec", "os.spawn", "os.fork")
        ) or event in ("os.system", "os.posix_spawn"):
            raise PermissionError()

    sys.addaudithook(deny_external)
    if not data.startswith(b"%PDF-"):
        raise Invalid()
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted:
        raise Held()
    count = len(reader.pages)
    if count > MAX_PDF_PAGES:
        raise Held()
    u = Units()
    u.meta["page_count"] = count
    empty = bad = 0
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text()
        except MemoryError:
            raise Held() from None
        except Exception:  # noqa: BLE001 -- optional parser exceptions cannot become evidence.
            bad += 1
            continue
        if text and text.strip():
            u.add(f"page {number}", text)
        else:
            empty += 1
    u.meta.update(pages_without_native_text=empty, pages_failed=bad)
    u.partial = bool(empty or bad)
    return u.result("failed" if bad and not u.passages else None)


def _pdf(data):
    # -I prevents input-tree imports; stderr (including parser warnings) is never published.
    try:
        process = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).absolute()),
                "--native-pdf",
            ],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
            close_fds=True,
        )
    except subprocess.TimeoutExpired:
        raise Held() from None
    if process.returncode < 0:
        raise Held()
    if process.returncode or len(process.stdout) > 32 << 20:
        raise Invalid()
    return json.loads(process.stdout)


def extract(suffix: str, data: bytes):
    """Return (status, passages, metadata), with only fixed diagnostic categories.

    DOCX: main-body paragraphs including tables, no headers/revisions/embedded
    content. XLSX: workbook-listed internal worksheets, ordinary stored cell
    values (including hidden worksheet cells) and cached formula values; no
    number formatting or recalculation, no hidden-sheet exclusion policy.
    EML: selected envelope headers and eligible body parts; filenames are
    metadata; attachments and alternative duplicates are never parent text.
    HTML is static text, not a rendered browser page; CSV/TSV units are cells.
    """
    try:
        if suffix in TEXT_SUFFIXES:
            return document_text(decode(data), "document text")
        if suffix in (".html", ".htm"):
            return document_text(_html(decode(data)), "HTML body")
        if suffix == ".eml":
            return _email(data)
        if suffix == ".pdf":
            return _pdf(data)
        u = Units()
        if suffix in (".csv", ".tsv"):
            for i, row in enumerate(
                rows(decode(data), "\t" if suffix == ".tsv" else ","), 1
            ):
                for j, cell in enumerate(row, 1):
                    u.add(f"row {i} column {j}", cell)
        elif suffix in (".docx", ".xlsx"):
            archive = _Office(data)
            try:
                (_word if suffix == ".docx" else _excel)(archive, u)
            finally:
                archive.z.close()
        else:
            return "unsupported", [], {}
        return u.result()
    except (Held, MemoryError, RecursionError):
        return "held", [], {"reason": "format_policy_or_limit"}
    except Exception:  # noqa: BLE001 -- sanitize the per-document parser boundary.
        # Library error text can contain originals, object names, or filesystem paths.
        return "failed", [], {"reason": "invalid_or_unreadable_content"}


if __name__ == "__main__":
    if sys.argv[1:] != ["--native-pdf"]:
        raise SystemExit(2)
    try:
        payload = sys.stdin.buffer.read((16 << 20) + 1)
        if len(payload) > 16 << 20:
            raise Held()
        result = _pdf_child(payload)
    except (Held, MemoryError, RecursionError):
        result = "held", [], {"reason": "pdf_policy_or_limit"}
    except Exception:  # noqa: BLE001 -- never send a parser diagnostic to the caller.
        result = "failed", [], {"reason": "invalid_or_unreadable_pdf"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))

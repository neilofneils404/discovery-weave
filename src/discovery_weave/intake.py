"""Local discovery reader for a *whole*, frozen, approved Linux directory.

See :func:`iter_documents` for input scope, occurrence identity, text profiles,
page links, dispositions and budgets. This module does not open a database,
write to the delivery, run a viewer, extract archive contents to disk, or use a
network service. There is no facility to run an operator- or file-supplied command.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections import Counter, defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import _extract as ex


class IntakeError(ValueError):
    """Fixed, content-free fatal intake/schema failure. Discard the transaction."""


MAX_ENTRIES = 25_000  # Counts every directory entry, even skipped entries.
MAX_DEPTH = 40
MAX_FILE_BYTES = 16 << 20  # Oversize non-control source becomes a held record.
MAX_READ_BYTES = 256 << 20  # Includes repeated DAT sidecar reads; aborts on excess.
MAX_CONTROL_BYTES = (
    32 << 20
)  # Aggregate decoded control input measured before decoding.
MAX_CONTROL_ROWS = 50_000  # DAT + OPT across the delivery, not per file.
MAX_DOCUMENTS = 50_000
MAX_DELIVERED_CHARS = (
    128 << 20
)  # Counts output text including separately delivered copies.
MAX_DELIVERED_UNITS = 250_000
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_SCHEMA = "Unsupported or ambiguous load-file schema."
_MUTATION = "The approved input changed during intake."
_LIMIT = "The approved input exceeds an intake limit."


@dataclass(frozen=True)
class IntakeLimits:
    max_entries: int = MAX_ENTRIES
    max_depth: int = MAX_DEPTH
    max_file_bytes: int = MAX_FILE_BYTES
    max_read_bytes: int = MAX_READ_BYTES
    max_control_bytes: int = MAX_CONTROL_BYTES
    max_control_rows: int = MAX_CONTROL_ROWS
    max_documents: int = MAX_DOCUMENTS
    max_delivered_chars: int = MAX_DELIVERED_CHARS
    max_delivered_units: int = MAX_DELIVERED_UNITS
    max_pdf_pages: int = ex.MAX_PDF_PAGES
    pdf_timeout_seconds: int = 12
    pdf_memory_bytes: int = 512 << 20
    pdf_cpu_seconds: int = 8

    @classmethod
    def from_module(cls) -> IntakeLimits:
        return cls(
            max_entries=MAX_ENTRIES,
            max_depth=MAX_DEPTH,
            max_file_bytes=MAX_FILE_BYTES,
            max_read_bytes=MAX_READ_BYTES,
            max_control_bytes=MAX_CONTROL_BYTES,
            max_control_rows=MAX_CONTROL_ROWS,
            max_documents=MAX_DOCUMENTS,
            max_delivered_chars=MAX_DELIVERED_CHARS,
            max_delivered_units=MAX_DELIVERED_UNITS,
            max_pdf_pages=ex.MAX_PDF_PAGES,
        )

    @classmethod
    def for_profile(cls, profile: str) -> IntakeLimits:
        if profile == "standard":
            return cls.from_module()
        if profile == "large":
            return cls(
                max_entries=250_000,
                max_depth=64,
                max_file_bytes=128 << 20,
                max_read_bytes=4 << 30,
                max_control_bytes=256 << 20,
                max_control_rows=250_000,
                max_documents=250_000,
                max_delivered_chars=1 << 30,
                max_delivered_units=1_000_000,
                max_pdf_pages=2_000,
                pdf_timeout_seconds=60,
                pdf_memory_bytes=1 << 30,
                pdf_cpu_seconds=45,
            )
        raise IntakeError("profile must be 'standard' or 'large'.")


def _fd_mnt_id(fd: int) -> int | None:
    try:
        with open(f"/proc/self/fdinfo/{fd}", "r", encoding="ascii") as f:
            for line in f:
                if line.startswith("mnt_id:"):
                    return int(line.split(":", 1)[1].strip())
    except (OSError, ValueError):
        return None
    return None


def _same_mount(dir_fd: int, name: str, root_mnt_id: int | None) -> bool:
    if root_mnt_id is None or not hasattr(os, "O_PATH"):
        return False
    try:
        pfd = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        return _fd_mnt_id(pfd) == root_mnt_id
    finally:
        os.close(pfd)


def _fingerprint(s):
    return s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _root_fd(root: Path):
    path = Path(root)
    if ".." in path.parts:
        raise IntakeError("The approved root must not contain parent traversal.")
    path = path.absolute()
    fd = os.open("/", _DIR)
    try:
        for name in path.parts[1:]:
            nxt = os.open(name, _DIR, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


class _Frozen:
    """Descriptor-anchored inventory. Caller must supply a quiescent, read-only tree."""

    def __init__(self, fd, limits: IntakeLimits | None = None):
        self.root = fd
        self.device = os.fstat(fd).st_dev
        self.mnt_id = _fd_mnt_id(fd)
        self.limits = limits or IntakeLimits.from_module()
        self.files = {}
        self.dirs = {(): _fingerprint(os.fstat(fd))}
        self.visited_dirs = {self.dirs[()][:2]}
        self.blocked = set()
        self.entries = self.work = self.controls = self.control_rows = 0
        self.walk(fd, ())

    def walk(self, fd, prefix):
        if len(prefix) > self.limits.max_depth:
            raise IntakeError(_LIMIT)
        with os.scandir(fd) as entries:
            for entry in entries:
                self.entries += 1
                if self.entries > self.limits.max_entries:
                    raise IntakeError(_LIMIT)
                name = entry.name
                # Keys/JSON/SQLite use Unicode; no lossy byte-filename conversion.
                try:
                    name.encode("utf-8")
                except UnicodeEncodeError:
                    raise IntakeError("An input name is not valid Unicode.") from None
                path = prefix + (name,)
                s = entry.stat(follow_symlinks=False)
                is_dir = stat.S_ISDIR(s.st_mode)
                is_reg = stat.S_ISREG(s.st_mode)
                if not (is_dir or is_reg):
                    # No following symlinks; never open FIFOs, sockets or devices.
                    self.blocked.add(path)
                    continue
                if s.st_dev != self.device and not _same_mount(fd, name, self.mnt_id):
                    self.blocked.add(path)
                    continue
                if is_dir:
                    if (s.st_dev, s.st_ino) in self.visited_dirs:
                        raise IntakeError(
                            "The approved input contains repeated directory mounts."
                        )
                    self.visited_dirs.add((s.st_dev, s.st_ino))
                    child = os.open(name, _DIR, dir_fd=fd)
                    try:
                        self.dirs[path] = _fingerprint(s)
                        if _fingerprint(os.fstat(child)) != self.dirs[path]:
                            raise IntakeError(_MUTATION)
                        self.walk(child, path)
                    finally:
                        os.close(child)
                else:
                    self.files[path] = _fingerprint(s)
        if _fingerprint(os.fstat(fd)) != self.dirs[prefix]:
            raise IntakeError(_MUTATION)

    @contextmanager
    def parent(self, path):
        fd = os.dup(self.root)
        try:
            for n, name in enumerate(path[:-1], 1):
                nxt = os.open(name, _DIR, dir_fd=fd)
                os.close(fd)
                fd = nxt
                if _fingerprint(os.fstat(fd)) != self.dirs[path[:n]]:
                    raise IntakeError(_MUTATION)
            yield fd
        finally:
            os.close(fd)

    def check(self, path, parent):
        s = os.stat(path[-1], dir_fd=parent, follow_symlinks=False)
        if _fingerprint(s) != self.files[path]:
            raise IntakeError(_MUTATION)

    def read(self, path, *, control=False):
        size = self.files[path][3]
        if size > self.limits.max_file_bytes:
            raise ex.Held()
        self.work += size
        if self.work > self.limits.max_read_bytes:
            raise IntakeError(_LIMIT)
        if control:
            self.controls += size
            if self.controls > self.limits.max_control_bytes:
                raise IntakeError(_LIMIT)
        with self.parent(path) as parent:
            self.check(path, parent)
            try:
                fd = os.open(path[-1], _FILE, dir_fd=parent)
            except PermissionError:
                raise ex.Held() from None
            try:
                if _fingerprint(os.fstat(fd)) != self.files[path]:
                    raise IntakeError(_MUTATION)
                with os.fdopen(fd, "rb", closefd=False) as stream:
                    data = stream.read(size + 1)
                if len(data) != size or _fingerprint(os.fstat(fd)) != self.files[path]:
                    raise IntakeError(_MUTATION)
            finally:
                os.close(fd)
            self.check(path, parent)
        return data

    def check_all(self):
        # Includes unsupported/never-opened files and modifications after an early yield.
        if _fingerprint(os.fstat(self.root)) != self.dirs[()]:
            raise IntakeError(_MUTATION)
        for path in self.dirs:
            if path:
                with self.parent(path) as parent:
                    if (
                        _fingerprint(
                            os.stat(path[-1], dir_fd=parent, follow_symlinks=False)
                        )
                        != self.dirs[path]
                    ):
                        raise IntakeError(_MUTATION)
        for path in self.files:
            with self.parent(path) as parent:
                self.check(path, parent)

    def count_row(self):
        self.control_rows += 1
        if self.control_rows > self.limits.max_control_rows:
            raise IntakeError(_LIMIT)

    def reference(self, loadpath, raw):
        """Look up exactly one inventory file, relative to production root or control parent."""
        value = raw.replace("\\", "/")
        if (
            not value
            or value.startswith("/")
            or ":" in value
            or "\x00" in value
            or any(p in ("", "..") for p in value.split("/"))
        ):
            return None
        parts = tuple(p for p in value.split("/") if p != ".")
        if not parts or len(parts) > self.limits.max_depth + 1:
            return None
        candidates = {parts, loadpath[:-1] + parts}
        present = [p for p in candidates if p in self.files]
        for p in candidates:
            if p in self.dirs or any(
                p[:i] in self.blocked for i in range(1, len(p) + 1)
            ):
                return None
        return present[0] if len(present) == 1 else None


def _clean_header(value):
    return re.sub(r"[\s_.-]+", "", value.strip().upper())


_FIELDS = {
    "doc_id": ("DOCID", "DOCUMENTID", "CONTROLNUMBER", "CONTROLID"),
    "bates_start": (
        "BEGBATES",
        "BEGINBATES",
        "BATESBEGIN",
        "BATESSTART",
        "BEGDOC",
        "BEGINDOC",
    ),
    "bates_end": ("ENDBATES", "BATESEND", "ENDDOC"),
    "title": ("TITLE", "DOCUMENTTITLE", "FILENAME", "ORIGINALFILENAME", "SUBJECT"),
    "custodian": ("CUSTODIAN", "CUSTODIANNAME"),
    "path": (
        "TEXTPATH",
        "OCRPATH",
        "EXTRACTEDTEXTPATH",
        "TEXTFILEPATH",
        "FULLTEXTPATH",
    ),
    "inline": (
        "TEXT",
        "INLINETEXT",
        "BODYTEXT",
        "TEXTCONTENT",
        "FULLTEXT",
        "DOCUMENTTEXT",
        "OCRTEXT",
    ),
    "native": ("NATIVEPATH", "NATIVELINK", "NATIVEFILEPATH"),
    "parent": ("PARENT", "PARENTID", "PARENTDOCID", "PARENTBATES"),
    "family_id": ("FAMILYID", "GROUPID"),
    "family_start": ("BEGATTACH", "BEGINATTACH", "FAMILYSTART"),
    "family_end": ("ENDATTACH", "FAMILYEND"),
}
_ROLES = {alias: role for role, names in _FIELDS.items() for alias in names}


def _header(cols, mode):
    names = [_clean_header(h) for h in cols]
    if not all(names) or len(set(names)) != len(names):
        raise IntakeError(_SCHEMA)
    roles = {}
    for i, name in enumerate(names):
        role = _ROLES.get(name)
        if name == "EXTRACTEDTEXT":
            if mode is None:
                raise IntakeError(
                    "The Extracted Text column requires text_mode='path' or 'inline'."
                )
            role = mode
        if role:
            if role in roles:
                # A physical column has exactly one role; do not silently choose an alias.
                raise IntakeError(_SCHEMA)
            roles[role] = i
    if "doc_id" not in roles and "bates_start" not in roles:
        raise IntakeError(_SCHEMA)
    return roles


def _load_dat(tree, path, text, mode):
    first = re.split(r"[\r\n]", text, maxsplit=1)[0]
    delim = (
        "\x14"
        if "\x14" in first or first.startswith("þ")
        else "\t"
        if "\t" in first
        else ","
    )
    quote = "þ" if delim == "\x14" else '"'
    row_cap = (
        tree.limits.max_control_rows + 1
        if tree.limits.max_control_rows > MAX_CONTROL_ROWS
        else None
    )
    data = iter(ex.rows(text, delim, quote, max_rows=row_cap))
    header = next(data, None)
    if header is None:
        raise IntakeError(_SCHEMA)
    roles = _header(header, mode)
    records = []
    keys = set()
    for row in data:
        if row == [""]:
            continue
        tree.count_row()
        if len(row) != len(header):
            raise IntakeError(_SCHEMA)
        fields = {role: row[i] for role, i in roles.items() if row[i]}
        for role, value in fields.items():
            if role != "inline" and (
                len(value) > 4096 or "\r" in value or "\n" in value
            ):
                raise IntakeError(_SCHEMA)
        ident_role = "doc_id" if fields.get("doc_id", "").strip() else "bates_start"
        ident = fields.get(ident_role, "")
        if not ident.strip():
            raise IntakeError(_SCHEMA)
        key = "dat:" + json.dumps(
            ["/".join(path), ident_role, ident],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if key in keys:
            raise IntakeError(_SCHEMA)
        keys.add(key)
        if delim == "\x14" and "inline" in fields:
            # The Concordance embedded return character applies to body, not identifiers.
            fields["inline"] = fields["inline"].replace("®", "\n")
        records.append((path, key, fields))
    return records


def _load_opt(tree, path, text):
    groups = []
    current = []
    expected = None
    row_cap = (
        tree.limits.max_control_rows
        if tree.limits.max_control_rows > MAX_CONTROL_ROWS
        else None
    )
    for row in ex.rows(text, ",", max_rows=row_cap):
        if row == [""]:
            continue
        tree.count_row()
        if len(row) != 7 or any(len(v) > 4096 or "\n" in v or "\r" in v for v in row):
            raise IntakeError(_SCHEMA)
        ident, _volume, image, marker, _folder, _box, length = row
        if not ident.strip() or not image.strip() or marker not in ("Y", "y", ""):
            raise IntakeError(_SCHEMA)
        if marker:
            if current:
                groups.append((path, current, expected))
            current = []
            expected = None
            if length:
                if not re.fullmatch(r"[0-9]{1,7}", length):
                    raise IntakeError(_SCHEMA)
                expected = int(length)
        elif not current or length:
            raise IntakeError(_SCHEMA)
        current.append((ident, image))
    if current:
        groups.append((path, current, expected))
    return groups


def _controls(tree, mode):
    records = []
    groups = []
    for path in sorted(tree.files):
        suffix = PurePosixPath(path[-1]).suffix.lower()
        if suffix not in (".dat", ".opt"):
            continue
        try:
            text = ex.decode(tree.read(path, control=True), control=True)
            if suffix == ".dat":
                records.extend(_load_dat(tree, path, text, mode))
            else:
                groups.extend(_load_opt(tree, path, text))
        except IntakeError:
            raise
        except ex.Held:
            raise IntakeError(
                "A load file is inaccessible or exceeds an intake limit."
            ) from None
        except (ValueError, OverflowError, RecursionError):
            raise IntakeError(_SCHEMA) from None
    return records, groups


def _page_links(records, groups):
    starts = Counter(
        f.get("bates_start") for _, _, f in records if f.get("bates_start")
    )
    ends = Counter(f.get("bates_end") for _, _, f in records if f.get("bates_end"))
    counts = Counter(p for _, group, _ in groups for p, _ in group)
    by_boundary = defaultdict(list)
    for path, group, expected in groups:
        if expected is not None and expected != len(group):
            continue
        if any(counts[p] != 1 for p, _ in group):
            continue
        start, end = group[0][0], group[-1][0]
        if starts[start] != 1 or ends[end] != 1:
            continue
        # A second DAT document claiming an interior page boundary is conflicting evidence.
        if any(starts[p] for p, _ in group[1:]) or any(ends[p] for p, _ in group[:-1]):
            continue
        by_boundary[start, end].append((path, group))
    links = {k: v[0] for k, v in by_boundary.items() if len(v) == 1}
    unresolved = set()
    for _, key, field in records:
        start, end = field.get("bates_start"), field.get("bates_end")
        if (start, end) not in links and (start in counts or end in counts):
            unresolved.add(key)
    return links, unresolved


def _physical(tree, path):
    name = path[-1]
    suffix = PurePosixPath(name).suffix.lower()
    source = "/".join(path)
    doc = {
        "key": "file:" + source,
        "title": name,
        "metadata": {"source": source, "format": suffix[1:] or "other"},
    }
    if suffix not in ex.SUPPORTED:
        status, passages, info = "unsupported", [], {}
    else:
        try:
            status, passages, info = ex.extract(
                suffix,
                tree.read(path),
                max_file_bytes=tree.limits.max_file_bytes,
                max_pdf_pages=tree.limits.max_pdf_pages,
                pdf_timeout=tree.limits.pdf_timeout_seconds,
                pdf_memory_bytes=tree.limits.pdf_memory_bytes,
                pdf_cpu_seconds=tree.limits.pdf_cpu_seconds,
            )
        except ex.Held:
            status, passages, info = "held", [], {"reason": "file_policy_or_limit"}
    doc.update(status=status, passages=passages)
    doc["metadata"].update(info)
    return doc


def _logical(tree, path, key, f, links, unresolved):
    meta: dict[str, object] = {"source": "/".join(path), "format": "dat"}
    for field in ("doc_id", "parent", "family_id", "family_start", "family_end"):
        if field in f:
            meta[field] = f[field]
    doc = {
        "key": key,
        "title": f.get("title") or f.get("bates_start") or f["doc_id"],
        "metadata": meta,
        "status": "metadata_only",
        "passages": [],
    }
    for field in ("bates_start", "bates_end", "custodian"):
        if field in f:
            doc[field] = f[field]
    found = links.get((f.get("bates_start"), f.get("bates_end")))
    missing = key in unresolved
    if missing:
        meta["opt_unresolved"] = True
    if found is not None:
        origin, group = found
        meta["opt_pages"] = [ident for ident, _ in group]
        unavailable = sum(tree.reference(origin, image) is None for _, image in group)
        if unavailable:
            meta["opt_missing_images"] = unavailable
            missing = True
    if f.get("native"):
        native = tree.reference(path, f["native"])
        if native is None:
            meta["native_missing"] = True
            missing = True
        else:
            meta["native_source"] = "/".join(native)
    raw_path = f.get("path")
    inline = f.get("inline", "")
    text = None
    if raw_path and inline.strip():
        doc["status"] = "held"
        meta["reason"] = "multiple_text_renditions"
        return doc
    if raw_path:
        ref = tree.reference(path, raw_path)
        if ref is None or PurePosixPath(ref[-1]).suffix.lower() not in ex.TEXT_SUFFIXES:
            doc["status"] = "held"
            meta["reason"] = "unavailable_text_reference"
            return doc
        try:
            text = ex.decode(tree.read(ref))
        except IntakeError:
            raise
        except ValueError:
            doc["status"] = "held"
            meta["reason"] = "unavailable_text_reference"
            return doc
        meta.update(text_source="/".join(ref), text_role="sidecar")
    elif inline.strip():
        text = inline
        meta["text_role"] = "inline"
    if text is not None:
        max_text_chars = (
            max(ex.MAX_TEXT_CHARS, tree.limits.max_file_bytes)
            if tree.limits.max_file_bytes > (16 << 20)
            else None
        )
        max_units = (
            max(ex.MAX_UNITS, 200_000)
            if tree.limits.max_file_bytes > (16 << 20)
            else None
        )
        try:
            status, passages, _ = ex.document_text(
                text,
                "DAT document text",
                max_text_chars=max_text_chars,
                max_units=max_units,
            )
        except ValueError:
            doc["status"] = "held"
            meta["reason"] = "text_policy_or_limit"
            return doc
        doc.update(status=status, passages=passages)
    if missing:
        doc["status"] = "partial" if doc["passages"] else "held"
    return doc


def iter_documents(
    root: Path,
    production: str,
    *,
    text_mode: str | None = None,
    profile: str = "standard",
    limits: IntakeLimits | None = None,
) -> Iterator[dict]:
    """Yield canonical source occurrences; exhaust inside one all-or-nothing transaction.

    `root` must be wholly approved for one audience and remain frozen for the
    *entire* iteration. Every ancestor is opened without following symlinks.
    Recursion admits regular files on the root device (or same Linux mount on
    overlay filesystems), not symlinks, sockets, devices, FIFOs or other mounts.
    This isn't a writing-process lock or hostile-filesystem sandbox. Use a
    read-only mount: same-mount bind trees and hard links belong to the approved
    tree. Inode/type/timestamps/size are checked across inventory and reads, and
    rechecked before normal exhaustion. A change or fatal budget failure can be
    reported after earlier yields.

    `production` is validated but not embedded in keys: the caller qualifies
    them. `file:<exact relative POSIX path>` and `dat:<JSON [relative loadfile,
    identity role, identity value]>` are disjoint. DAT uses explicit DOCID, else
    starting Bates. Reordering rows and changing wording don't change the key;
    duplicate logical identities within one DAT abort. Sidecars, natives and
    unrelated loose files are *also* physical occurrences. DAT/OPT controls are
    not physical documents. Never use this traversal as a DAT rendition ACL.

    DAT needs a header with DOCID/BEGBATES or an alias in `_FIELDS`. Comma,
    tab, or DC4/thorn delimiters, doubled qualifiers, quoted newlines, a
    Concordance ® inline return, UTF BOMs and Windows-1252 are supported. No
    numeric conversion or filename/Bates/family guessing. `Extracted Text`
    (also spacing/case variants) requires exactly `text_mode='path'` or
    `'inline'`; explicit TEXTPATH and INLINETEXT do not. Repeated role aliases
    or malformed/ambiguous schema raise `IntakeError` before any result. A row
    with competing nonblank text renditions is held; a missing/unsafe reference
    is never replaced with another rendition. A text path must identify exactly
    one inventory file beneath the root or DAT's parent (either slash style,
    no absolute, drive, URI or '..'), with a plain-text extension. Native paths
    are references only. Parent and family fields are recorded as delivered,
    without inferring parenthood or resolving references to a different row.

    Seven-column OPT uses Y document breaks. Only one globally unambiguous
    group with exact first AND last supplied DAT Bates, unique page labels,
    and consistent optional page count is linked. `metadata.opt_pages` is an
    ordered list of strings, not OCR; unavailable image references are counted.
    Conflicting shared labels without a valid join set `metadata.opt_unresolved`.
    Image files are not opened to establish a join. Document-level supplied
    text has a document locator, never an OPT page locator.

    Status: `text`/`partial` for supported text/known omissions; `headers_only`
    for EML without an available body; `metadata_only` for no supplied text;
    `unsupported` for unknown format/missing optional PDF reader; `held` for
    unavailable references or policy limits; `failed` for unreadable content.
    No parser messages or tracebacks are attached. Fixed limits are declared
    at module top and in `_extract`, or selected via `profile='large'`.
    """
    if (
        not isinstance(production, str)
        or not production.strip()
        or "\x00" in production
    ):
        raise IntakeError("A nonblank production label is required.")
    if text_mode not in (None, "path", "inline"):
        raise IntakeError("text_mode must be 'path', 'inline' or None.")
    active_limits = limits if limits is not None else IntakeLimits.for_profile(profile)
    try:
        fd = _root_fd(root)
        try:
            tree = _Frozen(fd, limits=active_limits)
            records, groups = _controls(tree, text_mode)
            links, unresolved = _page_links(records, groups)
            physical = [
                p
                for p in sorted(tree.files)
                if PurePosixPath(p[-1]).suffix.lower() not in (".dat", ".opt")
            ]
            if len(physical) + len(records) > active_limits.max_documents:
                raise IntakeError(_LIMIT)
            used_chars = used_units = 0

            def bounded(doc):
                nonlocal used_chars, used_units
                used_chars += sum(len(p["text"]) for p in doc["passages"])
                used_units += len(doc["passages"])
                if (
                    used_chars > active_limits.max_delivered_chars
                    or used_units > active_limits.max_delivered_units
                ):
                    raise IntakeError(_LIMIT)
                return doc

            for path in physical:
                yield bounded(_physical(tree, path))
            for path, key, fields in records:
                yield bounded(_logical(tree, path, key, fields, links, unresolved))
            tree.check_all()
        finally:
            os.close(fd)
    except OSError:
        raise IntakeError(
            "The approved input is inaccessible or changed during intake."
        ) from None

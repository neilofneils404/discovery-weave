"""Built-in and operator-defined load-file intake dialects.

Dialects extend metadata/page load-file parsing (headers, delimiters, quotes,
encodings, page maps) and scoped relative path mapping without relaxing
read-only containment or introducing external dependencies.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

MAX_DIALECT_BYTES = 64 * 1024

CANONICAL_ROLES = frozenset(
    {
        "doc_id",
        "bates_start",
        "bates_end",
        "title",
        "custodian",
        "path",
        "inline",
        "native",
        "parent",
        "family_id",
        "family_start",
        "family_end",
    }
)

PAGE_ROLES = frozenset(
    {
        "doc_id",
        "page_id",
        "image",
        "marker",
        "page_count",
    }
)

DEFAULT_FIELDS: dict[str, tuple[str, ...]] = {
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

DEFAULT_PAGE_FIELDS: dict[str, tuple[str, ...]] = {
    "doc_id": ("DOCID", "DOCUMENTID", "CONTROLNUMBER", "BEGBATES", "BEGDOC", "DOCKEY"),
    "page_id": ("PAGEID", "IMAGEKEY", "PAGENO", "BATES", "KEY"),
    "image": ("IMAGEPATH", "IMAGE", "IMGPATH", "FILEPATH", "TIFFPATH", "PATH"),
    "marker": ("MARKER", "BREAK", "DOCBREAK", "FIRSTPAGE", "START"),
    "page_count": ("PAGECOUNT", "PAGES", "LENGTH", "COUNT"),
}

ALLOWED_ENCODINGS = frozenset(
    {
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "utf-32",
        "utf-32-le",
        "utf-32-be",
        "cp1252",
        "windows-1252",
        "latin-1",
        "iso-8859-1",
        "ascii",
    }
)

_PAGE_FORMATS = frozenset({"opt", "lfp", "delimited", "none"})
_TEXT_MODES = frozenset({"path", "inline"})

_ALLOWED_JSON_KEYS = frozenset(
    {
        "name",
        "dat_files",
        "dat_extensions",
        "dat_delimiter",
        "dat_quote",
        "inline_newline",
        "dat_encoding",
        "text_encoding",
        "text_mode",
        "inherit_default_fields",
        "fields",
        "ambiguous_text_headers",
        "page_format",
        "page_files",
        "page_extensions",
        "page_encoding",
        "page_delimiter",
        "page_quote",
        "page_has_header",
        "page_fields",
        "strip_path_prefixes",
        "text_roots",
        "native_roots",
        "image_roots",
    }
)


class DialectError(ValueError):
    """Fixed, content-free error raised for invalid intake dialect settings."""


def clean_header(value: str) -> str:
    return re.sub(r"[\s_.-]+", "", value.strip().upper())


def _normalize_encoding(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DialectError("The intake dialect contains an invalid encoding.")
    norm = value.strip().lower().replace("_", "-")
    if norm not in ALLOWED_ENCODINGS:
        raise DialectError("The intake dialect specifies an unsupported encoding.")
    return norm


def _normalize_char(value: object, *, allow_none: bool, message: str) -> str | None:
    if value is None:
        if allow_none:
            return None
        raise DialectError(message)
    if not isinstance(value, str) or len(value) != 1 or value in ("\r", "\n", "\x00"):
        raise DialectError(message)
    return value


def _normalize_ext_tuple(value: object, message: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DialectError(message)
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise DialectError(message)
        ext = item.strip().lower()
        if (
            not ext.startswith(".")
            or len(ext) < 2
            or "/" in ext
            or "\\" in ext
            or "\x00" in ext
        ):
            raise DialectError(message)
        if ext not in seen:
            seen.add(ext)
            out.append(ext)
    return tuple(out)


def _normalize_rel_file(value: object, message: str) -> str:
    if not isinstance(value, str):
        raise DialectError(message)
    norm = value.replace("\\", "/").strip()
    if (
        not norm
        or norm.startswith("/")
        or ":" in norm
        or "\x00" in norm
        or "\r" in norm
        or "\n" in norm
    ):
        raise DialectError(message)
    parts = norm.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise DialectError(message)
    return "/".join(parts)


def _normalize_rel_files(value: object, message: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DialectError(message)
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        norm = _normalize_rel_file(item, message)
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return tuple(out)


def _normalize_roots(value: object, message: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DialectError(message)
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise DialectError(message)
        norm = item.replace("\\", "/").strip()
        if norm.endswith("/"):
            norm = norm.rstrip("/")
        if (
            not norm
            or norm.startswith("/")
            or ":" in norm
            or "\x00" in norm
            or "\r" in norm
            or "\n" in norm
        ):
            raise DialectError(message)
        parts = norm.split("/")
        if any(p in ("", ".", "..") for p in parts):
            raise DialectError(message)
        clean = "/".join(parts)
        if clean not in seen:
            seen.add(clean)
            out.append(clean)
    return tuple(out)


def _normalize_prefixes(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DialectError("The intake dialect contains an invalid path prefix.")
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise DialectError("The intake dialect contains an invalid path prefix.")
        if "\x00" in item or "\r" in item or "\n" in item:
            raise DialectError("The intake dialect contains an invalid path prefix.")
        norm = item.replace("\\", "/")
        stripped = norm.strip("/")
        if not stripped:
            raise DialectError("The intake dialect contains an invalid path prefix.")
        parts = norm.split("/")
        if any(p in (".", "..") for p in parts):
            raise DialectError("The intake dialect contains an invalid path prefix.")
        if re.fullmatch(r"[A-Za-z]:", stripped):
            raise DialectError("The intake dialect contains an invalid path prefix.")
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
    return tuple(out)


def _normalize_field_map(
    raw_fields: object,
    *,
    allowed_roles: frozenset[str],
    base_fields: Mapping[str, tuple[str, ...]],
    inherit_defaults: bool,
    message: str,
) -> MappingProxyType[str, tuple[str, ...]]:
    if not isinstance(raw_fields, Mapping):
        raise DialectError(message)
    merged: dict[str, list[str]] = {}
    if inherit_defaults:
        for role in allowed_roles:
            merged[role] = list(base_fields.get(role, ()))
    else:
        for role in allowed_roles:
            merged[role] = []

    for role, aliases in raw_fields.items():
        if not isinstance(role, str) or role not in allowed_roles:
            raise DialectError(message)
        if not isinstance(aliases, (list, tuple)):
            raise DialectError(message)
        existing = set(merged[role])
        for alias in aliases:
            if not isinstance(alias, str):
                raise DialectError(message)
            cleaned = clean_header(alias)
            if not cleaned:
                raise DialectError(message)
            if cleaned not in existing:
                existing.add(cleaned)
                merged[role].append(cleaned)

    seen_aliases: dict[str, str] = {}
    frozen: dict[str, tuple[str, ...]] = {}
    for role in sorted(allowed_roles):
        cleaned_list = tuple(merged[role])
        for alias in cleaned_list:
            owner = seen_aliases.get(alias)
            if owner is not None and owner != role:
                raise DialectError(
                    "The intake dialect maps the same header alias to multiple roles."
                )
            seen_aliases[alias] = role
        frozen[role] = cleaned_list
    return MappingProxyType(frozen)


def _normalize_ambiguous_headers(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        raise DialectError(
            "The intake dialect contains an invalid ambiguous text header."
        )
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise DialectError(
                "The intake dialect contains an invalid ambiguous text header."
            )
        cleaned = clean_header(item)
        if not cleaned:
            raise DialectError(
                "The intake dialect contains an invalid ambiguous text header."
            )
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return tuple(out)


@dataclass(frozen=True)
class LoadDialect:
    """Validated load-file parsing and scoped relative path mapping profile."""

    name: str = "default"
    dat_files: tuple[str, ...] = ()
    dat_extensions: tuple[str, ...] = (".dat",)
    dat_delimiter: str | None = None
    dat_quote: str | None = None
    inline_newline: str | None = None
    dat_encoding: str | None = None
    text_encoding: str | None = None
    text_mode: str | None = None
    inherit_default_fields: bool = True
    fields: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType(DEFAULT_FIELDS)
    )
    ambiguous_text_headers: tuple[str, ...] = ("EXTRACTEDTEXT",)
    page_format: str = "opt"
    page_files: tuple[str, ...] = ()
    page_extensions: tuple[str, ...] = (".opt",)
    page_encoding: str | None = None
    page_delimiter: str = ","
    page_quote: str = '"'
    page_has_header: bool = True
    page_fields: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType(DEFAULT_PAGE_FIELDS)
    )
    strip_path_prefixes: tuple[str, ...] = ()
    text_roots: tuple[str, ...] = ()
    native_roots: tuple[str, ...] = ()
    image_roots: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.name, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", self.name.strip())
        ):
            raise DialectError("The intake dialect name is invalid.")
        object.__setattr__(self, "name", self.name.strip())

        if not isinstance(self.inherit_default_fields, bool):
            raise DialectError("The intake dialect contains an invalid flag.")
        if not isinstance(self.page_has_header, bool):
            raise DialectError("The intake dialect contains an invalid flag.")

        dat_files = _normalize_rel_files(
            self.dat_files, "The intake dialect contains an invalid DAT path."
        )
        dat_extensions = _normalize_ext_tuple(
            self.dat_extensions,
            "The intake dialect contains an invalid DAT extension.",
        )
        if not dat_files and not dat_extensions:
            raise DialectError("The intake dialect must identify at least one DAT source.")
        object.__setattr__(self, "dat_files", dat_files)
        object.__setattr__(self, "dat_extensions", dat_extensions)

        dat_delim = _normalize_char(
            self.dat_delimiter,
            allow_none=True,
            message="The intake dialect contains an invalid DAT delimiter.",
        )
        dat_quote = _normalize_char(
            self.dat_quote,
            allow_none=True,
            message="The intake dialect contains an invalid DAT quote character.",
        )
        if dat_delim is not None and dat_quote is not None and dat_delim == dat_quote:
            raise DialectError(
                "The intake dialect DAT delimiter and quote character must differ."
            )
        object.__setattr__(self, "dat_delimiter", dat_delim)
        object.__setattr__(self, "dat_quote", dat_quote)

        if self.inline_newline is not None:
            if (
                not isinstance(self.inline_newline, str)
                or len(self.inline_newline) > 4
                or any(ch in self.inline_newline for ch in ("\r", "\n", "\x00"))
            ):
                raise DialectError(
                    "The intake dialect contains an invalid inline newline token."
                )

        object.__setattr__(
            self, "dat_encoding", _normalize_encoding(self.dat_encoding)
        )
        object.__setattr__(
            self, "text_encoding", _normalize_encoding(self.text_encoding)
        )
        object.__setattr__(
            self, "page_encoding", _normalize_encoding(self.page_encoding)
        )

        if self.text_mode is not None:
            if not isinstance(self.text_mode, str) or self.text_mode not in _TEXT_MODES:
                raise DialectError("The intake dialect specifies an invalid text_mode.")

        fields = _normalize_field_map(
            self.fields,
            allowed_roles=CANONICAL_ROLES,
            base_fields=DEFAULT_FIELDS,
            inherit_defaults=(
                False
                if isinstance(self.fields, MappingProxyType)
                else self.inherit_default_fields
            ),
            message="The intake dialect contains an invalid field mapping.",
        )
        # Keep caller-supplied mappings directly validated without silent re-merge if already normalized
        object.__setattr__(self, "fields", fields)

        ambiguous = _normalize_ambiguous_headers(self.ambiguous_text_headers)
        object.__setattr__(self, "ambiguous_text_headers", ambiguous)

        roles = {}
        for role, aliases in fields.items():
            for alias in aliases:
                roles[alias] = role
        for amb in ambiguous:
            if amb in roles:
                raise DialectError(
                    "The intake dialect maps an ambiguous text column to a fixed role."
                )

        if not isinstance(self.page_format, str) or self.page_format not in _PAGE_FORMATS:
            raise DialectError("The intake dialect specifies an unsupported page format.")

        page_files = _normalize_rel_files(
            self.page_files, "The intake dialect contains an invalid page-map path."
        )
        page_extensions = _normalize_ext_tuple(
            self.page_extensions,
            "The intake dialect contains an invalid page-map extension.",
        )
        object.__setattr__(self, "page_files", page_files)
        object.__setattr__(self, "page_extensions", page_extensions)

        page_delim = _normalize_char(
            self.page_delimiter,
            allow_none=False,
            message="The intake dialect contains an invalid page delimiter.",
        )
        page_quote = _normalize_char(
            self.page_quote,
            allow_none=False,
            message="The intake dialect contains an invalid page quote character.",
        )
        if page_delim == page_quote:
            raise DialectError(
                "The intake dialect page delimiter and quote character must differ."
            )
        object.__setattr__(self, "page_delimiter", page_delim)
        object.__setattr__(self, "page_quote", page_quote)

        page_fields = _normalize_field_map(
            self.page_fields,
            allowed_roles=PAGE_ROLES,
            base_fields=DEFAULT_PAGE_FIELDS,
            inherit_defaults=False,
            message="The intake dialect contains an invalid page field mapping.",
        )
        object.__setattr__(self, "page_fields", page_fields)

        overlap_files = set(dat_files) & set(page_files)
        overlap_exts = set(dat_extensions) & set(page_extensions)
        if overlap_files or (self.page_format != "none" and overlap_exts):
            raise DialectError(
                "The intake dialect uses overlapping paths or extensions for DAT and page files."
            )

        object.__setattr__(
            self, "strip_path_prefixes", _normalize_prefixes(self.strip_path_prefixes)
        )
        object.__setattr__(
            self,
            "text_roots",
            _normalize_roots(
                self.text_roots, "The intake dialect contains an invalid text root."
            ),
        )
        object.__setattr__(
            self,
            "native_roots",
            _normalize_roots(
                self.native_roots, "The intake dialect contains an invalid native root."
            ),
        )
        object.__setattr__(
            self,
            "image_roots",
            _normalize_roots(
                self.image_roots, "The intake dialect contains an invalid image root."
            ),
        )

    def role_lookup(self) -> dict[str, str]:
        return {
            alias: role for role, aliases in self.fields.items() for alias in aliases
        }

    def page_role_lookup(self) -> dict[str, str]:
        return {
            alias: role
            for role, aliases in self.page_fields.items()
            for alias in aliases
        }

    def is_dat_path(self, rel_path: str) -> bool:
        if rel_path in self.dat_files:
            return True
        lower = rel_path.lower()
        return any(lower.endswith(ext) for ext in self.dat_extensions)

    def is_page_path(self, rel_path: str) -> bool:
        if self.page_format == "none":
            return False
        if rel_path in self.page_files:
            return True
        lower = rel_path.lower()
        return any(lower.endswith(ext) for ext in self.page_extensions)

    def root_parts(self, kind: str) -> tuple[tuple[str, ...], ...]:
        if kind == "text":
            roots = self.text_roots
        elif kind == "native":
            roots = self.native_roots
        elif kind == "image":
            roots = self.image_roots
        else:
            raise DialectError("Unknown intake path root kind.")
        return tuple(tuple(r.split("/")) for r in roots)


def _make_dialect(
    *,
    name: str,
    inherit_default_fields: bool = True,
    fields: Mapping[str, tuple[str, ...] | list[str]] | None = None,
    page_fields: Mapping[str, tuple[str, ...] | list[str]] | None = None,
    **kwargs: object,
) -> LoadDialect:
    if fields is None:
        normalized_fields = _normalize_field_map(
            {},
            allowed_roles=CANONICAL_ROLES,
            base_fields=DEFAULT_FIELDS,
            inherit_defaults=inherit_default_fields,
            message="The intake dialect contains an invalid field mapping.",
        )
    else:
        normalized_fields = _normalize_field_map(
            fields,
            allowed_roles=CANONICAL_ROLES,
            base_fields=DEFAULT_FIELDS,
            inherit_defaults=inherit_default_fields,
            message="The intake dialect contains an invalid field mapping.",
        )

    if page_fields is None:
        normalized_page_fields = _normalize_field_map(
            {},
            allowed_roles=PAGE_ROLES,
            base_fields=DEFAULT_PAGE_FIELDS,
            inherit_defaults=True,
            message="The intake dialect contains an invalid page field mapping.",
        )
    else:
        normalized_page_fields = _normalize_field_map(
            page_fields,
            allowed_roles=PAGE_ROLES,
            base_fields=DEFAULT_PAGE_FIELDS,
            inherit_defaults=inherit_default_fields,
            message="The intake dialect contains an invalid page field mapping.",
        )

    return LoadDialect(
        name=name,
        inherit_default_fields=inherit_default_fields,
        fields=normalized_fields,
        page_fields=normalized_page_fields,
        **kwargs,
    )


BUILTIN_DIALECTS: dict[str, LoadDialect] = {
    "default": _make_dialect(name="default"),
    "ipro-lfp": _make_dialect(
        name="ipro-lfp",
        page_format="lfp",
        page_extensions=(".lfp",),
    ),
    "pipe-dat": _make_dialect(
        name="pipe-dat",
        dat_delimiter="|",
        dat_quote='"',
        fields={
            "bates_start": ("PRODBEG",),
            "bates_end": ("PRODEND",),
            "path": ("OCRFILE",),
        },
        page_format="opt",
        page_extensions=(".opt",),
    ),
}


def get_dialect(name: str = "default") -> LoadDialect:
    if not isinstance(name, str) or name not in BUILTIN_DIALECTS:
        raise DialectError("Unknown built-in intake dialect.")
    return BUILTIN_DIALECTS[name]


def dialect_template() -> dict[str, object]:
    """Return a JSON-serializable starter template for custom vendor dialects."""
    return {
        "name": "custom-vendor",
        "dat_files": ["MANIFEST/records.psv"],
        "dat_extensions": [],
        "dat_delimiter": "|",
        "dat_quote": '"',
        "inline_newline": "¶",
        "dat_encoding": "cp1252",
        "text_encoding": "utf-8",
        "text_mode": "path",
        "inherit_default_fields": True,
        "fields": {
            "doc_id": ["RECORD_ID"],
            "bates_start": ["FIRST_BATES"],
            "bates_end": ["LAST_BATES"],
            "title": ["DOC_SUBJECT"],
            "custodian": ["OWNER_NAME"],
            "path": ["OCR_LINK"],
            "native": ["NATIVE_LINK"],
            "parent": ["PARENT_RECORD"],
            "family_start": ["FAMILY_FIRST"],
            "family_end": ["FAMILY_LAST"],
        },
        "ambiguous_text_headers": ["EXTRACTEDTEXT", "TEXT_COL"],
        "page_format": "delimited",
        "page_files": ["MANIFEST/pages.map"],
        "page_extensions": [],
        "page_delimiter": "|",
        "page_quote": '"',
        "page_has_header": True,
        "page_fields": {
            "doc_id": ["RECORD_ID"],
            "page_id": ["PAGE_ID"],
            "image": ["IMAGE_LINK"],
            "marker": ["BREAK"],
            "page_count": ["PAGE_COUNT"],
        },
        "strip_path_prefixes": ["D:\\VENDOR_EXPORT\\"],
        "text_roots": ["TEXT"],
        "native_roots": ["NATIVES"],
        "image_roots": ["IMAGES"],
    }


def load_dialect_file(path: str | Path) -> LoadDialect:
    """Safely load and validate a JSON intake dialect file without following symlinks."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        fd = os.open(os.fspath(path), flags)
    except OSError:
        raise DialectError("Unable to open the intake dialect file.") from None

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise DialectError("The intake dialect path is not a regular file.")
        if st.st_size > MAX_DIALECT_BYTES:
            raise DialectError("The intake dialect file exceeds the maximum size.")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 8192)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DIALECT_BYTES:
                raise DialectError("The intake dialect file exceeds the maximum size.")
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    finally:
        os.close(fd)

    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise DialectError("The intake dialect file is not valid UTF-8 JSON.") from None

    if not isinstance(raw, dict):
        raise DialectError("The intake dialect JSON must be an object.")

    unknown = set(raw) - _ALLOWED_JSON_KEYS
    if unknown:
        raise DialectError("The intake dialect contains an unsupported key.")

    name = raw.get("name", "custom")
    if not isinstance(name, str) or name.strip() in BUILTIN_DIALECTS:
        raise DialectError(
            "The custom intake dialect name is invalid or collides with a built-in dialect."
        )

    inherit_defaults = raw.get("inherit_default_fields", True)
    if not isinstance(inherit_defaults, bool):
        raise DialectError("The intake dialect contains an invalid flag.")

    dat_files = raw.get("dat_files", ())
    if "dat_extensions" in raw:
        dat_extensions = raw["dat_extensions"]
    elif raw.get("dat_files"):
        dat_extensions = ()
    else:
        dat_extensions = (".dat",)

    page_format = raw.get("page_format", "opt")
    page_files = raw.get("page_files", ())
    if "page_extensions" in raw:
        page_extensions = raw["page_extensions"]
    elif raw.get("page_files") or page_format == "none":
        page_extensions = ()
    elif page_format == "lfp":
        page_extensions = (".lfp",)
    elif page_format == "opt":
        page_extensions = (".opt",)
    else:
        page_extensions = ()

    return _make_dialect(
        name=name,
        inherit_default_fields=inherit_defaults,
        fields=raw.get("fields"),
        page_fields=raw.get("page_fields"),
        dat_files=dat_files,
        dat_extensions=dat_extensions,
        dat_delimiter=raw.get("dat_delimiter"),
        dat_quote=raw.get("dat_quote"),
        inline_newline=raw.get("inline_newline"),
        dat_encoding=raw.get("dat_encoding"),
        text_encoding=raw.get("text_encoding"),
        text_mode=raw.get("text_mode"),
        ambiguous_text_headers=raw.get("ambiguous_text_headers", ("EXTRACTEDTEXT",)),
        page_format=page_format,
        page_files=page_files,
        page_extensions=page_extensions,
        page_encoding=raw.get("page_encoding"),
        page_delimiter=raw.get("page_delimiter", ","),
        page_quote=raw.get("page_quote", '"'),
        page_has_header=raw.get("page_has_header", True),
        strip_path_prefixes=raw.get("strip_path_prefixes", ()),
        text_roots=raw.get("text_roots", ()),
        native_roots=raw.get("native_roots", ()),
        image_roots=raw.get("image_roots", ()),
    )


def resolve_dialect(
    dialect: str | LoadDialect | None = None,
    dialect_file: str | Path | None = None,
) -> LoadDialect:
    if isinstance(dialect, LoadDialect):
        if dialect_file is not None:
            raise DialectError("Cannot combine a dialect object with dialect_file.")
        return dialect
    if dialect_file is not None:
        if dialect is not None and dialect != "default":
            raise DialectError("Cannot combine --dialect and --dialect-file.")
        return load_dialect_file(dialect_file)
    return get_dialect(dialect or "default")

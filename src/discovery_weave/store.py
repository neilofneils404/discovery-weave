"""A local, additive case index. All query results refer to current passages.

A path names a case directory (containing ``index.sqlite3``), or an explicit
``.db``, ``.sqlite`` or ``.sqlite3`` file. Use a directory controlled by the
caller. New case directories/files are private; existing permissions are not
changed. The index uses rollback journals, not WAL. Readers open SQLite in
mode=ro and never initialize or repair it. This is not an encrypted store or a
secure-erasure mechanism; replacements change the logical queryable contents.

Each ingest is one transaction. A production and its document key identify an
occurrence, not a title, Bates number, or file hash. Only supplied passages are
indexed; metadata is not synthesized into quotable text. Nonblank passages are
eligible for the optional, single-encoder vector lane. No model is downloaded
or implicitly selected here.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import re
import sqlite3
import stat
import struct
from collections.abc import Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from itertools import chain
from numbers import Real
from pathlib import Path
from typing import Protocol


class Encoder(Protocol):
    @property
    def identity(self) -> str: ...

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class IndexFormatError(ValueError):
    """The path is not a supported Discovery Weave index."""


class VectorError(ValueError):
    """The requested encoder or its output cannot be used for cosine search."""


MAX_RESULTS = 200
MAX_QUERY_CHARS = 4096
MAX_KEYWORD_TERMS = 64
ENCODE_BATCH_SIZE = 32
MAX_DIMENSIONS = 16384
_APP_ID = int.from_bytes(b"DWIX", "big")
_VERSION = 1
_FORMAT = "discovery-weave.case-index"
_WORD = re.compile(r"[^\W_]+")
_DDL = (
    """CREATE TABLE weave_format (
           singleton INTEGER PRIMARY KEY CHECK(singleton=1), format TEXT NOT NULL,
           encoder_identity TEXT, dimensions INTEGER,
           CHECK ((encoder_identity IS NULL AND dimensions IS NULL) OR
                  (encoder_identity IS NOT NULL AND dimensions IS NOT NULL AND dimensions>0))
       )""",
    """CREATE TABLE documents (
           document_id TEXT PRIMARY KEY NOT NULL, production TEXT NOT NULL, source_key TEXT NOT NULL,
           title TEXT NOT NULL, status TEXT NOT NULL, bates_start TEXT, bates_end TEXT, custodian TEXT,
           metadata TEXT NOT NULL, bates_prefix TEXT, bates_width INTEGER, fingerprint TEXT NOT NULL,
           UNIQUE(production, source_key)
       )""",
    "CREATE INDEX bates_first ON documents(bates_start)",
    "CREATE INDEX bates_last ON documents(bates_end)",
    "CREATE INDEX bates_range ON documents(bates_prefix, bates_width, bates_start, bates_end)",
    """CREATE TABLE passages (
           rid INTEGER PRIMARY KEY, passage_id TEXT NOT NULL UNIQUE,
           document_id TEXT NOT NULL REFERENCES documents ON DELETE CASCADE,
           position INTEGER NOT NULL, locator TEXT NOT NULL, eligible INTEGER NOT NULL CHECK(eligible IN (0,1))
       )""",
    "CREATE INDEX passage_order ON passages(document_id, position)",
    # This ordinary FTS5 table owns both the original text and its postings.
    # Its rowid is assigned by passages; the two writes share one transaction.
    "CREATE VIRTUAL TABLE passage_text USING fts5(text, tokenize='unicode61')",
    """CREATE TABLE vectors (
           rid INTEGER PRIMARY KEY REFERENCES passages(rid) ON DELETE CASCADE,
           coordinates BLOB NOT NULL, norm REAL NOT NULL CHECK(norm>0)
       )""",
)
_UPSERT = """INSERT INTO documents(document_id,production,source_key,title,status,bates_start,bates_end,
                                   custodian,metadata,bates_prefix,bates_width,fingerprint)
             VALUES(:document_id,:production,:key,:title,:status,:bates_start,:bates_end,
                    :custodian,:metadata,:bates_prefix,:bates_width,:fingerprint)
             ON CONFLICT(document_id) DO UPDATE SET title=excluded.title,status=excluded.status,
                 bates_start=excluded.bates_start,bates_end=excluded.bates_end,custodian=excluded.custodian,
                 metadata=excluded.metadata,bates_prefix=excluded.bates_prefix,bates_width=excluded.bates_width,
                 fingerprint=excluded.fingerprint"""
_FROM = """ FROM passages p JOIN documents d ON d.document_id=p.document_id
            JOIN passage_text ON passage_text.rowid=p.rid """
_CARD = (
    "p.passage_id, p.document_id, p.position, p.locator, passage_text.text, "
    "d.production, d.title, d.bates_start, d.bates_end, d.custodian"
)
_DOC = "d.document_id, d.production, d.source_key AS key, d.title, d.status, d.bates_start, d.bates_end, d.custodian, d.metadata"


@contextmanager
def _transaction(db: sqlite3.Connection, *, write: bool = False):
    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _case_path(path: Path) -> Path:
    path = Path(path).absolute()
    if path.is_symlink():
        raise IndexFormatError("Use a case path, not a symbolic link.")
    if not path.is_dir() and (
        path.exists() or path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
    ):
        return path
    return path / "index.sqlite3"


def _check_file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise IndexFormatError(
            "Expected a regular case file, not a link or special file."
        )


def _check_format(db: sqlite3.Connection) -> None:
    try:
        application = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        marker = (
            db.execute("SELECT format FROM weave_format WHERE singleton=1").fetchone()
            if application == _APP_ID and version == _VERSION
            else None
        )
    except sqlite3.DatabaseError as exc:
        raise IndexFormatError(
            "Missing or unreadable Discovery Weave schema marker."
        ) from exc
    if application != _APP_ID:
        raise IndexFormatError(
            "Not a Discovery Weave case index; existing file left in place."
        )
    if version != _VERSION:
        raise IndexFormatError("Unsupported Discovery Weave schema version.")
    if marker is None or marker[0] != _FORMAT:
        raise IndexFormatError("Unsupported Discovery Weave schema marker.")


def _preflight(path: Path, readonly: bool) -> None:
    _check_file(path)
    uri = path.as_uri() + "?mode=ro"
    # Only SQLite opens existing DB files. Opening/closing a Python file to
    # sniff its header can drop the entire process's POSIX SQLite reservations.
    # The immutable probe checks ONLY permanent format markers, without journal
    # recovery or WAL sidecar creation on a foreign DB. Never query content or
    # the active encoder from it; the live connection verifies the markers again.
    with closing(
        sqlite3.connect(uri + "&immutable=1", uri=True, isolation_level=None)
    ) as probe:
        probe.execute("PRAGMA trusted_schema=OFF")
        _check_format(probe)
    # Probe the owned database's journal policy read-only. Exclusive locking
    # mode avoids allocating shared WAL state merely to ask about that policy.
    # Actual readers and writers use ordinary SQLite locks, not exclusive mode.
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as probe:
        probe.execute("PRAGMA locking_mode=EXCLUSIVE")
        try:
            journal = probe.execute("PRAGMA journal_mode").fetchone()[0]
        except sqlite3.OperationalError as exc:
            name = getattr(exc, "sqlite_errorname", "")
            if name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
                raise
            if (
                not readonly
                and name.startswith("SQLITE_READONLY")
                and path.with_name(path.name + "-journal").is_file()
            ):
                return  # An explicit writer can recover a known index's hot rollback journal.
            raise IndexFormatError(
                "Could not open as a rollback-journal index; WAL is not supported."
            ) from exc
        if journal != "delete":
            raise IndexFormatError(
                "Only rollback-journal cases are supported; WAL mode is not opened."
            )


def _text(value, label: str, *, blank: bool = False) -> str:
    if not isinstance(value, str) or (not blank and not value.strip()):
        raise ValueError(
            f"{label} must be a {'string' if blank else 'nonblank string'}."
        )
    return value  # Validate without stripping or case-normalizing an identifier.


def _query(value: str) -> str:
    value = _text(value, "query")
    if len(value) > MAX_QUERY_CHARS:
        raise ValueError(f"Query exceeds {MAX_QUERY_CHARS} characters.")
    return value


def _limit(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_RESULTS:
        raise ValueError(f"limit must be an integer from 1 through {MAX_RESULTS}.")
    return value


def _contains_ci(text, folded_needle: str) -> int:
    if isinstance(text, str) and folded_needle in text.casefold():
        return 1
    return 0


def _scope(
    production: str | None = None,
    document_id: str | None = None,
    custodian: str | None = None,
) -> tuple[str, tuple]:
    clauses: list[str] = []
    params: list[str] = []
    if production is not None:
        clauses.append(" AND d.production=?")
        params.append(_text(production, "production"))
    if document_id is not None:
        clauses.append(" AND d.document_id=?")
        params.append(_text(document_id, "document_id"))
    if custodian is not None:
        clauses.append(" AND d.custodian=?")
        params.append(_text(custodian, "custodian"))
    return "".join(clauses), tuple(params)


def _json(value) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def _digest(fields: Iterable[str]) -> str:
    h = hashlib.sha256()
    for field in fields:
        part = field.encode("utf-8")
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


def _bates_shape(value: str | None) -> tuple[str | None, int]:
    if value:
        prefix = value.rstrip("0123456789")
        if len(prefix) < len(value):
            return prefix, len(value) - len(prefix)
    return None, 0


def _prepare(production: str, raw: dict) -> tuple[dict, list[tuple[str, str, str]]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("passages"), list):
        raise ValueError("A document must be a mapping with a passages list.")
    key = _text(raw.get("key"), "key")
    did = "d_" + _digest(("document/1", production, key))
    doc: dict = {
        "document_id": did,
        "production": production,
        "key": key,
        "title": _text(raw.get("title"), "title", blank=True),
        "status": _text(raw.get("status"), "status"),
    }
    for field in ("bates_start", "bates_end", "custodian"):
        value = raw.get(field)
        doc[field] = None if value is None else _text(value, field, blank=True)
    metadata = raw.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be a JSON object.")
    try:
        doc["metadata"] = _json(metadata)
        if json.loads(doc["metadata"]) != metadata:
            raise ValueError  # e.g. an integer key silently converted to a string
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError(
            "metadata must contain finite JSON values and string object keys."
        ) from exc
    prefix, width = _bates_shape(doc["bates_start"])
    ranged = (
        width
        and (prefix, width) == _bates_shape(doc["bates_end"])
        and doc["bates_start"] <= doc["bates_end"]
    )
    doc.update(
        bates_prefix=prefix if ranged else None, bates_width=width if ranged else None
    )
    passages = []
    repeats: dict[str, int] = {}
    for item in raw["passages"]:
        if not isinstance(item, dict):
            raise ValueError("Each passage must have a locator and text.")
        locator = _text(item.get("locator"), "locator")
        text = _text(item.get("text"), "text", blank=True)
        binding = _digest(("content/1", locator, text))
        n = repeats.get(binding, 0)
        repeats[binding] = n + 1
        pid = "p_" + _digest(("passage/1", did, binding, str(n)))
        passages.append((pid, locator, text))
    doc["fingerprint"] = _digest(
        chain(("version/1", _json(doc)), (p[0] for p in passages))
    )
    return doc, passages


def _apply(
    db: sqlite3.Connection, doc: dict, passages: list[tuple[str, str, str]]
) -> str:
    did = doc["document_id"]
    prev = db.execute(
        "SELECT fingerprint,production,source_key FROM documents WHERE document_id=?",
        (did,),
    ).fetchone()
    if prev is not None:
        if (prev["production"], prev["source_key"]) != (doc["production"], doc["key"]):
            raise IndexFormatError("Document ID collision.")
        if prev["fingerprint"] == doc["fingerprint"]:
            return "unchanged"
    db.execute(_UPSERT, doc)
    old = {
        r["passage_id"]: (r["rid"], r["position"])
        for r in db.execute(
            "SELECT passage_id,rid,position FROM passages WHERE document_id=?", (did,)
        )
    }
    # Unchanged content/locator pairs retain both citations and compatible vectors,
    # even if they move. Other passages, their postings and their vectors disappear.
    obsolete = old.keys() - {p[0] for p in passages}
    for sql in (
        "DELETE FROM passage_text WHERE rowid=?",
        "DELETE FROM passages WHERE rid=?",
    ):
        db.executemany(sql, ((old[pid][0],) for pid in obsolete))
    for position, (pid, locator, text) in enumerate(passages):
        if pid in old:
            rid, previous_position = old[pid]
            if previous_position != position:
                db.execute(
                    "UPDATE passages SET position=? WHERE rid=?", (position, rid)
                )
        else:
            rid = db.execute(
                "INSERT INTO passages(passage_id,document_id,position,locator,eligible) VALUES(?,?,?,?,?)",
                (pid, did, position, locator, bool(text.strip())),
            ).lastrowid
            db.execute("INSERT INTO passage_text(rowid,text) VALUES(?,?)", (rid, text))
    return "inserted" if prev is None else "updated"


def _identity(encoder: Encoder) -> str:
    try:
        return _text(encoder.identity, "encoder identity")
    except Exception as exc:
        raise VectorError("A stable, nonblank encoder identity is required.") from exc


def _encode(encoder: Encoder, texts: list[str]) -> Sequence:
    expected = len(texts)  # A third-party encoder receives a mutable input list.
    try:
        output = encoder.encode(texts)
    except Exception as exc:
        raise VectorError("Encoder failed to encode the requested text.") from exc
    if not isinstance(output, (list, tuple)) or len(output) != expected:
        raise VectorError("Encoder must return exactly one vector for each input text.")
    return output


def _unit(vector, dimensions: int | None) -> tuple[float, ...]:
    if not isinstance(vector, (list, tuple)) or not 1 <= len(vector) <= MAX_DIMENSIONS:
        raise VectorError(
            f"Encoder vectors must contain 1 through {MAX_DIMENSIONS} coordinates."
        )
    if dimensions is not None and len(vector) != dimensions:
        raise VectorError("Encoder vector dimension does not match the stored profile.")
    if any(isinstance(x, bool) or not isinstance(x, Real) for x in vector):
        raise VectorError("Encoder coordinates must be real numbers.")
    try:
        values = tuple(float(x) for x in vector)
    except (ValueError, TypeError, OverflowError) as exc:
        raise VectorError("Encoder coordinates must be finite numbers.") from exc
    if not all(map(math.isfinite, values)) or not (scale := max(map(abs, values))):
        raise VectorError("Cosine requires a finite, nonzero vector.")
    scaled = tuple(x / scale for x in values)
    length = math.hypot(*scaled)
    return tuple(x / length for x in scaled)


def _profile(db: sqlite3.Connection) -> tuple[str | None, int | None]:
    identity, dimensions = db.execute(
        "SELECT encoder_identity,dimensions FROM weave_format WHERE singleton=1"
    ).fetchone()
    return identity, dimensions


def _missing(
    db: sqlite3.Connection, did: str | None = None, *, after: int = -1
) -> Iterator[tuple[int, str]]:
    # Keyset pages: never depend on a live cursor over the vector table while
    # changing it, and never materialize all text for a whole-case backfill.
    scope = " AND p.document_id=?" if did is not None else ""
    params = (did,) if did is not None else ()
    # Both keys have an index in their respective scope. Positions start at 0.
    page_key = "p.position" if did is not None else "p.rid"
    while True:
        # CROSS JOIN keeps SQLite on the ordered passage keys first. Starting
        # with FTS5 can scan and sort the whole case for every small page.
        rows = db.execute(
            f"SELECT p.rid,passage_text.text,{page_key} FROM passages p "
            f"CROSS JOIN passage_text ON passage_text.rowid=p.rid WHERE {page_key}>? AND p.eligible=1 "
            "AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.rid=p.rid)"
            + scope
            + f" ORDER BY {page_key} LIMIT ?",
            (after, *params, ENCODE_BATCH_SIZE),
        ).fetchall()
        for rid, text, _ in rows:
            yield rid, text
        if len(rows) < ENCODE_BATCH_SIZE:
            return
        after = rows[-1][2]


class _VectorWriter:
    def __init__(self, db: sqlite3.Connection, encoder: Encoder):
        self.db, self.encoder, self.identity = db, encoder, _identity(encoder)
        stored, self.dimensions = _profile(db)
        if stored is not None and stored != self.identity:
            raise VectorError(
                "Encoder identity does not match this index; use the original encoder or a new index."
            )
        self.pending: list[tuple[int, str]] = []
        self.added = self.batches = 0

    def add_missing(
        self, did: str | None = None, *, max_batches: int | None = None, after: int = -1
    ) -> int | None:
        """Return the last rid at a whole-case checkpoint, or None at exhaustion."""
        for row in _missing(self.db, did, after=after):
            self.pending.append(row)
            if len(self.pending) == ENCODE_BATCH_SIZE:
                self.flush()
                if max_batches is not None and self.batches >= max_batches:
                    return row[0]
        return None

    def flush(self) -> None:
        if not self.pending:
            return
        output = _encode(self.encoder, [text for _, text in self.pending])
        for (rid, _), raw in zip(self.pending, output):
            unit = _unit(raw, self.dimensions)
            if self.dimensions is None:
                self.dimensions = len(unit)
                self.db.execute(
                    "UPDATE weave_format SET encoder_identity=?,dimensions=? WHERE singleton=1",
                    (self.identity, self.dimensions),
                )
            layout = struct.Struct(f"<{self.dimensions}f")
            blob = layout.pack(*unit)
            # The norm is for the actual little-endian float32 values, after rounding.
            self.db.execute(
                "INSERT INTO vectors(rid,coordinates,norm) VALUES(?,?,?)",
                (rid, blob, math.hypot(*layout.unpack(blob))),
            )
        self.added += len(self.pending)
        self.batches += 1
        self.pending.clear()


def _coverage(
    db: sqlite3.Connection,
    production: str | None = None,
    document_id: str | None = None,
    custodian: str | None = None,
) -> dict:
    scope, params = _scope(production, document_id, custodian)
    eligible, embedded = db.execute(
        "SELECT count(*),count(v.rid) FROM passages p JOIN documents d ON d.document_id=p.document_id "
        "LEFT JOIN vectors v ON v.rid=p.rid WHERE p.eligible=1" + scope,
        params,
    ).fetchone()
    identity, dimensions = _profile(db)
    return {
        "eligible_passages": eligible,
        "embedded_passages": embedded,
        "missing_passages": eligible - embedded,
        "encoder_identity": identity,
        "dimensions": dimensions,
    }


def _keyword(
    db: sqlite3.Connection,
    query: str,
    limit: int,
    production: str | None = None,
    document_id: str | None = None,
    custodian: str | None = None,
) -> list[tuple[str, float]]:
    # Let unicode61, not Python's sometimes-expanding casefold(), normalize
    # both sides. A query copied from a passage must keep its token spelling.
    terms = dict.fromkeys(_WORD.findall(query))
    if len(terms) > MAX_KEYWORD_TERMS:
        raise ValueError(
            f"Keyword queries support at most {MAX_KEYWORD_TERMS} distinct terms."
        )
    if not terms:
        return []
    # Bound MATCH alone does not disable the FTS query language. Supply only
    # literal tokens, joined by this implementation's any-term operator.
    expression = " OR ".join('"' + term + '"' for term in terms)
    scope, params = _scope(production, document_id, custodian)
    return [
        (pid, -cost)
        for pid, cost in db.execute(
            "SELECT p.passage_id,bm25(passage_text) AS cost"
            + _FROM
            + "WHERE passage_text MATCH ?"
            + scope
            + " ORDER BY cost,p.passage_id LIMIT ?",
            (expression, *params, limit),
        )
    ]


def _semantic(
    db: sqlite3.Connection,
    query: str,
    limit: int,
    production: str | None,
    encoder: Encoder | None,
    coverage: dict,
    *,
    document_id: str | None = None,
    custodian: str | None = None,
) -> list[tuple[str, float]]:
    if encoder is None:
        raise VectorError("No query encoder was supplied.")
    if not coverage["embedded_passages"]:
        raise VectorError("No stored vectors are available in this scope.")
    if _identity(encoder) != coverage["encoder_identity"]:
        raise VectorError("Query encoder identity does not match the indexed vectors.")
    direction = _unit(_encode(encoder, [query])[0], coverage["dimensions"])
    dims = len(direction)
    layout = struct.Struct(f"<{dims}f")
    scope, params = _scope(production, document_id, custodian)
    cursor = db.execute(
        "SELECT p.passage_id,v.coordinates,v.norm FROM vectors v JOIN passages p ON p.rid=v.rid "
        "JOIN documents d ON d.document_id=p.document_id WHERE 1=1" + scope,
        params,
    )
    # Lazy optional NumPy acceleration strictly inside semantic search; base lexical
    # execution must never attempt to import ML libraries.
    try:
        import numpy as np
    except ImportError:
        np = None

    if np is not None:
        q_vec = np.asarray(direction, dtype=np.float64)
        top: list[tuple[str, float]] = []
        while True:
            chunk = cursor.fetchmany(4096)
            if not chunk:
                break
            pids: list[str] = []
            blobs: list[bytes] = []
            norms: list[float] = []
            for pid, blob, norm in chunk:
                if (
                    not isinstance(blob, (bytes, bytearray, memoryview))
                    or len(blob) != layout.size
                    or not math.isfinite(norm)
                    or norm <= 0
                ):
                    raise IndexFormatError("Invalid stored vector.")
                pids.append(pid)
                blobs.append(bytes(blob))
                norms.append(float(norm))
            mat = (
                np.frombuffer(b"".join(blobs), dtype="<f4")
                .reshape(len(blobs), dims)
                .astype(np.float64)
            )
            norms_arr = np.asarray(norms, dtype=np.float64)
            cosines = (mat @ q_vec) / norms_arr
            if not np.all(np.isfinite(cosines)):
                raise IndexFormatError("Invalid stored cosine.")
            np.clip(cosines, -1.0, 1.0, out=cosines)
            candidates = chain(top, zip(pids, cosines.tolist()))
            top = heapq.nsmallest(limit, candidates, key=lambda pair: (-pair[1], pair[0]))
        return top

    def scored():
        for pid, blob, norm in cursor:
            if len(blob) != layout.size or not math.isfinite(norm) or norm <= 0:
                raise IndexFormatError("Invalid stored vector.")
            cosine = (
                math.fsum(x * y for x, y in zip(direction, layout.unpack(blob))) / norm
            )
            if not math.isfinite(cosine):
                raise IndexFormatError("Invalid stored cosine.")
            yield pid, min(1.0, max(-1.0, cosine))

    return heapq.nsmallest(limit, scored(), key=lambda pair: (-pair[1], pair[0]))


def _fuse(lexical: list, semantic: list, limit: int) -> list[tuple[str, float]]:
    scores: dict[str, float] = {}
    for lane in (lexical, semantic):
        for rank, (pid, _) in enumerate(lane, start=1):
            scores[pid] = scores.get(pid, 0.0) + 1.0 / (60 + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]


def _document_result(row: sqlite3.Row) -> dict:
    result = dict(row)
    result["metadata"] = json.loads(result["metadata"])
    return result


class CaseIndex:
    """One SQLite connection; use one instance per thread, and close it when done."""

    def __init__(self, path: Path, *, readonly: bool = False):
        self.db_path = _case_path(path)
        self.readonly = readonly
        if self.db_path.parent.is_symlink():
            raise IndexFormatError("The case directory cannot be a symbolic link.")
        if not readonly:
            self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        existed = os.path.lexists(self.db_path)
        for suffix in ("-journal", "-wal", "-shm"):
            sidecar = self.db_path.with_name(self.db_path.name + suffix)
            try:
                _check_file(sidecar)
            except FileNotFoundError:
                continue  # Normal for a rollback journal removed at commit.
            if not existed:
                raise IndexFormatError(
                    "An SQLite companion exists without its case database."
                )
            if suffix != "-journal":
                raise IndexFormatError(
                    "WAL companions are not supported; the case was not opened."
                )
        created = None
        if not readonly and not existed:
            try:
                fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            except FileExistsError:
                pass  # Another creator won. It must pass the normal marker checks.
            else:
                try:
                    created = os.fstat(fd)
                finally:
                    os.close(fd)
        if created is None:
            _preflight(self.db_path, readonly)
        mode = "ro" if readonly else "rw"  # neither URI mode can create the main DB
        db = None
        try:
            db = sqlite3.connect(
                f"{self.db_path.as_uri()}?mode={mode}", uri=True, isolation_level=None
            )
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.create_function("dw_contains_ci", 2, _contains_ci, deterministic=True)
            if readonly:
                db.execute("PRAGMA query_only=ON")
            if created is not None:
                db.execute("PRAGMA journal_mode=DELETE")
                with _transaction(db, write=True):
                    for statement in _DDL:
                        db.execute(statement)
                    db.execute(f"PRAGMA application_id={_APP_ID}")
                    db.execute(f"PRAGMA user_version={_VERSION}")
                    db.execute(
                        "INSERT INTO weave_format(singleton,format) VALUES(1,?)",
                        (_FORMAT,),
                    )
            _check_format(db)
        except BaseException:
            if db is not None:
                db.close()
            if (
                created is not None
                and self.db_path.exists()
                and os.path.samestat(created, self.db_path.lstat())
            ):
                self.db_path.unlink()  # Only the file this constructor exclusively created.
            raise
        self._db = db

    def __enter__(self) -> CaseIndex:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _writable(self) -> None:
        if self.readonly:
            raise PermissionError("This case index is read-only.")

    def ingest(
        self, production: str, docs: Iterable[dict], *, encoder: Encoder | None = None
    ) -> dict:
        """Atomically apply supplied documents; missing keys are not deletions."""
        self._writable()
        _text(production, "production")
        counts = dict(inserted=0, updated=0, unchanged=0)
        seen: set[str] = set()
        with _transaction(self._db, write=True):
            writer = _VectorWriter(self._db, encoder) if encoder is not None else None
            for raw in docs:
                doc, passages = _prepare(production, raw)
                if doc["key"] in seen:
                    raise ValueError("Duplicate document key in one production batch.")
                seen.add(doc["key"])
                counts[_apply(self._db, doc, passages)] += 1
                if writer is not None:
                    writer.add_missing(doc["document_id"])
            if writer is not None:
                writer.flush()
        return counts

    def build_vectors(
        self,
        encoder: Encoder,
        *,
        checkpoint_batches: int = 0,
        on_progress=None,
    ) -> dict:
        """Backfill missing nonblank passages without originals.

        With checkpoint_batches=0 (default), runs as one atomic transaction.
        With checkpoint_batches>0, commits after each checkpoint window so long
        runs can be resumed safely after interruption. Serialize writers: a
        correction can change the progress total and require another scan.
        """
        self._writable()
        if type(checkpoint_batches) is not int or checkpoint_batches < 0:
            raise ValueError("checkpoint_batches must be a nonnegative integer.")
        if checkpoint_batches == 0:
            with _transaction(self._db, write=True):
                writer = _VectorWriter(self._db, encoder)
                writer.add_missing()
                writer.flush()
                coverage = _coverage(self._db, None)
            if on_progress is not None:
                on_progress(writer.added, writer.added)
            return {"added": writer.added, "batches": writer.batches, **coverage}
        with _transaction(self._db):
            initial_missing = _coverage(self._db, None)["missing_passages"]
        total_added = total_batches = 0
        # A fresh invocation starts from the beginning, including after a crash.
        # Only carry a cursor from a successfully committed checkpoint.
        after = -1
        retried = False
        while True:
            with _transaction(self._db, write=True):
                writer = _VectorWriter(self._db, encoder)
                next_rid = writer.add_missing(max_batches=checkpoint_batches, after=after)
                if next_rid is None:
                    writer.flush()
            total_added += writer.added
            total_batches += writer.batches
            if on_progress is not None and writer.added:
                on_progress(total_added, initial_missing)
            if next_rid is not None:
                after = next_rid
                continue
            with _transaction(self._db):
                coverage = _coverage(self._db, None)
            if not coverage["missing_passages"]:
                return {"added": total_added, "batches": total_batches, **coverage}
            # A correction between commits can reuse an earlier rid. Revisit
            # holes once, then flag incomplete coverage to the operator.
            if retried:
                raise VectorError(
                    "Incomplete vector coverage. Check the index and retry with one writer."
                )
            after = -1
            retried = True

    def search(
        self,
        query: str,
        *,
        mode: str = "keyword",
        limit: int = 10,
        encoder: Encoder | None = None,
        production: str | None = None,
        document_id: str | None = None,
        custodian: str | None = None,
    ) -> dict:
        """Rank indexed passages using BM25, cosine, or reciprocal rank fusion.

        Hybrid uses up to min(800, max(40, 4*limit)) candidates per lane and
        RRF constant 60. A dense-only request never returns a keyword fallback.
        The snapshot covers candidate selection and opening the returned text.
        """
        _query(query)
        _limit(limit)
        if mode not in ("keyword", "semantic", "hybrid"):
            raise ValueError("mode must be keyword, semantic, or hybrid.")
        window = min(800, max(40, 4 * limit)) if mode == "hybrid" else limit
        effective = mode
        cautions: list[str] = []
        coverage = None
        with _transaction(self._db):
            ranked = (
                _keyword(self._db, query, window, production, document_id, custodian)
                if mode != "semantic"
                else []
            )
            if mode != "keyword":
                coverage = _coverage(self._db, production, document_id, custodian)
                try:
                    dense = _semantic(
                        self._db,
                        query,
                        window,
                        production,
                        encoder,
                        coverage,
                        document_id=document_id,
                        custodian=custodian,
                    )
                except VectorError as exc:
                    effective = "keyword" if mode == "hybrid" else "unavailable"
                    cautions.append(f"Semantic search unavailable: {exc}")
                else:
                    if coverage["missing_passages"]:
                        cautions.append(
                            "Vector coverage is partial; some eligible passages cannot receive a semantic rank."
                        )
                    ranked = (
                        dense if mode == "semantic" else _fuse(ranked, dense, limit)
                    )
            ranked = ranked[:limit]
            results = []
            if ranked:
                placeholders = ",".join("?" for _ in ranked)
                rows = self._db.execute(
                    "SELECT "
                    + _CARD
                    + _FROM
                    + f"WHERE p.passage_id IN ({placeholders})",
                    tuple(pid for pid, _ in ranked),
                )
                cards = {row["passage_id"]: dict(row) for row in rows}
                if len(cards) != len(ranked):
                    raise IndexFormatError(
                        "A ranked passage could not be reopened in this snapshot."
                    )
                results = [dict(cards[pid], score=score) for pid, score in ranked]
        response = {
            "requested_mode": mode,
            "effective_mode": effective,
            "mode": effective,
            "results": results,
            "scope": "ranked indexed passages",
            "exhaustive": False,
            "cautions": cautions,
        }
        if coverage is not None:
            response["vector_coverage"] = coverage
        return response

    def literal(
        self,
        phrase: str,
        *,
        limit: int = 20,
        production: str | None = None,
        offset: int = 0,
        case_sensitive: bool = True,
        document_id: str | None = None,
        custodian: str | None = None,
    ) -> dict:
        """Count substring matches per passage, never across passages.

        The scan covers the scope; ``complete`` says this one page contains all
        matching passages. Follow ``next_offset`` without intervening writes to
        enumerate more. Independent calls do not pin a multi-page snapshot.
        """
        _query(phrase)
        _limit(limit)
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("offset must be a nonnegative SQLite integer.")
        if type(case_sensitive) is not bool:
            raise ValueError("case_sensitive must be a boolean.")
        scope, params = _scope(production, document_id, custodian)
        predicate = (
            "instr(passage_text.text,?)>0"
            if case_sensitive
            else "dw_contains_ci(passage_text.text,?)=1"
        )
        needle = phrase if case_sensitive else phrase.casefold()
        with _transaction(self._db):
            eligible, scanned, matched = self._db.execute(
                f"SELECT count(*),count(passage_text.rowid),count(CASE WHEN {predicate} THEN 1 END) "
                "FROM passages p JOIN documents d ON d.document_id=p.document_id "
                "LEFT JOIN passage_text ON passage_text.rowid=p.rid WHERE 1=1" + scope,
                (needle, *params),
            ).fetchone()
            if scanned != eligible:
                raise IndexFormatError(
                    "An indexed passage is missing its text; literal scan is incomplete."
                )
            rows = self._db.execute(
                "SELECT "
                + _CARD
                + _FROM
                + f"WHERE {predicate}"
                + scope
                + " ORDER BY d.production,d.source_key,p.position LIMIT ? OFFSET ?",
                (needle, *params, limit, offset),
            )
            results = [dict(row) for row in rows]
        complete = matched == len(results)
        return {
            "results": results,
            "scope": "indexed passages",
            "case_sensitive": case_sensitive,
            "scan_complete": True,
            "eligible_passages": eligible,
            "scanned_passages": scanned,
            "matched_passages": matched,
            "returned": len(results),
            "complete": complete,
            "truncated": not complete,
            "offset": offset,
            "next_offset": offset + len(results)
            if offset + len(results) < matched
            else None,
            "cautions": []
            if complete
            else ["All scoped passages were scanned; this result page omits matches."],
        }

    def read(
        self, passage_id: str, *, before: int = 0, after: int = 0
    ) -> dict | None:
        """Open one current citation with document metadata; optionally include neighbor passages."""
        if type(before) is not int or not 0 <= before <= 10:
            raise ValueError("before must be an integer from 0 through 10.")
        if type(after) is not int or not 0 <= after <= 10:
            raise ValueError("after must be an integer from 0 through 10.")
        with _transaction(self._db):
            row = self._db.execute(
                "SELECT "
                + _DOC
                + ",p.passage_id,p.position,p.locator,passage_text.text"
                + _FROM
                + "WHERE p.passage_id=?",
                (passage_id,),
            ).fetchone()
            if row is None:
                return None
            result = _document_result(row)
            if before or after:
                did = result["document_id"]
                pos = result["position"]
                prev_rows = (
                    list(
                        reversed(
                            [
                                dict(r)
                                for r in self._db.execute(
                                    "SELECT p.passage_id,p.position,p.locator,passage_text.text"
                                    + _FROM
                                    + "WHERE p.document_id=? AND p.position<? "
                                    "ORDER BY p.position DESC LIMIT ?",
                                    (did, pos, before),
                                )
                            ]
                        )
                    )
                    if before
                    else []
                )
                next_rows = (
                    [
                        dict(r)
                        for r in self._db.execute(
                            "SELECT p.passage_id,p.position,p.locator,passage_text.text"
                            + _FROM
                            + "WHERE p.document_id=? AND p.position>? "
                            "ORDER BY p.position ASC LIMIT ?",
                            (did, pos, after),
                        )
                    ]
                    if after
                    else []
                )
                result["before"] = prev_rows
                result["after"] = next_rows
            return result

    def document(
        self, document_id: str, *, start: int = 0, limit: int = 10
    ) -> dict | None:
        """Read sequential passages from one catalogued document by position."""
        _text(document_id, "document_id")
        _limit(limit)
        if type(start) is not int or not 0 <= start < 2**63:
            raise ValueError("start must be a nonnegative SQLite integer.")
        with _transaction(self._db):
            doc_row = self._db.execute(
                "SELECT " + _DOC + " FROM documents d WHERE d.document_id=?",
                (document_id,),
            ).fetchone()
            if doc_row is None:
                return None
            total = self._db.execute(
                "SELECT count(*) FROM passages WHERE document_id=?",
                (document_id,),
            ).fetchone()[0]
            rows = self._db.execute(
                "SELECT p.passage_id,p.position,p.locator,passage_text.text "
                "FROM passages p JOIN passage_text ON passage_text.rowid=p.rid "
                "WHERE p.document_id=? AND p.position>=? "
                "ORDER BY p.position ASC LIMIT ?",
                (document_id, start, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            passages = [dict(r) for r in rows[:limit]]
            next_start = passages[-1]["position"] + 1 if has_more and passages else None
            doc = _document_result(doc_row)
            doc.update(
                total_passages=total,
                start=start,
                returned=len(passages),
                next_start=next_start,
                complete=(len(passages) == total),
                passages=passages,
            )
            return doc

    def documents(
        self,
        *,
        production: str | None = None,
        status: str | None = None,
        custodian: str | None = None,
        title_contains: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """List catalogued documents with optional production, status, custodian or title filters."""
        _limit(limit)
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("offset must be a nonnegative SQLite integer.")
        clauses: list[str] = []
        params: list[object] = []
        if production is not None:
            clauses.append(" AND d.production=?")
            params.append(_text(production, "production"))
        if status is not None:
            clauses.append(" AND d.status=?")
            params.append(_text(status, "status"))
        if custodian is not None:
            clauses.append(" AND d.custodian=?")
            params.append(_text(custodian, "custodian"))
        if title_contains is not None:
            clauses.append(" AND dw_contains_ci(d.title,?)=1")
            params.append(_query(title_contains).casefold())
        where = "".join(clauses)
        with _transaction(self._db):
            total = self._db.execute(
                "SELECT count(*) FROM documents d WHERE 1=1" + where,
                tuple(params),
            ).fetchone()[0]
            rows = self._db.execute(
                "SELECT "
                + _DOC
                + ", (SELECT count(*) FROM passages p WHERE p.document_id=d.document_id) AS passage_count"
                + ", (SELECT p.passage_id FROM passages p WHERE p.document_id=d.document_id "
                "ORDER BY p.position LIMIT 1) AS first_passage_id "
                "FROM documents d WHERE 1=1"
                + where
                + " ORDER BY d.production,d.source_key LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
            results = [_document_result(row) for row in rows]
        complete = total == len(results)
        return {
            "results": results,
            "scope": "catalogued documents",
            "total_documents": total,
            "returned": len(results),
            "offset": offset,
            "next_offset": offset + len(results)
            if offset + len(results) < total
            else None,
            "complete": complete,
        }

    def bates(
        self, identifier: str, *, production: str | None = None, limit: int = 20
    ) -> dict:
        """Exact endpoints or inclusive ranges of equal ASCII-digit width and exact prefix."""
        _query(identifier)
        _limit(limit)
        scope, params = _scope(production)
        prefix, width = _bates_shape(identifier)
        rows = self._db.execute(
            "SELECT "
            + _DOC
            + ", (SELECT p.passage_id FROM passages p WHERE p.document_id=d.document_id "
            "ORDER BY p.position LIMIT 1) AS first_passage_id FROM documents d WHERE "
            "(d.bates_start=? OR d.bates_end=? OR (d.bates_prefix=? AND d.bates_width=? "
            "AND d.bates_start<=? AND d.bates_end>=?))"
            + scope
            + " ORDER BY d.production,d.source_key LIMIT ?",
            (
                identifier,
                identifier,
                prefix,
                width,
                identifier,
                identifier,
                *params,
                limit + 1,
            ),
        ).fetchall()
        results = [_document_result(row) for row in rows[:limit]]
        for result in results:
            result["match"] = (
                "exact"
                if identifier in (result["bates_start"], result["bates_end"])
                else "range"
            )
        return {
            "results": results,
            "scope": "document Bates metadata",
            "complete": len(rows) <= limit,
        }

    def status(self) -> dict:
        """Catalogue counts, document dispositions, per-production breakdown, and vector coverage."""
        with _transaction(self._db):
            documents, productions = self._db.execute(
                "SELECT count(*),count(DISTINCT production) FROM documents"
            ).fetchone()
            statuses = dict(
                self._db.execute(
                    "SELECT status,count(*) FROM documents GROUP BY status ORDER BY status"
                )
            )
            passages = self._db.execute("SELECT count(*) FROM passages").fetchone()[0]
            coverage = _coverage(self._db, None)
            prod_rows = self._db.execute(
                "SELECT d.production, count(*) AS docs "
                "FROM documents d GROUP BY d.production ORDER BY d.production"
            ).fetchall()
            prod_status_rows = self._db.execute(
                "SELECT production, status, count(*) FROM documents "
                "GROUP BY production, status ORDER BY production, status"
            ).fetchall()
            prod_passage_rows = self._db.execute(
                "SELECT d.production, count(p.rid) AS total_p, count(v.rid) AS emb_p "
                "FROM documents d LEFT JOIN passages p ON p.document_id=d.document_id "
                "LEFT JOIN vectors v ON v.rid=p.rid "
                "GROUP BY d.production ORDER BY d.production"
            ).fetchall()
            passage_map = {
                row["production"]: (row["total_p"], row["emb_p"])
                for row in prod_passage_rows
            }
            by_production: dict[str, dict] = {}
            for row in prod_rows:
                prod = row["production"]
                total_p, emb_p = passage_map.get(prod, (0, 0))
                by_production[prod] = {
                    "documents": row["docs"],
                    "passages": total_p,
                    "embedded_passages": emb_p,
                    "by_status": {},
                }
            for prod, st, cnt in prod_status_rows:
                by_production[prod]["by_status"][st] = cnt
            pdfs_unextracted = 0
            unsupported_by_format: dict[str, int] = {}
            for st, raw_meta in self._db.execute(
                "SELECT status, metadata FROM documents "
                "WHERE status IN ('partial', 'metadata_only', 'unsupported', 'held', 'failed')"
            ):
                meta = json.loads(raw_meta)
                if st == "unsupported":
                    fmt = str(meta.get("format") or "other")
                    unsupported_by_format[fmt] = unsupported_by_format.get(fmt, 0) + 1
                if meta.get("pages_without_native_text", 0) > 0:
                    pdfs_unextracted += 1
        return {
            "productions": productions,
            "documents": documents,
            "passages": passages,
            "by_status": statuses,
            "by_production": by_production,
            "coverage_gaps": {
                "pdfs_with_unextracted_pages": pdfs_unextracted,
                "unsupported_by_format": dict(sorted(unsupported_by_format.items())),
            },
            "vectors": coverage["embedded_passages"],
            "vector_coverage": coverage,
        }

"""A read-only, one-case, loopback tool provider for trusted local clients."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
import os
import secrets
import sqlite3
import stat
import threading
from typing import cast

# Keep operator paths and raw load-file metadata out of the model-facing API.
CATALOG_FIELDS = (
    "document_id",
    "title",
    "production",
    "status",
    "bates_start",
    "bates_end",
    "custodian",
    "match",
    "passage_count",
    "first_passage_id",
)
PASSAGE_FIELDS = (
    "document_id",
    "passage_id",
    "production",
    "title",
    "locator",
    "text",
    "position",
    "bates_start",
    "bates_end",
    "custodian",
)
NEIGHBOR_FIELDS = ("passage_id", "position", "locator", "text")


def _pick(row, fields):
    return {key: row[key] for key in fields if key in row}


OPERATIONS = {
    "search": (
        "Rank indexed passages by keyword, semantic meaning, or hybrid fusion; a ranked miss is not proof of absence.",
        "query",
    ),
    "literal": (
        "Scan indexed passages for an exact substring (case-sensitive by default, or case_sensitive=false); inspect reported coverage and next_offset.",
        "phrase",
    ),
    "bates": (
        "Look up a Bates identifier (exact match or inclusive range) without changing its spelling or leading zeroes.",
        "identifier",
    ),
    "read": (
        "Reopen a current cited passage by passage_id; optionally request before/after neighboring passages from the same document.",
        "passage_id",
    ),
    "document": (
        "Read sequential passages from one catalogued document by document_id starting at a passage position.",
        "document_id",
    ),
    "documents": (
        "List catalogued documents with optional filters for production, status, custodian, or title_contains.",
        None,
    ),
    "status": (
        "Inspect index counts, per-production coverage, vector coverage, and unextracted or unsupported coverage gaps.",
        None,
    ),
}


def schema():
    paths = {}
    for name, (desc, field) in OPERATIONS.items():
        props = (
            {}
            if field is None
            else {field: {"type": "string", "minLength": 1, "maxLength": 8192}}
        )
        if name in ("search", "literal", "bates"):
            props.update(
                limit={"type": "integer", "minimum": 1, "maximum": 40, "default": 8},
                production={"type": "string", "maxLength": 200},
            )
        if name in ("search", "literal"):
            props.update(
                custodian={"type": "string", "maxLength": 200},
                document_id={"type": "string", "maxLength": 200},
            )
        if name == "search":
            props["mode"] = {
                "type": "string",
                "enum": ["keyword", "semantic", "hybrid"],
            }
        if name == "literal":
            props.update(
                case_sensitive={"type": "boolean", "default": True},
                offset={
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10_000_000,
                    "default": 0,
                },
            )
        if name == "read":
            props.update(
                before={"type": "integer", "minimum": 0, "maximum": 10, "default": 0},
                after={"type": "integer", "minimum": 0, "maximum": 10, "default": 0},
            )
        if name == "document":
            props.update(
                start={
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10_000_000,
                    "default": 0,
                },
                limit={"type": "integer", "minimum": 1, "maximum": 40, "default": 10},
            )
        if name == "documents":
            props.update(
                production={"type": "string", "maxLength": 200},
                status={"type": "string", "maxLength": 64},
                custodian={"type": "string", "maxLength": 200},
                title_contains={"type": "string", "maxLength": 200},
                offset={
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10_000_000,
                    "default": 0,
                },
                limit={"type": "integer", "minimum": 1, "maximum": 40, "default": 20},
            )
        obj = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
            "required": [field] if field else [],
        }
        paths["/v1/" + name] = {
            "post": {
                "operationId": "weave_" + name,
                "summary": desc,
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": obj}},
                },
                "responses": {
                    "200": {
                        "description": "Case-scoped JSON result",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "additionalProperties": True,
                                }
                            }
                        },
                    },
                    "400": {"description": "Invalid or unavailable operation"},
                    "401": {"description": "Bearer token required"},
                    "404": {"description": "Not found"},
                },
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {"title": "Discovery Weave", "version": "0.1.0"},
        "security": [{"caseBearer": []}],
        "components": {
            "securitySchemes": {"caseBearer": {"type": "http", "scheme": "bearer"}}
        },
        "paths": paths,
    }


def _token(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if (
            st.st_uid != os.getuid()
            or not stat.S_ISREG(st.st_mode)
            or st.st_mode & 0o077
            or st.st_size > 200
        ):
            raise ValueError("unsafe_tool_token")
        token = f.read(201).rstrip(b"\n")
        allowed = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
        if not 32 <= len(token) <= 128 or any(c not in allowed for c in token):
            raise ValueError("invalid_tool_token")
        return token


def dispatch(store, name, body, encoder=None):
    if name not in OPERATIONS:
        raise ValueError("unknown_operation")
    spec = schema()["paths"]["/v1/" + name]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    if (
        not isinstance(body, dict)
        or set(body) - spec["properties"].keys()
        or not set(spec["required"]) <= body.keys()
    ):
        raise ValueError("invalid_fields")
    for k, value in body.items():
        s = spec["properties"][k]
        if s["type"] == "boolean":
            if type(value) is not bool:
                raise ValueError("invalid_boolean")
        elif s["type"] == "integer":
            if type(value) is not int or not s["minimum"] <= value <= s["maximum"]:
                raise ValueError("invalid_limit")
        elif (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > s.get("maxLength", 200)
            or "\x00" in value
            or ("enum" in s and value not in s["enum"])
        ):
            raise ValueError("invalid_string")
    if name == "status":
        return store.status()
    if name == "read":
        before = body.get("before", 0)
        after = body.get("after", 0)
        row = (
            store.read(body["passage_id"], before=before, after=after)
            if (before or after)
            else store.read(body["passage_id"])
        )
        if row is None:
            return None
        out = _pick(row, PASSAGE_FIELDS)
        if "before" in row:
            out["before"] = [_pick(p, NEIGHBOR_FIELDS) for p in row["before"]]
        if "after" in row:
            out["after"] = [_pick(p, NEIGHBOR_FIELDS) for p in row["after"]]
        return out
    if name == "document":
        row = store.document(
            body["document_id"],
            start=body.get("start", 0),
            limit=body.get("limit", 10),
        )
        if row is None:
            return None
        doc_out = _pick(row, CATALOG_FIELDS)
        doc_out["total_passages"] = row["total_passages"]
        doc_out["start"] = row["start"]
        doc_out["returned"] = row["returned"]
        doc_out["next_start"] = row["next_start"]
        doc_out["complete"] = row["complete"]
        doc_out["passages"] = [_pick(p, NEIGHBOR_FIELDS) for p in row["passages"]]
        return doc_out
    if name == "documents":
        found = store.documents(
            production=body.get("production"),
            status=body.get("status"),
            custodian=body.get("custodian"),
            title_contains=body.get("title_contains"),
            limit=body.get("limit", 20),
            offset=body.get("offset", 0),
        )
        return {
            **found,
            "results": [_pick(row, CATALOG_FIELDS) for row in found["results"]],
        }
    options = {"limit": body.get("limit", 8), "production": body.get("production")}
    if name == "literal":
        lit_opts = dict(
            options,
            offset=body.get("offset", 0),
            case_sensitive=body.get("case_sensitive", True),
        )
        if "document_id" in body:
            lit_opts["document_id"] = body["document_id"]
        if "custodian" in body:
            lit_opts["custodian"] = body["custodian"]
        return store.literal(body["phrase"], **lit_opts)
    if name == "bates":
        found = store.bates(body["identifier"], **options)
        return {
            **found,
            "results": [_pick(row, CATALOG_FIELDS) for row in found["results"]],
        }
    mode = body.get("mode", "hybrid" if encoder else "keyword")
    if mode != "keyword" and encoder is None:
        raise ValueError("no_local_encoder")
    if "document_id" in body:
        options["document_id"] = body["document_id"]
    if "custodian" in body:
        options["custodian"] = body["custodian"]
    return store.search(
        body["query"],
        mode=mode,
        encoder=None if mode == "keyword" else encoder,
        **options,
    )


class _LockedEncoder:
    def __init__(self, inner, lock):
        self._inner = inner
        self._lock = lock

    @property
    def identity(self) -> str:
        return self._inner.identity

    def encode(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            return self._inner.encode(texts)


class _Server(HTTPServer):
    def get_request(self):
        request, address = super().get_request()
        request.settimeout(8)
        return request, address

    def handle_error(self, request, client_address):
        # Never send request content or a parser traceback to a shared log.
        pass


class _ThreadedServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address, handler_cls, store_factory):
        self._store_factory = store_factory
        self._local = threading.local()
        self._stores: list = []
        self._stores_lock = threading.Lock()
        super().__init__(server_address, handler_cls)

    def get_store(self):
        store = getattr(self._local, "store", None)
        if store is None:
            store = self._store_factory()
            with self._stores_lock:
                self._stores.append(store)
            self._local.store = store
        return store

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(8)
        return request, address

    def handle_error(self, request, client_address):
        pass

    def server_close(self):
        try:
            super().server_close()
        finally:
            with self._stores_lock:
                stores = list(self._stores)
                self._stores.clear()
            for s in stores:
                try:
                    s.close()
                except Exception:
                    pass


def make_server(
    store,
    token_path,
    port=0,
    encoder=None,
    *,
    host: str = "127.0.0.1",
    allowed_hosts: tuple[str, ...] | list[str] | None = None,
    store_factory=None,
):
    if not isinstance(host, str) or not host.strip():
        raise ValueError("invalid_host")
    extra_hosts = tuple(allowed_hosts or ())
    if any(
        not isinstance(h, str) or not h.strip() or any(c.isspace() for c in h)
        for h in extra_hosts
    ):
        raise ValueError("invalid_allowed_host")
    if host not in ("127.0.0.1", "::1", "localhost") and not extra_hosts:
        raise ValueError("non_loopback_bind_requires_allow_host")

    expected = b"Bearer " + _token(token_path)
    active_encoder = (
        _LockedEncoder(encoder, threading.Lock())
        if (store_factory is not None and encoder is not None)
        else encoder
    )

    class Handler(BaseHTTPRequestHandler):
        server_version = "DiscoveryWeave"
        sys_version = ""

        def log_message(self, format, *args):
            pass

        def answer(self, status, obj=None):
            packet = (
                b""
                if obj is None
                else json.dumps(
                    obj, ensure_ascii=True, allow_nan=False, separators=(",", ":")
                ).encode("ascii")
            )
            self.send_response(status)
            if obj is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(packet)))
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            self.close_connection = True
            if packet:
                self.wfile.write(packet)

        def send_error(self, code, message=None, explain=None):
            self.answer(code, {"error": "request_refused"})

        def authorized(self):
            headers = self.headers.get_all("Authorization") or []
            if len(headers) != 1 or not secrets.compare_digest(
                headers[0].encode("latin-1"), expected
            ):
                self.answer(401, {"error": "unauthorized"})
                return False
            host_headers = self.headers.get_all("Host") or []
            bound_port = cast(HTTPServer, self.server).server_port
            permitted = {f"127.0.0.1:{bound_port}", f"localhost:{bound_port}"}
            if host == "::1":
                permitted.add(f"[::1]:{bound_port}")
            for item in extra_hosts:
                if item.startswith("[") and item.endswith("]"):
                    permitted.add(f"{item}:{bound_port}")
                elif ":" in item:
                    permitted.add(item)
                else:
                    permitted.add(f"{item}:{bound_port}")
                    if bound_port == 80:
                        permitted.add(item)
            if (
                len(host_headers) != 1
                or host_headers[0] not in permitted
                or self.headers.get("Origin") is not None
            ):
                self.answer(403, {"error": "local_server_client_only"})
                return False
            return True

        def _active_store(self):
            if hasattr(self.server, "get_store"):
                return cast(_ThreadedServer, self.server).get_store()
            return store

        def do_GET(self):
            if not self.authorized():
                return
            if self.path != "/openapi.json":
                return self.answer(404, {"error": "not_found"})
            self.answer(200, schema())

        def do_POST(self):
            if not self.authorized():
                return
            is_mcp = self.path == "/mcp"
            if not is_mcp and self.path not in {"/v1/" + name for name in OPERATIONS}:
                return self.answer(404, {"error": "not_found"})
            sizes = self.headers.get_all("Content-Length") or []
            if (
                self.headers.get("Transfer-Encoding")
                or len(sizes) != 1
                or not sizes[0].isascii()
                or not sizes[0].isdigit()
                or len(sizes[0]) > 5
                or not 2 <= int(sizes[0]) <= 32768
            ):
                return self.answer(400, {"error": "invalid_length"})
            if self.headers.get_content_type() != "application/json":
                return self.answer(415, {"error": "json_required"})
            try:
                body = json.loads(self.rfile.read(int(sizes[0])).decode("utf-8"))
            except (ValueError, TypeError, RecursionError):
                return self.answer(
                    400, {"error": "invalid_request_or_unavailable_mode"}
                )
            if is_mcp:
                from .mcp import handle_rpc

                try:
                    reply = handle_rpc(self._active_store(), active_encoder, body)
                except (OSError, RuntimeError, sqlite3.Error):
                    return self.answer(503, {"error": "retrieval_unavailable"})
                if reply is None:
                    return self.answer(202, None)
                return self.answer(200, reply)
            try:
                result = dispatch(
                    self._active_store(), self.path[4:], body, active_encoder
                )
            except (ValueError, TypeError, RecursionError):
                return self.answer(
                    400, {"error": "invalid_request_or_unavailable_mode"}
                )
            except (OSError, RuntimeError, sqlite3.Error):
                return self.answer(503, {"error": "retrieval_unavailable"})
            self.answer(
                404 if result is None else 200,
                {"error": "not_found"} if result is None else result,
            )

    if store_factory is not None:
        return _ThreadedServer((host, port), Handler, store_factory)
    return _Server((host, port), Handler)


def serve(
    db,
    token_path,
    port,
    encoder=None,
    *,
    host: str = "127.0.0.1",
    allowed_hosts: tuple[str, ...] | list[str] | None = None,
):
    from .store import CaseIndex

    with make_server(
        None,
        token_path,
        port,
        encoder,
        host=host,
        allowed_hosts=allowed_hosts,
        store_factory=lambda: CaseIndex(db, readonly=True),
    ) as server:
        server.serve_forever()

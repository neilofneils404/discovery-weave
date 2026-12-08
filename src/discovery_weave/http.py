"""A read-only, one-case, loopback tool provider for trusted local clients."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import stat
from http.server import BaseHTTPRequestHandler, HTTPServer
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
)


def _pick(row, fields):
    return {key: row[key] for key in fields if key in row}


OPERATIONS = {
    "search": (
        "Rank indexed passages; a ranked miss is not proof of absence.",
        "query",
    ),
    "literal": (
        "Scan exact wording in indexed passages; inspect reported coverage.",
        "phrase",
    ),
    "bates": (
        "Look up a Bates identifier without changing its spelling.",
        "identifier",
    ),
    "read": (
        "Reopen a current cited passage by the ID returned by search.",
        "passage_id",
    ),
    "status": ("Inspect the coverage of the current authorized index.", None),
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
        if name == "search":
            props["mode"] = {
                "type": "string",
                "enum": ["keyword", "semantic", "hybrid"],
            }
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
        if s["type"] == "integer":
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
        row = store.read(body["passage_id"])
        return None if row is None else _pick(row, PASSAGE_FIELDS)
    options = {"limit": body.get("limit", 8), "production": body.get("production")}
    if name == "literal":
        return store.literal(body["phrase"], **options)
    if name == "bates":
        found = store.bates(body["identifier"], **options)
        return {
            **found,
            "results": [_pick(row, CATALOG_FIELDS) for row in found["results"]],
        }
    mode = body.get("mode", "hybrid" if encoder else "keyword")
    if mode != "keyword" and encoder is None:
        raise ValueError("no_local_encoder")
    return store.search(
        body["query"],
        mode=mode,
        encoder=None if mode == "keyword" else encoder,
        **options,
    )


class _Server(HTTPServer):
    def get_request(self):
        request, address = super().get_request()
        request.settimeout(8)
        return request, address

    def handle_error(self, request, client_address):
        # Never send request content or a parser traceback to a shared log.
        pass


def make_server(store, token_path, port=0, encoder=None):
    expected = b"Bearer " + _token(token_path)

    class Handler(BaseHTTPRequestHandler):
        server_version = "DiscoveryWeave"
        sys_version = ""

        def log_message(self, format, *args):
            pass

        def answer(self, status, obj):
            packet = json.dumps(
                obj, ensure_ascii=True, allow_nan=False, separators=(",", ":")
            ).encode("ascii")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.send_header("Content-Length", str(len(packet)))
            if status == 401:
                self.send_header("WWW-Authenticate", "Bearer")
            self.end_headers()
            self.close_connection = True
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
            host = self.headers.get_all("Host") or []
            port = cast(HTTPServer, self.server).server_port
            if (
                len(host) != 1
                or host[0] not in (f"127.0.0.1:{port}", f"localhost:{port}")
                or self.headers.get("Origin") is not None
            ):
                self.answer(403, {"error": "local_server_client_only"})
                return False
            return True

        def do_GET(self):
            if not self.authorized():
                return
            if self.path != "/openapi.json":
                return self.answer(404, {"error": "not_found"})
            self.answer(200, schema())

        def do_POST(self):
            if not self.authorized():
                return
            if self.path not in {"/v1/" + name for name in OPERATIONS}:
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
                result = dispatch(store, self.path[4:], body, encoder)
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

    return _Server(("127.0.0.1", port), Handler)


def serve(db, token_path, port, encoder=None):
    from .store import CaseIndex

    with (
        CaseIndex(db, readonly=True) as store,
        make_server(store, token_path, port, encoder) as server,
    ):
        server.serve_forever()

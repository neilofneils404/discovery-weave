"""Stdlib-only Model Context Protocol (MCP) server over stdio or HTTP."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

from . import __version__, http

PROTOCOL_VERSION = "2025-03-26"


def tool_definitions() -> list[dict]:
    spec = http.schema()
    tools: list[dict] = []
    for methods in spec["paths"].values():
        post = methods["post"]
        tools.append(
            {
                "name": post["operationId"],
                "description": post["summary"],
                "inputSchema": post["requestBody"]["content"]["application/json"][
                    "schema"
                ],
            }
        )
    return tools


def _rpc_error(req_id, code: int, message: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": code, "message": message},
    }


def _tool_error(req_id, code: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "content": [{"type": "text", "text": json.dumps({"error": code})}],
            "isError": True,
        },
    }


def handle_rpc(store, encoder, msg) -> dict | None:
    if (
        not isinstance(msg, dict)
        or msg.get("jsonrpc") != "2.0"
        or not isinstance(msg.get("method"), str)
    ):
        req_id = msg.get("id") if isinstance(msg, dict) else None
        return _rpc_error(req_id, -32600, "Invalid Request")
    req_id = msg.get("id")
    if req_id is None:
        return None
    method = msg["method"]
    params = msg.get("params")
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "discovery-weave", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": tool_definitions()},
        }
    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _rpc_error(req_id, -32602, "Invalid params")
        op = params["name"].removeprefix("weave_")
        if op not in http.OPERATIONS:
            return _rpc_error(req_id, -32602, "Unknown tool")
        args = params.get("arguments", {})
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _rpc_error(req_id, -32602, "Invalid arguments")
        try:
            result = http.dispatch(store, op, args, encoder)
        except ValueError as exc:
            return _tool_error(req_id, str(exc))
        except (OSError, RuntimeError, sqlite3.Error):
            return _tool_error(req_id, "retrieval_unavailable")
        if result is None:
            return _tool_error(req_id, "not_found")
        text = json.dumps(result, ensure_ascii=True, allow_nan=False)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "structuredContent": result,
                "isError": False,
            },
        }
    return _rpc_error(req_id, -32601, "Method not found")


def serve_stdio(db_path: Path, encoder=None) -> None:
    from .store import CaseIndex

    with CaseIndex(db_path, readonly=True) as store:
        for line in sys.stdin:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except ValueError:
                reply = _rpc_error(None, -32700, "Parse error")
            else:
                reply = handle_rpc(store, encoder, msg)
            if reply is not None:
                sys.stdout.write(
                    json.dumps(reply, ensure_ascii=True, allow_nan=False) + "\n"
                )
                sys.stdout.flush()

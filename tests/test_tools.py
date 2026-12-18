"""Transport checks with fictional evidence, an actual loopback socket, and no external model."""

import http.client
import importlib.util
import json
from pathlib import Path
import secrets
import tempfile
import threading
import unittest

from discovery_weave.http import OPERATIONS, make_server


class Fiction:
    def __init__(self):
        self.requests = []
        self.row = {
            "document_id": "fiction-doc",
            "passage_id": "fiction-passage",
            "text": "The festival opens on Sunday.",
            "locator": "notice paragraph 1",
            "production": "demo",
            "title": "Notice",
        }

    def status(self):
        self.requests.append("status")
        return {"records": 1}

    def read(self, pid):
        self.requests.append("read")
        return dict(self.row) if pid == self.row["passage_id"] else None

    def search(self, q, **kw):
        self.requests.append("search")
        return {"results": [dict(self.row)], "mode": kw["mode"]}


class ToolRouteTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = Path(self.dir.name) / "key"
        self.secret = secrets.token_urlsafe(32)
        path.write_text(self.secret + "\n", encoding="ascii")
        path.chmod(0o600)
        self.store = Fiction()
        self.s = make_server(self.store, path, 0)
        self.thread = threading.Thread(
            target=self.s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.s.shutdown()
        self.s.server_close()
        self.thread.join(2)

    def request(self, path, body=None, *, authorized=True, extra=None):
        c = http.client.HTTPConnection("127.0.0.1", self.s.server_port, timeout=3)
        h = {"Content-Type": "application/json"}
        if authorized:
            h["Authorization"] = "Bearer " + self.secret
        h.update(extra or {})
        try:
            c.request(
                "GET" if body is None else "POST",
                path,
                body=None if body is None else json.dumps(body),
                headers=h,
            )
            r = c.getresponse()
            return r.status, json.loads(r.read()), r.getheader("Cache-Control")
        finally:
            c.close()

    def test_live_scope_and_schema(self):
        status, doc, cache = self.request("/openapi.json")
        self.assertEqual((status, cache), (200, "no-store"))
        self.assertEqual(set(doc["paths"]), {"/v1/" + n for n in OPERATIONS})
        self.assertNotIn(self.secret, json.dumps(doc))
        status, hits, _ = self.request("/v1/search", {"query": "opening day"})
        self.assertEqual(status, 200)
        row = hits["results"][0]
        self.assertEqual(
            self.request("/v1/read", {"passage_id": row["passage_id"]})[1]["text"],
            row["text"],
        )
        self.assertEqual(
            self.request("/v1/read", {"passage_id": "not-current"})[0], 404
        )

    def test_query_limits_match_the_store_for_openapi_and_mcp(self):
        from discovery_weave.mcp import tool_definitions
        from discovery_weave.store import MAX_QUERY_CHARS

        paths = self.request("/openapi.json")[1]["paths"]
        mcp = {t["name"]: t["inputSchema"] for t in tool_definitions()}
        for name, field in (("search", "query"), ("literal", "phrase"), ("bates", "identifier")):
            path = "/v1/" + name
            schema = paths[path]["post"]["requestBody"]["content"]["application/json"]["schema"]
            self.assertEqual(schema["properties"][field]["maxLength"], MAX_QUERY_CHARS)
            self.assertEqual(mcp["weave_" + name], schema)
            self.assertEqual(self.request(path, {field: "a" * (MAX_QUERY_CHARS + 1)})[0], 400)
        self.assertEqual(self.store.requests, [])
        self.assertEqual(self.request("/v1/search", {"query": "a" * MAX_QUERY_CHARS})[0], 200)

    def test_no_dispatch_on_bad_token_scope_or_browser(self):
        for status, path, body, opts in [
            (401, "/v1/search", {"query": "match"}, {"authorized": False}),
            (
                401,
                "/openapi.json",
                None,
                {"extra": {"Authorization": "Bearer " + secrets.token_urlsafe(32)}},
            ),
            (403, "/v1/status", {}, {"extra": {"Origin": "https://example.invalid"}}),
            (403, "/v1/status", {}, {"extra": {"Host": "example.invalid"}}),
            (404, "/v1/add", {}, {}),
            (400, "/v1/search", {"query": "a", "case": "different"}, {}),
            (400, "/v1/search", {"query": "a", "mode": "semantic"}, {}),
            (400, "/v1/search", {"query": "a", "limit": True}, {}),
        ]:
            with self.subTest(path=path, status=status):
                self.assertEqual(self.request(path, body, **opts)[0], status)
        self.assertFalse(self.store.requests)


class ChatLoopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "examples" / "ask_local.py"
        spec = importlib.util.spec_from_file_location("fictional_chat_client", path)
        assert spec and spec.loader
        cls.client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.client)

    def test_search_mode_defaults_with_and_without_encoder(self):
        for encoder, requested, expected in (
            (None, {}, "keyword"),
            (object(), {}, "semantic"),
            (object(), {"mode": "hybrid"}, "hybrid"),
        ):
            with self.subTest(expected=expected):
                def reply(history, tools):
                    if history[-1]["role"] == "user":
                        return {"tool_calls": [{
                            "id": "fiction-1",
                            "type": "function",
                            "function": {
                                "name": "weave_search",
                                "arguments": json.dumps({"query": "festival", **requested}),
                            },
                        }]}
                    summary = json.loads(history[-1]["content"])["summary"]
                    self.assertEqual(summary["mode"], expected)
                    return {"content": "The notice says Sunday [S1]."}

                self.client.investigate(Fiction(), "When does it open?", reply, encoder)

    def test_protocol_source_reopens_and_final_links(self):
        store = Fiction()
        # The evidence can occur at the very end of an extracted passage.
        store.row["text"] = store.row["text"].rjust(2400, ".")
        seen = []

        def response(history, tools):
            seen.append(history[-1]["role"])
            if len(seen) == 1:
                self.assertNotIn("weave_add", {t["function"]["name"] for t in tools})
                return {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "fiction-1",
                            "type": "function",
                            "function": {
                                "name": "weave_search",
                                "arguments": json.dumps({"query": "festival"}),
                            },
                        }
                    ],
                }
            ret = json.loads(history[-1]["content"])
            self.assertEqual(ret["sources"][0]["text"], store.row["text"])
            return {"content": "The notice says Sunday [S1]."}

        result = self.client.investigate(store, "When does it open?", response)
        self.assertEqual(result["sources"]["S1"]["locator"], store.row["locator"])
        self.assertEqual(result["sources"]["S1"]["text"], store.row["text"])
        self.assertTrue(result["evidence_cited"])
        self.assertEqual(seen, ["user", "tool"])
        self.assertEqual(store.requests, ["search", "read"])

    def test_bates_reopens_logical_record_and_keeps_metadata_separate(self):
        from discovery_weave.store import CaseIndex

        with (
            tempfile.TemporaryDirectory() as tmp,
            CaseIndex(Path(tmp) / "fiction.sqlite") as store,
        ):
            store.ingest(
                "B",
                [
                    dict(
                        key="logical-one",
                        title="Amended notice",
                        status="text",
                        bates_start="WEAVE001",
                        bates_end="WEAVE002",
                        custodian="Records desk",
                        metadata={"text_source": "shelf/internal-note.txt"},
                        passages=[
                            {
                                "locator": "supplied document text",
                                "text": "Move the rehearsal to Friday.",
                            }
                        ],
                    ),
                    dict(
                        key="logical-two",
                        title="Index entry",
                        status="metadata_only",
                        bates_start="WEAVE003",
                        bates_end="WEAVE003",
                        passages=[],
                    ),
                ],
            )

            def reply(history, tools):
                if history[-1]["role"] == "user":
                    return {
                        "tool_calls": [
                            {
                                "type": "function",
                                "id": "fiction-case",
                                "function": {
                                    "name": "weave_bates",
                                    "arguments": json.dumps({"identifier": "WEAVE002"}),
                                },
                            }
                        ]
                    }
                packet = json.loads(history[-1]["content"])
                self.assertNotIn("shelf/internal-note", json.dumps(packet))
                self.assertEqual(packet["catalogue"][0]["bates_end"], "WEAVE002")
                self.assertEqual(
                    packet["sources"][0]["locator"], "supplied document text"
                )
                self.assertIn("Friday", packet["sources"][0]["text"])
                return {"content": "The supplied document says Friday [S1]."}

            result = self.client.investigate(store, "What is in WEAVE002?", reply)
            self.assertTrue(result["evidence_cited"])
            self.assertEqual(result["sources"]["S1"]["production"], "B")
            from discovery_weave.http import dispatch

            body = dispatch(
                store, "read", {"passage_id": result["sources"]["S1"]["passage_id"]}
            )
            self.assertNotIn("metadata", body)
            self.assertNotIn("key", body)
            stub = dispatch(store, "bates", {"identifier": "WEAVE003"})["results"][0]
            self.assertEqual(stub["status"], "metadata_only")
            self.assertIsNone(stub["first_passage_id"])
            self.assertNotIn("text", stub)

    def test_no_tools_is_not_a_factual_answer(self):
        result = self.client.investigate(
            Fiction(),
            "Which day?",
            lambda *_: {"content": "The festival must open on Wednesday."},
        )
        self.assertFalse(result["evidence_cited"])
        self.assertEqual(result["status"], "no_evidence_returned")
        self.assertNotIn("Wednesday", result["answer"])

    def test_unknown_final_label_and_remote_url_are_refused(self):
        from discovery_weave.cli import _make_encoder

        with self.assertRaises(ValueError):
            self.client.investigate(
                Fiction(), "question", lambda *_: {"content": "No [S9]."}
            )
        with self.assertRaises(ValueError):
            self.client.local_chat("https://example.invalid/v1", "fiction", [], [])
        with self.assertRaises(ValueError):
            self.client.local_chat("http://example.invalid/v1", "fiction", [], [])
        parsed = self.client.parse_args(
            [
                "--case",
                "/tmp/fictional-case",
                "--base",
                "http://localhost:11434/v1",
                "--model",
                "fictional-chat",
                "--embed-url",
                "http://127.0.0.1:11434/v1",
                "--embed-model",
                "fictional-embed",
            ]
        )
        enc = _make_encoder(parsed)
        self.assertTrue(enc.identity.startswith("dw-oai-embed:"))

    def test_chat_loop_handles_documents_document_and_read_neighbors(self):
        from discovery_weave.store import CaseIndex

        with (
            tempfile.TemporaryDirectory() as tmp,
            CaseIndex(Path(tmp) / "fiction.sqlite") as store,
        ):
            store.ingest(
                "P1",
                [
                    {
                        "key": "hidden/source/report.txt",
                        "title": "Fictional Patrol Log",
                        "status": "text",
                        "custodian": "Officer Reed",
                        "metadata": {"source": "hidden/source/report.txt"},
                        "passages": [
                            {"locator": "p1", "text": "Gate closed at 21:00."},
                            {"locator": "p2", "text": "Lantern found at pier."},
                            {"locator": "p3", "text": "Boat departed at 21:15."},
                        ],
                    }
                ],
            )
            step = 0

            def reply(history, tools):
                nonlocal step
                step += 1
                if step == 1:
                    return {
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {
                                    "name": "weave_documents",
                                    "arguments": json.dumps({"title_contains": "patrol"}),
                                },
                            }
                        ]
                    }
                if step == 2:
                    pkt = json.loads(history[-1]["content"])
                    self.assertNotIn("hidden/source", json.dumps(pkt))
                    did = pkt["catalogue"][0]["document_id"]
                    return {
                        "tool_calls": [
                            {
                                "id": "c2",
                                "type": "function",
                                "function": {
                                    "name": "weave_document",
                                    "arguments": json.dumps({"document_id": did, "start": 0, "limit": 2}),
                                },
                            }
                        ]
                    }
                if step == 3:
                    pkt = json.loads(history[-1]["content"])
                    mid_pid = pkt["sources"][1]["passage_id"]
                    return {
                        "tool_calls": [
                            {
                                "id": "c3",
                                "type": "function",
                                "function": {
                                    "name": "weave_read",
                                    "arguments": json.dumps({"passage_id": mid_pid, "before": 1, "after": 1}),
                                },
                            }
                        ]
                    }
                pkt = json.loads(history[-1]["content"])
                texts = [s["text"] for s in pkt["sources"]]
                self.assertEqual(
                    texts,
                    [
                        "Gate closed at 21:00.",
                        "Lantern found at pier.",
                        "Boat departed at 21:15.",
                    ],
                )
                return {"content": "The gate closed [S1] before the boat departed [S3]."}

            res = self.client.investigate(store, "What happened at the gate?", reply)
            self.assertEqual(res["status"], "cited_answer")
            self.assertEqual(set(res["sources"]), {"S1", "S3"})


class LiveToolsAndMCPTests(unittest.TestCase):
    def setUp(self):
        from discovery_weave.store import CaseIndex

        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        base = Path(self.dir.name)
        token_path = base / "tool-token"
        self.secret = secrets.token_urlsafe(32)
        token_path.write_text(self.secret + "\n", encoding="ascii")
        token_path.chmod(0o600)
        self.db_path = base / "case.sqlite3"
        with CaseIndex(self.db_path) as writer:
            writer.ingest(
                "ProdA",
                [
                    {
                        "key": "secret/path/transcript.vtt",
                        "title": "Harbor Transcript",
                        "status": "text",
                        "custodian": "Desk 4",
                        "bates_start": "HRB001",
                        "bates_end": "HRB003",
                        "metadata": {"source": "secret/path/transcript.vtt"},
                        "passages": [
                            {"locator": "seg 1", "text": "Opening statement at dock."},
                            {"locator": "seg 2", "text": "MIRANDA warning administered."},
                            {"locator": "seg 3", "text": "Closing remarks recorded."},
                        ],
                    }
                ],
            )
        self.store = CaseIndex(self.db_path, readonly=True)
        self.addCleanup(self.store.close)
        self.server = make_server(
            None,
            token_path,
            0,
            host="127.0.0.1",
            allowed_hosts=["discovery-weave"],
            store_factory=lambda: CaseIndex(self.db_path, readonly=True),
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(self._close)

    def _close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def post(self, path, body, *, authorized=True, host=None, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.secret
        if host is not None:
            headers["Host"] = host
        if origin is not None:
            headers["Origin"] = origin
        try:
            conn.request("POST", path, body=json.dumps(body), headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
        finally:
            conn.close()

    def test_document_documents_read_window_and_case_insensitive_literal_routes(self):
        st, docs = self.post("/v1/documents", {"title_contains": "HARBOR"})
        self.assertEqual(st, 200)
        self.assertEqual(docs["total_documents"], 1)
        self.assertNotIn("secret/path", json.dumps(docs))
        did = docs["results"][0]["document_id"]

        st, doc = self.post("/v1/document", {"document_id": did, "start": 1, "limit": 2})
        self.assertEqual(st, 200)
        self.assertEqual(doc["total_passages"], 3)
        self.assertEqual([p["position"] for p in doc["passages"]], [1, 2])
        self.assertNotIn("secret/path", json.dumps(doc))

        st, lit = self.post(
            "/v1/literal",
            {"phrase": "miranda", "case_sensitive": False, "document_id": did, "offset": 0},
        )
        self.assertEqual(st, 200)
        self.assertEqual(lit["matched_passages"], 1)
        self.assertFalse(lit["case_sensitive"])
        pid = lit["results"][0]["passage_id"]

        st, opened = self.post("/v1/read", {"passage_id": pid, "before": 1, "after": 1})
        self.assertEqual(st, 200)
        self.assertEqual(opened["before"][0]["text"], "Opening statement at dock.")
        self.assertEqual(opened["after"][0]["text"], "Closing remarks recorded.")
        self.assertNotIn("metadata", opened)
        self.assertNotIn("key", opened)

        st, bad = self.post("/v1/literal", {"phrase": "miranda", "case_sensitive": "false"})
        self.assertEqual(st, 400)

    def test_mcp_http_rpc_and_allowlisted_host_enforcement(self):
        from discovery_weave import mcp

        self.assertEqual(self.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, authorized=False)[0], 401)
        st, init = self.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(st, 200)
        self.assertEqual(init["result"]["serverInfo"]["name"], "discovery-weave")

        st, note = self.post("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual((st, note), (202, None))

        st, listed = self.post("/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(st, 200)
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertTrue({"weave_search", "weave_literal", "weave_bates", "weave_read", "weave_document", "weave_documents", "weave_status"} <= names)

        st, called = self.post(
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "weave_literal", "arguments": {"phrase": "miranda", "case_sensitive": True}},
            },
            host=f"discovery-weave:{self.server.server_port}",
        )
        self.assertEqual(st, 200)
        self.assertFalse(called["result"]["isError"])
        self.assertEqual(called["result"]["structuredContent"]["matched_passages"], 0)
        self.assertNotIn("secret/path", json.dumps(called))

        # Origin header still refused even for allowlisted internal container host.
        st, _ = self.post(
            "/mcp",
            {"jsonrpc": "2.0", "id": 4, "method": "ping"},
            host=f"discovery-weave:{self.server.server_port}",
            origin="https://evil.example",
        )
        self.assertEqual(st, 403)

        # Direct handle_rpc error safety checks
        missing = mcp.handle_rpc(
            self.store,
            None,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "weave_read", "arguments": {"passage_id": "missing"}}},
        )
        assert missing is not None
        self.assertTrue(missing["result"]["isError"])

    def test_non_loopback_bind_requires_allow_hosts(self):
        token_path = Path(self.dir.name) / "tool-token"
        with self.assertRaises(ValueError):
            make_server(self.store, token_path, 0, host="0.0.0.0")


if __name__ == "__main__":
    unittest.main()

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

    def test_protocol_source_reopens_and_final_links(self):
        store = Fiction()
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
        with self.assertRaises(ValueError):
            self.client.investigate(
                Fiction(), "question", lambda *_: {"content": "No [S9]."}
            )
        with self.assertRaises(ValueError):
            self.client.local_chat("https://example.invalid/v1", "fiction", [], [])

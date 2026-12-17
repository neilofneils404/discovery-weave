"""Single-case WebUI tool contract with fake host context and real loopback HTTP."""

import importlib.util
import json
import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from discovery_weave.http import make_server
from discovery_weave.store import CaseIndex


class NumericFixture:
    identity = "invented"

    def encode(self, texts):
        return [[1.0, 0.0] if "shuttle" in text else [0.0, 1.0] for text in texts]


def record(text):
    return {
        "key": "schedule",
        "title": "Fictional calendar",
        "metadata": {"source": "omit-this-field"},
        "status": "text",
        "passages": [{"locator": "row 1", "text": text}],
    }


class AssistantTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "examples" / "openwebui_tool.py"
        spec = importlib.util.spec_from_file_location("office_tool", path)
        self.host = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.host)
        self.tool = self.host.Tools()
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.host._TOKEN = root / "test-key"
        self.secret = secrets.token_urlsafe()
        self.host._TOKEN.write_text(self.secret, encoding="ascii")
        self.host._TOKEN.chmod(0o600)
        db = root / "new.sqlite3"
        self.writer = self.enterContext(CaseIndex(db))
        self.encoder = NumericFixture()
        self.writer.ingest("A", [record("Tuesday shuttle")], encoder=self.encoder)
        self.writer.ingest("B", [record("Friday shuttle")], encoder=self.encoder)
        self.server = self.enterContext(
            make_server(
                None,
                self.host._TOKEN,
                encoder=self.encoder,
                store_factory=lambda: CaseIndex(db, readonly=True),
            )
        )
        self.host._PORT = self.server.server_port
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)
        self.emit = AsyncMock()
        self.args = {
            "__user__": {"id": "reader"},
            "__request__": object(),
            "__metadata__": {},
            "__id__": "discovery_weave",
            "__event_emitter__": self.emit,
        }
        self.guard = self.enterContext(patch.object(self.host, "_permitted", return_value=True))

    async def call(self, method, *values):
        output = await method(*values, **self.args)
        for omitted in (self.secret, "omit-this-field", str(self.host._TOKEN), "encoder_identity"):
            self.assertNotIn(omitted, output)
        return json.loads(output)

    async def test_overview_supplement_and_reopen(self):
        result = await self.call(self.tool.weave_overview)
        self.assertEqual((result["productions"], result["passages"]), (2, 2))
        self.emit.assert_not_awaited()
        ranked = await self.call(self.tool.weave_search, "shuttle")
        self.assertEqual({s["production"] for s in ranked["sources"]}, {"A", "B"})
        self.assertEqual(self.emit.await_count, 2)
        for source, event in zip(ranked["sources"], self.emit.await_args_list):
            envelope = event.args[0]
            self.assertEqual(envelope["type"], "source")
            card = envelope["data"]
            self.assertEqual(card["document"], [source["text"]])
            self.assertEqual(card["citation_ids"], [source["citation"]])
            self.assertTrue(card["metadata"][0]["source"].startswith("weave-"))
            self.assertNotIn(self.secret, json.dumps(envelope))
        hit = (await self.call(self.tool.weave_search, "shuttle", "B"))["sources"][0]
        self.assertEqual(hit["text"], "Friday shuttle")
        opened = await self.call(self.tool.weave_read, hit["passage_id"])
        self.assertIn(hit, opened["sources"])
        literal = await self.call(self.tool.weave_exact, "FRIDAY")
        self.assertEqual(literal["matched_passages"], 1)
        self.assertEqual(literal["sources"][0], hit)
        self.writer.ingest("B", [record("Sunday shuttle")], encoder=self.encoder)
        before = self.emit.await_count
        self.assertIn("error", await self.call(self.tool.weave_read, hit["passage_id"]))
        self.assertEqual(self.emit.await_count, before)

    async def test_denied_before_network_and_after_lookup(self):
        self.guard.return_value = False
        with patch.object(self.host, "_post") as post:
            self.assertIn("error", await self.call(self.tool.weave_search, "shuttle"))
            post.assert_not_called()
        self.guard.side_effect = [True, False]
        self.assertIn("error", await self.call(self.tool.weave_search, "shuttle"))
        self.emit.assert_not_awaited()

    async def test_unavailable_semantic_search_and_invalid_token(self):
        with patch.object(self.encoder, "encode", side_effect=RuntimeError("hidden")):
            result = await self.call(self.tool.weave_search, "shuttle")
            self.assertIn("error", result)
            self.assertNotIn("hidden", str(result))
        self.host._TOKEN.chmod(0o644)
        self.assertIn("error", await self.call(self.tool.weave_overview))
        self.host._TOKEN.chmod(0o600)
        self.host._TOKEN.write_text(secrets.token_urlsafe(), encoding="ascii")
        self.assertIn("error", await self.call(self.tool.weave_overview))
        self.emit.assert_not_awaited()

    async def test_incomplete_semantics_and_literal_pagination(self):
        for letter in "CDE":
            self.writer.ingest(letter, [record("Wednesday shuttle")])
        result = await self.call(self.tool.weave_search, "shuttle")
        self.assertEqual(result["coverage"]["missing_passages"], 3)
        self.assertIn("warning", result)
        page = await self.call(self.tool.weave_exact, "shuttle")
        self.assertEqual(page["scanned_passages"], 5)
        self.assertFalse(page["complete"])
        self.assertEqual(page["next_offset"], 4)
        last = await self.call(self.tool.weave_exact, "shuttle", 4)
        self.assertEqual(last["returned"], 1)
        self.assertIsNone(last["next_offset"])

    async def test_access_lost_between_cards_stops_next_card_and_answer(self):
        self.guard.side_effect = [True, True, False]
        self.assertIn("error", await self.call(self.tool.weave_search, "shuttle"))
        self.assertEqual(self.emit.await_count, 1)

    async def test_missing_context_and_unsupported_arguments(self):
        with patch.object(self.host, "_post") as post:
            self.args["__event_emitter__"] = None
            self.assertIn("error", await self.call(self.tool.weave_search, "shuttle"))
            self.args["__event_emitter__"] = self.emit
            for method, args in (
                (self.tool.weave_read, ("../fiction",)),
                (self.tool.weave_exact, ("shuttle", -1)),
                (self.tool.weave_search, ("x" * 4097,)),
            ):
                self.assertIn("error", await self.call(method, *args))
            post.assert_not_called()

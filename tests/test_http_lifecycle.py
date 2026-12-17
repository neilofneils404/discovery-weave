"""Check request ownership with a temporary SQLite database and loopback HTTP."""

import http.client
import json
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import Mock

from discovery_weave.http import make_server
from discovery_weave.store import CaseIndex


class TrackedReader(CaseIndex):
    def __init__(self, path):
        super().__init__(path, readonly=True)
        self.owner = threading.current_thread()
        self.closed_by = []
        self.closed = threading.Event()

    def close(self):
        super().close()
        self.closed_by.append(threading.current_thread())
        self.closed.set()


class StoreLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.token = self.root / "tool-token"
        self.secret = secrets.token_urlsafe(32)
        self.token.write_text(self.secret, encoding="ascii")
        self.token.chmod(0o600)

    def start(self, store=None, factory=None):
        server = self.enterContext(make_server(store, self.token, store_factory=factory))
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)

    def post(self, route, body, *, authorized=True):
        headers = {"Content-Type": "application/json"}
        if authorized:
            headers["Authorization"] = "Bearer " + self.secret
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request("POST", route, json.dumps(body), headers)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def test_each_reader_closes_on_its_worker_before_server_shutdown(self):
        db = self.root / "case.sqlite3"
        with CaseIndex(db):
            pass
        readers = []

        def factory():
            reader = TrackedReader(db)
            readers.append(reader)
            return reader

        self.start(factory=factory)
        self.assertEqual(self.post("/v1/status", {}, authorized=False), 401)
        self.assertEqual(readers, [])
        rpc = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "weave_status", "arguments": {}},
        }
        for route, body, expected in [
            ("/v1/status", {}, 200),
            ("/v1/search", {}, 400),
            ("/mcp", rpc, 200),
            ("/v1/status", {}, 200),
        ]:
            count = len(readers)
            self.assertEqual(self.post(route, body), expected)
            self.assertEqual(len(readers), count + 1)
            reader = readers[-1]
            self.assertTrue(reader.closed.wait(2), "request left SQLite reader open")
            self.assertEqual(reader.closed_by, [reader.owner])

    def test_single_threaded_server_borrows_the_callers_store(self):
        store = Mock()
        store.status.return_value = {}
        self.start(store=store)
        self.assertEqual(self.post("/v1/status", {}), 200)
        self.assertEqual(self.post("/v1/status", {}), 200)
        store.close.assert_not_called()

"""Offline by default. Set DISCOVERY_WEAVE_MODEL_DIR for actual CPU inference."""

import hashlib
import importlib.util
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from discovery_weave import semantic

ROOT = Path(__file__).resolve().parents[1]
QUERY = "How were chilled meals kept fresh during transport?"
PASSAGES = [
    "A refrigerated van prevented packed lunches from spoiling.",
    "Each driver signed a log before returning the empty truck.",
    "The catering invoice lists pastries and fruit by unit price.",
]


def fetch_script():
    spec = importlib.util.spec_from_file_location(
        "weave_model_installer", ROOT / "scripts/fetch_model.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SemanticFilesTest(unittest.TestCase):
    def setUp(self):
        # Invented bytes stand in for the two assets only in install/integrity tests.
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.dest = Path(self.home.name) / "assets"
        self.payloads = {
            "tokenizer.json": b"tokenizer fixture",
            "tiny.onnx": b"graph fixture",
        }
        assets = tuple(
            semantic.Asset(n, n, len(b), hashlib.sha256(b).hexdigest())
            for n, b in self.payloads.items()
        )
        swap = patch.object(semantic, "ASSETS", assets)
        swap.start()
        self.addCleanup(swap.stop)
        self.installer = fetch_script()

    def test_verified_replay_no_download_no_rewrite(self):
        with patch.object(
            self.installer, "_download", side_effect=lambda a: self.payloads[a.name]
        ) as download:
            self.installer.install(self.dest)
            self.assertEqual(download.call_count, len(self.payloads))
        before = {
            p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.dest.iterdir()
        }
        self.assertEqual({n: data for n, (data, _) in before.items()}, self.payloads)
        with patch.object(
            self.installer,
            "_download",
            side_effect=AssertionError("unexpected download"),
        ):
            self.installer.install(self.dest)
        self.assertEqual(
            before,
            {
                p.name: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.dest.iterdir()
            },
        )

    def test_partial_unknown_or_same_size_wrong_bytes_refused_before_network(self):
        self.dest.mkdir()
        with patch.object(
            self.installer,
            "_download",
            side_effect=AssertionError("unexpected download"),
        ):
            for entries in (
                {"tiny.onnx": b"partial"},
                {"notes": b"unrelated"},
                {**self.payloads, "notes": b"unrelated"},
                {**self.payloads, "tiny.onnx": b"!" * len(self.payloads["tiny.onnx"])},
            ):
                with self.subTest(names=tuple(entries)):
                    for p in self.dest.iterdir():
                        p.unlink()
                    for name, data in entries.items():
                        (self.dest / name).write_bytes(data)
                    with self.assertRaises(semantic.SemanticError):
                        self.installer.install(self.dest)
                    with self.assertRaises(semantic.SemanticError):
                        semantic.LocalEncoder(self.dest)
                    self.assertEqual(
                        entries, {p.name: p.read_bytes() for p in self.dest.iterdir()}
                    )

    def test_bad_download_does_not_publish_even_the_good_asset(self):
        with patch.object(
            self.installer,
            "_download",
            side_effect=[b"tokenizer fixture", b"changed graph"],
        ):
            with self.assertRaises(semantic.SemanticError):
                self.installer.install(self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_hardlink_target_and_out_of_scope_redirect_refused(self):
        self.dest.mkdir()
        for name, data in self.payloads.items():
            outside = self.dest.parent / name
            outside.write_bytes(data)
            os.link(outside, self.dest / name)
        with patch.object(
            self.installer,
            "_download",
            side_effect=AssertionError("unexpected download"),
        ):
            with self.assertRaises(semantic.SemanticError):
                self.installer.install(self.dest)
        redirects = self.installer._PublicRedirects()
        for url in (
            "http://huggingface.co/model",
            "https://hf.co.invalid/model",
            "https://name@huggingface.co/model",
            "https://huggingface.co:8443/model",
        ):
            with self.subTest(url=url), self.assertRaises(semantic.SemanticError):
                redirects.redirect_request(None, None, 302, "", {}, url)

    def test_changed_destination_during_download_refuses_without_writes(self):
        def racing_file(asset):
            (self.dest / "new-foreign-name").touch(exist_ok=True)
            return self.payloads[asset.name]

        with patch.object(self.installer, "_download", side_effect=racing_file):
            with self.assertRaises(semantic.SemanticError):
                self.installer.install(self.dest)
        self.assertEqual([p.name for p in self.dest.iterdir()], ["new-foreign-name"])

    def test_directory_and_member_symlinks_refused(self):
        real = self.dest.parent / "real"
        real.mkdir()
        self.dest.symlink_to(real, target_is_directory=True)
        with patch.object(
            self.installer,
            "_download",
            side_effect=AssertionError("unexpected download"),
        ):
            with self.assertRaises(semantic.SemanticError):
                self.installer.install(self.dest)
            self.assertEqual(list(real.iterdir()), [])
            self.dest.unlink()
            self.dest.mkdir()
            for name, data in self.payloads.items():
                (real / name).write_bytes(data)
                (self.dest / name).symlink_to(real / name)
            with self.assertRaises(semantic.SemanticError):
                self.installer.install(self.dest)
            with self.assertRaises(semantic.SemanticError):
                semantic.LocalEncoder(self.dest)


class PreprocessingTest(unittest.TestCase):
    def test_identity_binds_asset_and_preprocessing_and_library_versions(self):
        versions = ("numpy-test", "runtime-test", "tokenizer-test")
        original = semantic._identity(versions)
        self.assertNotEqual(
            original, semantic._identity(("numpy-test", "other", "tokenizer-test"))
        )
        with patch.object(semantic, "OVERLAP", semantic.OVERLAP + 1):
            self.assertNotEqual(original, semantic._identity(versions))
        first, second = semantic.ASSETS
        for i, a in enumerate((first, second)):
            changed = list(semantic.ASSETS)
            changed[i] = semantic.Asset(a.name, a.upstream, a.size, "0" * 64)
            with patch.object(semantic, "ASSETS", tuple(changed)):
                self.assertNotEqual(original, semantic._identity(versions))

    def test_windows_include_every_piece_once_and_overlap_as_context_only(self):
        for length in (0, 1, 253, 254, 255, 476, 477, 1025):
            with self.subTest(length=length):
                body = list(range(5000, 5000 + length))
                selected, previous = [], None
                for ids, keep in semantic._windows(body):
                    self.assertEqual((ids[0], ids[-1]), (101, 102))
                    self.assertLessEqual(len(ids), 256)
                    if previous is not None:
                        self.assertEqual(ids[1:33], previous[-33:-1])
                    selected.extend(ids[keep])
                    previous = ids
                self.assertEqual(selected, [101, *body, 102])

    def test_base_runtime_does_not_attempt_semantic_imports(self):
        # Fresh interpreter, active import denial: a swallowed ImportError still fails.
        script = textwrap.dedent("""
            import sys, tempfile
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            forbidden = {'numpy', 'onnxruntime', 'tokenizers', 'torch', 'transformers',
                         'sentence_transformers', 'huggingface_hub'}
            attempts = []
            class NoML:
                def find_spec(self, fullname, path, target=None):
                    if fullname.partition('.')[0] in forbidden:
                        attempts.append(fullname)
                        raise ImportError('optional ML disabled for this fixture')
            sys.meta_path.insert(0, NoML())
            from discovery_weave.cli import model
            from discovery_weave.store import CaseIndex
            assert model(None) is None
            with tempfile.TemporaryDirectory() as temp:
                case = Path(temp) / 'fiction.sqlite3'
                line = 'Fictional saffron umbrellas arrived at noon.'
                doc = {'key': 'note', 'title': 'Note', 'status': 'text',
                       'passages': [{'locator': 'line 1', 'text': line}]}
                with CaseIndex(case) as writer:
                    assert writer.ingest('FICTION', [doc])['inserted'] == 1
                with CaseIndex(case, readonly=True) as reader:
                    hit, = reader.search('saffron', mode='keyword')['results']
                    assert hit['text'] == line and reader.read(hit['passage_id'])['text'] == line
            assert not attempts and not forbidden.intersection(sys.modules), attempts

            # The optional adapter is safe to import, too; only construction needs the extras.
            import discovery_weave.semantic
            assert not attempts and not forbidden.intersection(sys.modules), attempts
            print('base lexical retrieval without ML: verified')
        """)
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", script, str(ROOT / "src")],
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("base lexical retrieval without ML: verified", result.stdout)

    def test_builtin_model_verify_reads_offline_and_refuses_tampered(self):
        from discovery_weave import _model_fetch

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "assets"
            payloads = {
                "tokenizer.json": b"tokenizer fixture",
                "tiny.onnx": b"graph fixture",
            }
            assets = tuple(
                semantic.Asset(n, n, len(b), hashlib.sha256(b).hexdigest())
                for n, b in payloads.items()
            )
            with patch.object(semantic, "ASSETS", assets):
                _model_fetch.install(dest, downloader=lambda a: payloads[a.name])
                info = _model_fetch.verify(dest)
                self.assertTrue(info["verified"])
                (dest / "extra.bin").write_bytes(b"oops")
                with self.assertRaises(semantic.SemanticError):
                    _model_fetch.verify(dest)


class OpenAICompatibleEncoderTest(unittest.TestCase):
    def test_endpoint_validation_and_index_sorting_and_store_integration(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import json
        import threading
        from discovery_weave.store import CaseIndex

        seen_paths = []
        vectors = {
            "shuttle schedule": [1.0, 0.0],
            "bus departure": [0.95, 0.05],
            "mirror calibration": [0.0, 1.0],
        }

        class Stub(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                seen_paths.append(self.path)
                n = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(n))
                items = [
                    {
                        "index": i,
                        "embedding": vectors.get(text, [0.5, 0.5]),
                    }
                    for i, text in enumerate(req["input"])
                ]
                # Return out-of-order to verify client sorts by index.
                items.reverse()
                packet = json.dumps({"data": items}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(packet)))
                self.end_headers()
                self.wfile.write(packet)

        server = HTTPServer(("127.0.0.1", 0), Stub)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            enc = semantic.OpenAICompatibleEncoder(
                f"http://127.0.0.1:{server.server_port}/v1",
                "fictional-embed-v1",
            )
            self.assertTrue(enc.identity.startswith("dw-oai-embed:"))
            self.assertEqual(enc.encode([]), [])
            self.assertEqual(seen_paths, [])
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "case.sqlite3"
                with CaseIndex(db_path) as writer:
                    writer.ingest(
                        "P1",
                        [
                            {
                                "key": "d1",
                                "title": "Bus",
                                "status": "text",
                                "passages": [{"locator": "p1", "text": "bus departure"}],
                            },
                            {
                                "key": "d2",
                                "title": "Optics",
                                "status": "text",
                                "passages": [{"locator": "p1", "text": "mirror calibration"}],
                            },
                        ],
                    )
                    res = writer.build_vectors(enc)
                    self.assertEqual(res["added"], 2)
                with CaseIndex(db_path, readonly=True) as reader:
                    hits = reader.search("shuttle schedule", mode="semantic", encoder=enc)["results"]
                    self.assertEqual(hits[0]["text"], "bus departure")
            self.assertTrue(all(p == "/v1/embeddings" for p in seen_paths))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

        # Host policy enforcement
        for bad_url, allow_priv in [
            ("https://127.0.0.1:8000/v1", True),
            ("http://8.8.8.8:8000/v1", True),
            ("http://remote.example/v1", True),
            ("http://169.254.169.254/v1", True),
            ("http://ollama:11434/v1", False),
            ("http://10.0.0.5:11434/v1", False),
            ("http://127.0.0.1:8000/other", False),
        ]:
            with self.subTest(url=bad_url), self.assertRaises(semantic.SemanticError):
                semantic.OpenAICompatibleEncoder(bad_url, "m", allow_private_host=allow_priv)

        # Private/container host allowed with explicit opt-in
        for ok_url in ("http://ollama:11434/v1", "http://10.0.0.5:11434/v1/embeddings"):
            e = semantic.OpenAICompatibleEncoder(ok_url, "m", allow_private_host=True)
            self.assertTrue(e.identity.startswith("dw-oai-embed:"))


@unittest.skipUnless(
    os.environ.get("DISCOVERY_WEAVE_MODEL_DIR"),
    "explicit local model directory not supplied",
)
class RealEncoderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.encoder = semantic.LocalEncoder(os.environ["DISCOVERY_WEAVE_MODEL_DIR"])

    def test_natural_paraphrase(self):
        words = lambda text: set(re.findall(r"[a-z]+", text.lower()))
        self.assertFalse(
            words(QUERY) & words(PASSAGES[0]), "positive should share no literal word"
        )
        vectors = self.encoder.encode([QUERY, *PASSAGES])
        self.assertEqual(len(vectors), len(PASSAGES) + 1)
        for vector in vectors:
            self.assertEqual(len(vector), 384)
            self.assertAlmostEqual(math.sqrt(sum(x * x for x in vector)), 1.0, places=6)
        scores = [sum(x * y for x, y in zip(vectors[0], v)) for v in vectors[1:]]
        self.assertGreater(scores[0], max(scores[1:]) + 0.10, scores)
        self.assertEqual(self.encoder.encode([QUERY])[0], vectors[0])
        self.assertTrue(self.encoder.identity)

    def test_tail_past_first_context_changes_vector(self):
        common = "paper " * 300
        a, b = self.encoder.encode(
            [common + "waterfall " * 70, common + "telescope " * 70]
        )
        self.assertLess(sum(x * y for x, y in zip(a, b)), 0.999)

    def test_actual_semantic_hit_reopens_current_fictional_passage(self):
        from discovery_weave.store import CaseIndex

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "fiction.sqlite3"
            docs = [
                {
                    "key": f"note-{i}",
                    "title": "Lunch delivery",
                    "status": "text",
                    "passages": [{"locator": f"line-{i}", "text": text}],
                }
                for i, text in enumerate(PASSAGES)
            ]
            with CaseIndex(path) as writer:
                self.assertEqual(writer.ingest("FICTION", docs)["inserted"], len(docs))
                self.assertEqual(writer.build_vectors(self.encoder)["added"], len(docs))
            with CaseIndex(path, readonly=True) as reader:
                (hit,) = reader.search(
                    QUERY, mode="semantic", encoder=self.encoder, limit=1
                )["results"]
                self.assertEqual(hit["text"], PASSAGES[0])
                opened = reader.read(hit["passage_id"])
                assert opened is not None, "winning passage should still be current"
                self.assertEqual(
                    (opened["text"], opened["locator"]), (PASSAGES[0], "line-0")
                )

    def test_empty_and_input_errors_do_not_echo_text(self):
        self.assertEqual(self.encoder.encode([]), [])
        self.assertEqual(len(self.encoder.encode([""])[0]), 384)
        for bad in (
            "not a list",
            [None],
            ["private-marker\ud800"],
            ["Z" * (semantic.MAX_TEXT_CHARS + 1)],
        ):
            with self.assertRaises((semantic.SemanticError, TypeError)) as error:
                self.encoder.encode(bad)
            self.assertNotIn("private-marker", str(error.exception))
            self.assertNotIn("ZZZZ", str(error.exception))


if __name__ == "__main__":
    unittest.main()

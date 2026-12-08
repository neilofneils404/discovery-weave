"""Fictional store contract tests; the vector double is not a language model."""

import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast

from discovery_weave.store import CaseIndex


def record(key, *parts, title=None, **fields):
    return {
        "key": key,
        "title": title if title is not None else key,
        "status": "text" if parts else "catalogue only",
        "passages": [{"locator": locator, "text": text} for locator, text in parts],
        **fields,
    }


class FixtureEncoder:
    """Explicit, invented coordinates for testing cosine and model isolation only."""

    def __init__(self, coordinates=None, identity="fixture-coordinate-grid-v1"):
        self.identity = identity
        self.coordinates = coordinates or {}
        self.calls = []

    def encode(self, texts):
        self.calls.append(texts.copy())
        return [self.coordinates.get(text, [3.0, 4.0]) for text in texts]


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "museum study"
        self.case = CaseIndex(self.path)
        self.addCleanup(self.case.close)

    def open_passage(self, pid: str) -> dict:
        result = self.case.read(pid)
        if result is None:
            self.fail("Expected this fictional citation to reopen.")
        return result

    def test_replay_omissions_and_separate_deliveries(self):
        note = record(
            "tray/note.txt",
            ("leaf 1", "The felt moth is violet."),
            title="note.txt",
            bates_start="MTH008",
            bates_end="MTH012",
            custodian="Kite Desk",
            metadata={"shelf": ["east", "high"]},
        )
        other = record(
            "box/note.txt", ("leaf 1", "The felt moth is violet."), title="note.txt"
        )
        self.assertEqual(
            self.case.ingest("Tray A", iter([note, other])),
            {"inserted": 2, "updated": 0, "unchanged": 0},
        )
        self.assertEqual(self.case.ingest("Tray B", [note])["inserted"], 1)
        self.assertEqual(
            self.case.ingest("Tray A", [note]),
            {"inserted": 0, "updated": 0, "unchanged": 1},
        )
        hits = self.case.search("violet")["results"]
        self.assertEqual(len(hits), 3)
        self.assertEqual(len({x["document_id"] for x in hits}), 3)
        self.assertEqual(len({x["passage_id"] for x in hits}), 3)
        for hit in hits:
            opened = self.open_passage(hit["passage_id"])
            for field in ("document_id", "production", "title", "locator", "text"):
                self.assertEqual(opened[field], hit[field])
        scoped = self.case.search("violet", production="Tray B")["results"]
        self.assertEqual(len(scoped), 1)
        opened = self.open_passage(scoped[0]["passage_id"])
        self.assertEqual(
            (opened["key"], opened["custodian"], opened["metadata"]),
            ("tray/note.txt", "Kite Desk", {"shelf": ["east", "high"]}),
        )
        self.assertEqual(self.case.status()["productions"], 2)

    def test_shorter_replacement_removes_stale_text_locators_and_vectors(self):
        encoder = FixtureEncoder()
        early = record(
            "ledger",
            ("row A", "walnut"),
            ("row B", "ochre"),
            ("row C", "pewter"),
            ("row D", "tailstone"),
        )
        self.case.ingest("Cart", [early], encoder=encoder)
        ids = {
            word: self.case.search(word)["results"][0]["passage_id"]
            for word in ("walnut", "ochre", "pewter", "tailstone")
        }
        doc_id = self.open_passage(ids["ochre"])["document_id"]
        later = record(
            "ledger", ("row B", "ochre"), ("row A", "cedar"), ("row Z", "pewter")
        )
        self.assertEqual(self.case.ingest("Cart", [later])["updated"], 1)
        self.assertEqual(self.open_passage(ids["ochre"])["locator"], "row B")
        for old in ("walnut", "pewter", "tailstone"):
            self.assertIsNone(self.case.read(ids[old]))
        for old in ("walnut", "tailstone"):
            self.assertFalse(self.case.search(old)["results"])
            self.assertEqual(self.case.literal(old)["matched_passages"], 0)
        new_pewter = self.case.search("pewter")["results"][0]
        self.assertEqual(new_pewter["document_id"], doc_id)
        self.assertEqual(new_pewter["locator"], "row Z")
        self.assertNotEqual(new_pewter["passage_id"], ids["pewter"])
        partial = self.case.search("swatch", mode="semantic", encoder=encoder)
        self.assertEqual([x["passage_id"] for x in partial["results"]], [ids["ochre"]])
        self.assertTrue(any("partial" in message for message in partial["cautions"]))
        self.assertEqual(self.case.build_vectors(encoder)["added"], 2)
        self.assertEqual(self.case.build_vectors(encoder)["added"], 0)
        self.assertEqual(
            {
                x["text"]
                for x in self.case.search("swatch", mode="semantic", encoder=encoder)[
                    "results"
                ]
            },
            {"ochre", "cedar", "pewter"},
        )
        self.assertEqual(self.case.status()["vectors"], 3)
        hybrid = self.case.search("tailstone", mode="hybrid", encoder=encoder)
        self.assertEqual(
            {x["text"] for x in hybrid["results"]}, {"ochre", "cedar", "pewter"}
        )
        for hit in hybrid["results"]:
            self.assertEqual(self.open_passage(hit["passage_id"])["text"], hit["text"])

    def test_duplicate_passages_and_metadata_only_correction(self):
        encoder = FixtureEncoder()
        dup = record(
            "folio",
            ("seam", "indigo"),
            ("seam", "indigo"),
            ("edge", "indigo"),
            bates_start="YRN07",
            metadata={"yarn": 2, "fold": 1},
        )
        self.case.ingest("Bundle", [dup], encoder=encoder)
        before = self.case.literal("indigo")["results"]
        self.assertEqual(len({r["passage_id"] for r in before}), 3)
        reorder_metadata = dict(dup, metadata={"fold": 1, "yarn": 2})
        self.assertEqual(
            self.case.ingest("Bundle", [reorder_metadata], encoder=encoder)[
                "unchanged"
            ],
            1,
        )
        correction = dict(dup, title="New title", bates_start="YRN08")
        self.assertEqual(
            self.case.ingest("Bundle", [correction], encoder=encoder)["updated"], 1
        )
        self.assertEqual(len(encoder.calls), 1)
        self.assertFalse(self.case.bates("YRN07")["results"])
        for r in before:
            self.assertEqual(self.open_passage(r["passage_id"])["title"], "New title")

    def test_atomicity_for_iterator_duplicate_key_and_invalid_document(self):
        old = record("panel", ("v1", "foxglove"))
        self.case.ingest("Frame", [old], encoder=FixtureEncoder())
        old_id = self.case.search("foxglove")["results"][0]["passage_id"]
        before = self.case.status()
        changed = record("panel", ("v2", "thistle"))

        def interrupted():
            yield changed
            yield record("extra", ("v1", "straw"))
            raise RuntimeError("fictional interrupted delivery")

        with self.assertRaises(RuntimeError):
            self.case.ingest("Frame", interrupted())
        for bad in (
            [changed, dict(changed, title="duplicate in same batch")],
            [changed, {"key": "bad", "passages": []}],
        ):
            with self.assertRaises(ValueError):
                self.case.ingest("Frame", bad)
        self.assertEqual(self.case.status(), before)
        self.assertEqual(self.open_passage(old_id)["text"], "foxglove")
        self.assertFalse(self.case.search("thistle straw")["results"])

    def test_bounded_incremental_embedding_and_bad_late_batch_rollback(self):
        docs = [record(f"drawer-{i}", ("face", f"tile {i}")) for i in range(71)]
        docs += [record("empty"), record("blank face", ("face", " \t"))]
        bad = FixtureEncoder({"tile 70": [1, 2, 3]})
        with self.assertRaises(ValueError):
            self.case.ingest("Cabinet", docs, encoder=bad)
        self.assertEqual(self.case.status()["documents"], 0)
        self.assertEqual(self.case.status()["vectors"], 0)
        self.assertGreater(len(bad.calls), 1)
        self.case.ingest("Cabinet", docs)
        with self.assertRaises(ValueError):
            self.case.build_vectors(bad)
        self.assertEqual(self.case.status()["vectors"], 0)
        encoder = FixtureEncoder()
        self.assertEqual(self.case.build_vectors(encoder)["added"], 71)
        self.assertEqual(
            sorted(t for call in encoder.calls for t in call),
            sorted(f"tile {i}" for i in range(71)),
        )
        self.assertLessEqual(max(map(len, encoder.calls)), 32)
        self.assertLess(len(encoder.calls), 71)
        self.assertEqual(self.case.status()["vector_coverage"]["eligible_passages"], 71)
        before = len(encoder.calls)
        self.assertEqual(
            self.case.ingest("Cabinet", docs, encoder=encoder)["unchanged"], 73
        )
        self.assertEqual(self.case.build_vectors(encoder)["added"], 0)
        self.assertEqual(len(encoder.calls), before)

    def test_real_cosine_arithmetic_and_reciprocal_rank_fusion_with_fixture_vectors(
        self,
    ):
        encoder = FixtureEncoder(
            {
                "glint": [2, 0],
                "glint sticker": [-9, 0],
                "bead": [0.01, 0],
                "prism": [300, 400],
            }
        )
        self.case.ingest(
            "Optics",
            [record("A", ("a", "glint sticker"), ("b", "bead"), ("c", "prism"))],
            encoder=encoder,
        )
        dense = self.case.search("glint", mode="semantic", encoder=encoder)
        self.assertEqual(dense["mode"], "semantic")
        self.assertEqual(
            [r["text"] for r in dense["results"]], ["bead", "prism", "glint sticker"]
        )
        for hit, expected in zip(dense["results"], [1.0, 0.6, -1.0]):
            self.assertAlmostEqual(hit["score"], expected, places=6)
        hybrid = self.case.search("glint", mode="hybrid", encoder=encoder, limit=2)
        self.assertEqual(hybrid["effective_mode"], "hybrid")
        self.assertEqual(
            [r["text"] for r in hybrid["results"]], ["glint sticker", "bead"]
        )
        self.assertAlmostEqual(hybrid["results"][0]["score"], 1 / 61 + 1 / 63)
        self.assertEqual(encoder.calls[-2:], [["glint"], ["glint"]])

    def test_many_passages_per_document_reorder_and_only_missing_vector_calls(self):
        pairs = [(f"ridge {i}", f"groove {i}") for i in range(79)]
        encoder = FixtureEncoder()
        self.case.ingest("Clay", [record("cylinder", *pairs)], encoder=encoder)
        self.assertEqual([len(call) for call in encoder.calls], [32, 32, 15])
        before = {
            r["text"]: r["passage_id"]
            for r in self.case.literal("groove", limit=100)["results"]
        }
        revised = [*reversed(pairs[1:]), ("notch", "groove X")]
        self.case.ingest("Clay", [record("cylinder", *revised)], encoder=encoder)
        self.assertEqual(encoder.calls[3:], [["groove X"]])
        self.assertIsNone(self.case.read(before["groove 0"]))
        self.assertEqual(self.open_passage(before["groove 78"])["position"], 0)

    def test_invalid_encoder_cardinality_cannot_commit_a_replacement(self):
        class DiscardingEncoder(FixtureEncoder):
            def encode(self, texts):
                texts.clear()
                return []

        original = record("coil", ("ring", "blue spiral"))
        self.case.ingest("Wheel", [original], encoder=FixtureEncoder())
        before = self.case.status()
        with self.assertRaises(ValueError):
            self.case.ingest(
                "Wheel",
                [record("coil", ("ring", "orange spiral"))],
                encoder=DiscardingEncoder(),
            )
        self.assertEqual(self.case.status(), before)
        self.assertEqual(self.case.literal("blue spiral")["matched_passages"], 1)
        self.assertFalse(self.case.search("orange")["results"])

    def test_unavailable_partial_and_mismatched_semantics_never_masquerade_as_success(
        self,
    ):
        self.case.ingest("Bell", [record("brass", ("tag", "clapper"))])
        enc = FixtureEncoder()
        for candidate in (None, enc):
            res = self.case.search("clapper", mode="semantic", encoder=candidate)
            self.assertEqual(
                (res["effective_mode"], res["results"]), ("unavailable", [])
            )
            self.assertTrue(res["cautions"])
        self.assertFalse(enc.calls)
        self.assertEqual(
            self.case.ingest(
                "Bell", [record("brass", ("tag", "clapper"))], encoder=enc
            )["unchanged"],
            1,
        )
        wrong = FixtureEncoder(identity="different-fictional-grid")
        fallback = self.case.search("clapper", mode="hybrid", encoder=wrong)
        self.assertEqual(
            (fallback["requested_mode"], fallback["effective_mode"]),
            ("hybrid", "keyword"),
        )
        self.assertTrue(fallback["cautions"])
        self.assertEqual(fallback["results"][0]["text"], "clapper")
        self.assertFalse(wrong.calls)
        with self.assertRaises(ValueError):
            self.case.build_vectors(wrong)
        with self.assertRaises(ValueError):
            self.case.ingest("New", [record("x", ("t", "new body"))], encoder=wrong)
        for invalid in ([1], [0, 0], [float("nan"), 1], [float("inf"), 1]):
            broken = FixtureEncoder({"clapper": invalid})
            res = self.case.search("clapper", mode="semantic", encoder=broken)
            self.assertEqual((res["mode"], res["results"]), ("unavailable", []))
            self.assertTrue(res["cautions"])
        self.assertEqual(self.case.status()["documents"], 1)
        scoped = self.case.search(
            "clapper", mode="semantic", production="Other", encoder=enc
        )
        self.assertFalse(scoped["results"])
        self.assertNotEqual(scoped["effective_mode"], "semantic")

    def test_literal_counts_are_not_occurrences_or_source_coverage(self):
        self.case.ingest(
            "Still",
            [
                record("a", ("a", "50%_ felt; 50%_ felt."), ("b", "50%_ felt.")),
                record("b", ("a", "50xx felt; purple"), ("b", "rail")),
                record("opaque"),
            ],
        )
        self.case.ingest("Move", [record("c", ("x", "50%_ felt"))])
        result = self.case.literal("50%_ felt", production="Still", limit=1)
        self.assertEqual(result["scope"], "indexed passages")
        self.assertEqual(
            (
                result["scanned_passages"],
                result["matched_passages"],
                result["returned"],
            ),
            (4, 2, 1),
        )
        self.assertTrue(result["scan_complete"])
        self.assertFalse(result["complete"])
        second = self.case.literal(
            "50%_ felt", production="Still", limit=1, offset=result["next_offset"]
        )
        self.assertIsNone(second["next_offset"])
        self.assertFalse(second["complete"])  # Last page is not the whole set either.
        self.assertNotEqual(
            second["results"][0]["passage_id"], result["results"][0]["passage_id"]
        )
        self.assertTrue(
            self.case.literal("50%_ felt", production="Still", limit=2)["complete"]
        )
        for phrase in ("purple rail", "50%_ FELT"):
            miss = self.case.literal(phrase, production="Still")
            self.assertTrue(miss["complete"])
            self.assertEqual(miss["matched_passages"], 0)

    def test_bates_is_exact_or_same_prefix_and_fixed_digit_width(self):
        self.case.ingest(
            "Loom",
            [
                record(
                    "range",
                    ("cover", "striped card"),
                    bates_start="FAB009",
                    bates_end="FAB015",
                ),
                record("opaque", bates_start="fabric:sun"),
                record("cross prefix", bates_start="N02", bates_end="P07"),
            ],
        )
        self.case.ingest("Crate", [record("range", bates_start="FAB011")])
        both = self.case.bates("FAB011")["results"]
        self.assertEqual({r["production"] for r in both}, {"Loom", "Crate"})
        self.assertFalse(self.case.bates("FAB011", limit=1)["complete"])
        self.assertEqual(
            self.case.bates("FAB011", production="Loom")["results"][0]["match"], "range"
        )
        self.assertEqual(self.case.bates("fabric:sun")["results"][0]["title"], "opaque")
        for bad in ("FAB11", "FAB0011", "fab011", "FAB016", "O04", " fabric:sun"):
            self.assertFalse(self.case.bates(bad)["results"], bad)

    def test_fts_is_plain_terms_not_user_sql_or_fts_syntax(self):
        self.case.ingest(
            "Odd'box",
            [
                record(
                    "a",
                    ("line", 'An amber "tassel".'),
                    ("next", "moss"),
                    ("end", "Die Straße"),
                )
            ],
        )
        self.assertEqual(self.case.search("Straße")["results"][0]["text"], "Die Straße")
        for query in ('"amber', "amber NOT supplied", "tassel*) OR (", "amber:"):
            self.assertEqual(
                [r["text"] for r in self.case.search(query)["results"]],
                ['An amber "tassel".'],
            )
        self.assertFalse(self.case.search("* : - ( ^")["results"])
        self.assertFalse(
            self.case.search("amber", production="Odd'box' OR 1=1 --")["results"]
        )
        self.assertIsNone(self.case.read("' OR 1=1 --"))
        for bad in (0, -1, True, 1.5, 999999):
            with self.assertRaises(ValueError):
                self.case.search(
                    "amber", limit=cast(int, bad)
                )  # Exercise invalid caller types.
        with self.assertRaises(ValueError):
            self.case.search("amber", mode="surprise")
        with self.assertRaises(ValueError):
            self.case.literal("")
        with self.assertRaises(ValueError):
            self.case.search("r" * 4097)
        with self.assertRaises(ValueError):
            self.case.search(" ".join(f"r{i}" for i in range(65)))

    def test_private_paths_readonly_and_visible_committed_changes(self):
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.case.db_path.stat().st_mode), 0o600)
        missing = self.root / "not there" / "db"
        with self.assertRaises(FileNotFoundError):
            CaseIndex(missing, readonly=True)
        self.assertFalse(missing.parent.exists())
        odd_file = self.root / "band?#.sqlite3"
        with (
            CaseIndex(odd_file) as writer,
            CaseIndex(odd_file, readonly=True) as reader,
        ):
            self.assertEqual(reader.status()["documents"], 0)
            writer.ingest("Spool", [record("a", ("p", "teal"))])
            self.assertEqual(reader.search("teal")["results"][0]["production"], "Spool")
            with self.assertRaises(PermissionError):
                reader.ingest("Spool", [])
            with self.assertRaises(PermissionError):
                reader.build_vectors(FixtureEncoder())
            # Even without the public API guard and the connection's extra
            # query_only flag, the underlying SQLite URI cannot write.
            reader._db.execute("PRAGMA query_only=OFF")
            with self.assertRaises(sqlite3.OperationalError):
                reader._db.execute(
                    "UPDATE documents SET title='fictional changed value'"
                )
            self.assertEqual(writer.search("teal")["results"][0]["title"], "a")
        self.assertEqual(list(odd_file.parent.glob(odd_file.name + "-*")), [])

    def test_opening_a_reader_preserves_the_batch_writer_lock(self):
        # A separate process measures SQLite's OS-level reservation, not just
        # its in-process connection bookkeeping. The probe never writes data.
        reservation = """import sqlite3, sys
db = sqlite3.connect(sys.argv[1], uri=True, timeout=0, isolation_level=None)
try:
    db.execute('BEGIN IMMEDIATE')
except sqlite3.OperationalError as error:
    if 'locked' not in str(error):
        raise
    print('reserved')
else:
    db.rollback()
    print('available')
finally:
    db.close()
"""

        def delivery():
            yield record("one", ("tag", "celadon"))
            with CaseIndex(self.path, readonly=True) as reader:
                self.assertEqual(reader.status()["documents"], 0)
            probe = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    reservation,
                    self.case.db_path.as_uri() + "?mode=rw",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(probe.stdout.strip(), "reserved")
            yield record("two", ("tag", "cinnabar"))

        self.assertEqual(self.case.ingest("Glaze", delivery())["inserted"], 2)

    def test_foreign_databases_and_preexisting_empty_files_are_never_adopted(self):
        foreign = self.root / "unrelated.db"
        with sqlite3.connect(foreign) as db:
            db.execute("CREATE TABLE marbles (color TEXT)")
            db.execute("INSERT INTO marbles VALUES ('yellow')")
        db.close()
        empty = self.root / "empty.db"
        empty.touch()
        for p in (foreign, empty):
            snapshot = (p.read_bytes(), p.stat().st_mtime_ns)
            for readonly in (True, False):
                with self.assertRaises(ValueError):
                    CaseIndex(p, readonly=readonly)
                self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), snapshot)
                self.assertEqual(list(self.root.glob(p.name + "-*")), [])

    def test_missing_main_with_companion_or_redirect_is_not_adopted(self):
        missing = self.root / "marble.db"
        companion = missing.with_suffix(".db-journal")
        companion.write_bytes(b"invented remnant")
        with self.assertRaises(ValueError):
            CaseIndex(missing)
        self.assertFalse(missing.exists())
        self.assertEqual(companion.read_bytes(), b"invented remnant")
        alias = self.root / "alias.db"
        alias.symlink_to(self.case.db_path)
        for readonly in (True, False):
            with self.assertRaises(ValueError):
                CaseIndex(alias, readonly=readonly)

    def test_readonly_reopen_in_directory_without_write_permission(self):
        path = self.root / "ribbon"
        with CaseIndex(path) as writer:
            writer.ingest("Reel", [record("label", ("side", "pomegranate"))])
            db_path = writer.db_path
        db_path.chmod(0o400)
        path.chmod(0o500)
        try:
            with CaseIndex(path, readonly=True) as reader:
                self.assertEqual(reader.literal("pomegranate")["matched_passages"], 1)
            self.assertEqual(list(path.iterdir()), [db_path])
        finally:
            path.chmod(0o700)
            db_path.chmod(0o600)

    def test_wal_policy_is_refused_without_creating_read_sidecars(self):
        path = self.root / "yarrow.sqlite3"
        with CaseIndex(path) as case:
            case.ingest("Pile", [record("slip", ("edge", "blue cord"))])
        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        finally:
            db.close()
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        for readonly in (True, False):
            with self.assertRaisesRegex(ValueError, "WAL"):
                CaseIndex(path, readonly=readonly)
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
            self.assertEqual(list(self.root.glob(path.name + "-*")), [])

    def test_read_context_window_and_document_pagination(self):
        doc_a = record(
            "report-a",
            *[(f"p{i}", f"Statement line {i}.") for i in range(5)],
            title="Report A",
            custodian="Desk 1",
        )
        doc_b = record(
            "report-b",
            ("p0", "Separate file opening."),
            ("p1", "Separate file closing."),
            title="Report B",
            custodian="Desk 2",
        )
        self.case.ingest("Prod1", [doc_a, doc_b])
        mid = self.case.literal("Statement line 2.")["results"][0]
        did_a = mid["document_id"]
        opened = self.case.read(mid["passage_id"], before=2, after=2)
        assert opened is not None
        self.assertEqual(
            [p["position"] for p in opened["before"]],
            [0, 1],
        )
        self.assertEqual(
            [p["position"] for p in opened["after"]],
            [3, 4],
        )
        first = self.case.read(opened["before"][0]["passage_id"], before=3, after=1)
        assert first is not None
        self.assertEqual(first["before"], [])
        self.assertEqual([p["position"] for p in first["after"]], [1])

        page1 = self.case.document(did_a, start=0, limit=2)
        assert page1 is not None
        self.assertEqual((page1["total_passages"], page1["returned"], page1["next_start"], page1["complete"]), (5, 2, 2, False))
        page2 = self.case.document(did_a, start=page1["next_start"], limit=2)
        assert page2 is not None
        self.assertEqual((page2["returned"], page2["next_start"]), (2, 4))
        page3 = self.case.document(did_a, start=page2["next_start"], limit=2)
        assert page3 is not None
        self.assertIsNone(page3["next_start"])
        self.assertEqual([p["position"] for p in page3["passages"]], [4])
        self.assertIsNone(self.case.document("d_missing"))

    def test_documents_filtering_and_pagination(self):
        self.case.ingest(
            "Alpha",
            [
                record("k1", ("l1", "Body one."), title="Dispatch Log Alpha", custodian="Reed"),
                record("k2", title="Bodycam Video", status="unsupported", custodian="Vance", metadata={"format": "mp4"}),
            ],
        )
        self.case.ingest(
            "Beta",
            [
                record("k3", ("l1", "Body three."), title="Dispatch Summary Beta", custodian="Reed"),
            ],
        )
        all_docs = self.case.documents(limit=2, offset=0)
        self.assertEqual((all_docs["total_documents"], all_docs["returned"], all_docs["next_offset"], all_docs["complete"]), (3, 2, 2, False))
        page2 = self.case.documents(limit=2, offset=all_docs["next_offset"])
        self.assertIsNone(page2["next_offset"])
        self.assertEqual(page2["returned"], 1)

        by_title = self.case.documents(title_contains="DISPATCH", custodian="Reed")
        self.assertEqual(by_title["total_documents"], 2)
        self.assertEqual({r["production"] for r in by_title["results"]}, {"Alpha", "Beta"})

        unsup = self.case.documents(status="unsupported", production="Alpha")
        self.assertEqual(unsup["total_documents"], 1)
        self.assertIsNone(unsup["results"][0]["first_passage_id"])

    def test_case_insensitive_literal_with_unicode_and_filters(self):
        self.case.ingest(
            "P1",
            [
                record("a", ("p1", "Die Straße near MIRANDA Gate."), ("p2", "Rosé ticket."), custodian="Vance"),
                record("b", ("p1", "Miranda note in another file."), custodian="Reed"),
            ],
        )
        self.assertEqual(self.case.literal("miranda", case_sensitive=True)["matched_passages"], 0)
        ci = self.case.literal("miranda", case_sensitive=False)
        self.assertFalse(ci["case_sensitive"])
        self.assertEqual(ci["matched_passages"], 2)
        self.assertEqual(self.case.literal("STRASSE", case_sensitive=False)["matched_passages"], 1)
        self.assertEqual(self.case.literal("rosé", case_sensitive=False)["matched_passages"], 1)
        scoped = self.case.literal("miranda", case_sensitive=False, custodian="Vance")
        self.assertEqual(scoped["matched_passages"], 1)
        did = scoped["results"][0]["document_id"]
        self.assertEqual(self.case.search("ticket", document_id=did)["results"][0]["text"], "Rosé ticket.")
        self.assertEqual(self.case.search("ticket", custodian="Reed")["results"], [])

    def test_status_by_production_and_coverage_gaps(self):
        enc = FixtureEncoder()
        self.case.ingest(
            "P1",
            [
                record("d1", ("p1", "Plain statement.")),
                record("d2", ("page 1", "Typed cover."), status="partial", metadata={"pages_without_native_text": 3}),
                record("d3", title="clip.mp4", status="unsupported", metadata={"format": "mp4"}),
            ],
        )
        self.case.ingest("P2", [record("d4", ("p1", "Embedded note."))], encoder=enc)
        st = self.case.status()
        self.assertEqual(st["by_production"]["P1"]["documents"], 3)
        self.assertEqual(st["by_production"]["P1"]["passages"], 2)
        self.assertEqual(st["by_production"]["P1"]["embedded_passages"], 0)
        self.assertEqual(st["by_production"]["P2"]["embedded_passages"], 1)
        self.assertEqual(
            st["coverage_gaps"],
            {"pdfs_with_unextracted_pages": 1, "unsupported_by_format": {"mp4": 1}},
        )

    def test_checkpointed_build_vectors_resumes_and_reports_progress(self):
        docs = [record(f"doc-{i}", ("p1", f"item {i}")) for i in range(70)]
        self.case.ingest("Batch", docs)
        failing = FixtureEncoder({"item 68": [1, 2, 3]})
        with self.assertRaises(ValueError):
            self.case.build_vectors(failing, checkpoint_batches=1)
        # First two batches (64 vectors) survived the third-batch failure.
        self.assertEqual(self.case.status()["vectors"], 64)
        progress = []
        good = FixtureEncoder()
        res = self.case.build_vectors(
            good,
            checkpoint_batches=1,
            on_progress=lambda done, total: progress.append((done, total)),
        )
        self.assertEqual(res["added"], 6)
        self.assertEqual(res["embedded_passages"], 70)
        self.assertEqual(res["missing_passages"], 0)
        self.assertEqual(progress, [(6, 6)])


if __name__ == "__main__":
    unittest.main()

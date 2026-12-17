"""Checkpoint work and correctness using fictional rows and a test encoder."""

import tempfile
import unittest
from pathlib import Path

from discovery_weave.store import ENCODE_BATCH_SIZE, CaseIndex, VectorError


class Encoder:
    identity = "fixture-grid"

    def encode(self, texts):
        return [[3.0, 4.0] for _ in texts]


def record(key, count, label="marble") -> dict:
    return {
        "key": key,
        "title": key,
        "status": "text",
        "passages": [
            {"locator": f"row {i}", "text": f"{label} {i}"} for i in range(count)
        ],
    }


class CheckpointScanTest(unittest.TestCase):
    def test_committing_each_batch_avoids_rescanning_the_completed_prefix(self):
        # Count SQLite VM work independent of disk speed. Quadrupling the
        # input should take roughly four times the work, not sixteen.
        def work(batches):
            count = batches * ENCODE_BATCH_SIZE
            ticks = 0

            def tick():
                nonlocal ticks
                ticks += 1
                return 0

            with tempfile.TemporaryDirectory() as root, CaseIndex(Path(root)) as case:
                case.ingest("Toy", [record("tray", count)])
                case._db.set_progress_handler(tick, 100)
                result = case.build_vectors(Encoder(), checkpoint_batches=1)
                self.assertEqual(result["added"], count)
                self.assertEqual(result["missing_passages"], 0)
                return ticks

        self.assertLess(work(64), 6 * work(16))

    def test_sparse_backfill_skips_existing_vectors_and_blank_passages(self):
        size = ENCODE_BATCH_SIZE
        with tempfile.TemporaryDirectory() as root, CaseIndex(Path(root)) as case:
            for i in range(5):
                doc = record(str(i), size + 1)
                doc["passages"].append({"locator": "blank", "text": " "})
                case.ingest("Toy", [doc], encoder=Encoder() if i % 2 else None)
            progress = []
            result = case.build_vectors(
                Encoder(),
                checkpoint_batches=2,
                on_progress=lambda done, total: progress.append((done, total)),
            )
            missing = 3 * (size + 1)
            self.assertEqual(progress, [(2 * size, missing), (missing, missing)])
            self.assertEqual(result["added"], missing)
            self.assertEqual(result["embedded_passages"], 5 * (size + 1))
            self.assertEqual(result["missing_passages"], 0)

    def test_correction_between_commits_can_reuse_earlier_row_ids(self):
        size = ENCODE_BATCH_SIZE
        with tempfile.TemporaryDirectory() as root, CaseIndex(Path(root)) as case:
            case.ingest("Toy", [record("tray", size + 1)])

            def correct(done, total):
                if done == size:
                    with CaseIndex(Path(root)) as other:
                        other.ingest("Toy", [record("tray", 3, "button")])

            result = case.build_vectors(
                Encoder(), checkpoint_batches=1, on_progress=correct
            )
            self.assertEqual(result["embedded_passages"], 3)
            self.assertEqual(result["missing_passages"], 0)

    def test_repeated_corrections_report_incomplete_coverage(self):
        with tempfile.TemporaryDirectory() as root, CaseIndex(Path(root)) as case:
            case.ingest("Toy", [record("tray", 1)])

            def correct(done, total):
                if done <= 2:
                    case.ingest("Toy", [record("tray", 1, f"revision {done}")])

            with self.assertRaisesRegex(VectorError, "Incomplete vector coverage"):
                case.build_vectors(Encoder(), checkpoint_batches=1, on_progress=correct)
            result = case.build_vectors(Encoder(), checkpoint_batches=1)
            self.assertEqual(result["added"], 1)
            self.assertEqual(result["missing_passages"], 0)

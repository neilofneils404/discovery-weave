"""Fictional coverage reports crossing status and page boundaries."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from discovery_weave import cli
from discovery_weave.store import CaseIndex


class GapPagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.case = Path(temp.name)

    def populate(self, statuses):
        with CaseIndex(self.case / "case.sqlite3") as index:
            index.ingest(
                "DEMO",
                (
                    {
                        "key": f"entry-{i:03}",
                        "title": f"Sample {i:03}",
                        "status": status,
                        "passages": [],
                        "metadata": {"source": "private-fixture-field"},
                    }
                    for i, status in enumerate(statuses)
                ),
            )

    def report(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = cli.main(["report", "--case", str(self.case), *args])
        self.assertEqual(rc, 0)
        self.assertNotIn("private-fixture-field", output.getvalue())
        return output.getvalue()

    def test_every_gap_once_across_status_boundaries(self):
        statuses = (
            ["partial"] * 49
            + ["metadata_only"] * 4
            + ["unsupported"] * 50
            + ["held", "failed", "headers_only"]
        )
        self.populate(["text", *reversed(statuses)])
        first = json.loads(self.report("--list-gaps", "--json"))
        self.assertEqual(
            first["gap_page"],
            {
                "offset": 0,
                "total": 106,
                "returned": 50,
                "next_offset": 50,
                "complete": False,
            },
        )
        second = json.loads(self.report("--list-gaps", "--json", "--offset", "50"))
        self.assertEqual(second["gap_page"]["next_offset"], 100)
        third = json.loads(self.report("--list-gaps", "--json", "--offset", "100"))
        self.assertIsNone(third["gap_page"]["next_offset"])
        self.assertFalse(third["gap_page"]["complete"])
        self.assertEqual(third["gap_page"]["returned"], 6)
        gaps = first["gaps"] + second["gaps"] + third["gaps"]
        self.assertEqual([g["status"] for g in gaps], statuses)
        self.assertEqual(len({g["document_id"] for g in gaps}), 106)
        text = self.report("--list-gaps")
        self.assertIn("1-50 of 106", text)
        self.assertIn("--offset 50", text)
        last = self.report("--list-gaps", "--offset", "100")
        self.assertIn("101-106 of 106", last)
        self.assertNotIn("--offset", last)

    def test_exact_page_no_false_continuation_or_implicit_list(self):
        self.populate(["held"] * 50)
        self.assertEqual(set(json.loads(self.report("--json"))), {"status"})
        self.assertNotIn("Sample", self.report())
        page = json.loads(self.report("--list-gaps", "--json"))["gap_page"]
        self.assertTrue(page["complete"])
        self.assertIsNone(page["next_offset"])
        self.assertNotIn("--offset", self.report("--list-gaps"))
        self.assertIn("0 of 50", self.report("--list-gaps", "--offset", "50"))

    def test_no_gaps_and_invalid_offsets(self):
        self.populate(["text"])
        report = json.loads(self.report("--list-gaps", "--json"))
        self.assertEqual(report["gaps"], [])
        self.assertTrue(report["gap_page"]["complete"])
        self.assertIsNone(report["gap_page"]["next_offset"])
        for args in (["--offset", "0"], ["--list-gaps", "--offset", "-1"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()) as err:
                rc = cli.main(["report", "--case", str(self.case), *args])
                self.assertEqual(rc, 2)
                self.assertNotIn(str(self.case), err.getvalue())

    def test_changed_status_count_refuses_stale_page(self):
        self.populate(["held"])
        original = CaseIndex.status

        def status_then_correction(reader):
            snapshot = original(reader)
            self.populate(["text"])
            return snapshot

        output, error = io.StringIO(), io.StringIO()
        with patch.object(CaseIndex, "status", status_then_correction):
            with redirect_stdout(output), redirect_stderr(error):
                rc = cli.main(["report", "--case", str(self.case), "--list-gaps"])
        self.assertEqual(rc, 2)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(
            json.loads(error.getvalue())["error"], "gap_counts_changed_repeat_report"
        )

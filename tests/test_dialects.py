"""Fictional regression tests for vendor intake dialects and CLI integration."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from discovery_weave import cli
from discovery_weave.dialects import (
    MAX_DIALECT_BYTES,
    DialectError,
    LoadDialect,
    dialect_template,
    get_dialect,
    load_dialect_file,
    resolve_dialect,
)
from discovery_weave.intake import IntakeError, iter_documents
from discovery_weave.store import CaseIndex


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    _write_bytes(path, text.encode(encoding))


def _lantern_dialect_dict(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "name": "lantern-archive",
        "dat_files": ["MANIFEST/records.psv"],
        "dat_extensions": [],
        "dat_delimiter": "|",
        "dat_quote": '"',
        "inline_newline": "¶",
        "dat_encoding": "cp1252",
        "text_encoding": "utf-8",
        "inherit_default_fields": False,
        "fields": {
            "doc_id": ["RECORD_ID"],
            "bates_start": ["FIRST_BATES"],
            "bates_end": ["LAST_BATES"],
            "title": ["DOC_SUBJECT"],
            "custodian": ["OWNER_NAME"],
            "path": ["OCR_LINK"],
            "native": ["NATIVE_LINK"],
            "parent": ["PARENT_RECORD"],
            "family_start": ["FAMILY_FIRST"],
            "family_end": ["FAMILY_LAST"],
        },
        "ambiguous_text_headers": ["TEXT_COL"],
        "page_format": "delimited",
        "page_files": ["MANIFEST/pages.map"],
        "page_extensions": [],
        "page_delimiter": "|",
        "page_quote": '"',
        "page_has_header": True,
        "page_fields": {
            "doc_id": ["RECORD_ID"],
            "page_id": ["PAGE_ID"],
            "image": ["IMAGE_LINK"],
            "marker": ["BREAK"],
            "page_count": ["PAGE_COUNT"],
        },
        "strip_path_prefixes": ["E:\\LANTERN_EXPORT\\", "VOL1"],
        "text_roots": ["TEXT"],
        "native_roots": ["NATIVES"],
        "image_roots": ["IMAGES"],
    }
    data.update(overrides)
    return data


def _build_lantern_delivery(
    root: Path, *, mode: str = "path", use_ocr_link: bool = False
) -> None:
    text_col = "OCR_LINK" if use_ocr_link else "TEXT_COL"

    def _row(*cols: str) -> str:
        return "|".join(cols)

    if mode == "inline":
        row1_text = "Inline warehouse ledger \u201cNorthwind\u201d¶Paragraph two for R-0001."
        row2_text = "Dock receipt body R-0002¶Second line ¶ check."
        row3_text = "Row 3 inline"
        row4_text = "Row 4 inline"
        row5_text = "Row 5 inline"
        row6_text = "Conflict A body."
    else:
        row1_text = "E:\\LANTERN_EXPORT\\r0001.txt"
        row2_text = "VOL1\\r0002.txt"
        row3_text = "C:\\WINDOWS\\win.ini"
        row4_text = "E:\\LANTERN_EXPORT\\..\\secret.txt"
        row5_text = "VOL10\\prefix_trap.txt"
        row6_text = "E:\\LANTERN_EXPORT\\r0006.txt"

    rows = [
        _row(
            "RECORD_ID",
            "FIRST_BATES",
            "LAST_BATES",
            "DOC_SUBJECT",
            "OWNER_NAME",
            text_col,
            "NATIVE_LINK",
            "PARENT_RECORD",
            "FAMILY_FIRST",
            "FAMILY_LAST",
        ),
        # Valid scoped paths via strip_path_prefixes + extra_roots; cp1252 £/smart quotes; complete page map
        _row(
            "R-0001",
            "LNT-0001",
            "LNT-0002",
            "Warehouse Ledger \u201cNorthwind\u201d",
            "M. Alvarez",
            row1_text,
            "E:\\LANTERN_EXPORT\\ledger.xlsx",
            "",
            "LNT-0001",
            "LNT-0003",
        ),
        # Partial due to missing 1 of 2 images and missing native
        _row(
            "R-0002",
            "LNT-0003",
            "LNT-0004",
            "Dock Receipt",
            "M. Alvarez",
            row2_text,
            "missing_native.bin",
            "R-0001",
            "LNT-0001",
            "LNT-0004",
        ),
        # Unstripped Windows drive path held cleanly
        _row(
            "R-0003",
            "LNT-0005",
            "LNT-0005",
            "External Drive Ref",
            "J. Sato",
            row3_text,
            "",
            "",
            "",
            "",
        ),
        # Traversal after prefix stripping held cleanly
        _row(
            "R-0004",
            "LNT-0006",
            "LNT-0006",
            "Traversal Attempt",
            "J. Sato",
            row4_text,
            "",
            "",
            "",
            "",
        ),
        # VOL1 must NOT strip VOL10/prefix_trap.txt (missing -> held)
        _row(
            "R-0005",
            "LNT-0007",
            "LNT-0007",
            "Prefix Boundary Check",
            "J. Sato",
            row5_text,
            "",
            "",
            "",
            "",
        ),
        # Conflicting page boundary against R-0007 (overlap on LNT-0008)
        _row(
            "R-0006",
            "LNT-0008",
            "LNT-0009",
            "Boundary Conflict A",
            "J. Sato",
            row6_text,
            "",
            "",
            "",
            "",
        ),
        _row(
            "R-0007",
            "LNT-0008",
            "LNT-0010",
            "Boundary Conflict B",
            "J. Sato",
            "",
            "",
            "",
            "",
            "",
        ),
    ]
    _write_text(
        root / "MANIFEST" / "records.psv",
        "\n".join(rows) + "\n",
        encoding="cp1252",
    )

    page_rows = [
        "RECORD_ID|PAGE_ID|IMAGE_LINK|BREAK|PAGE_COUNT",
        "R-0001|LNT-0001|E:\\LANTERN_EXPORT\\LNT-0001.tif|Y|2",
        "R-0001|LNT-0002|E:\\LANTERN_EXPORT\\LNT-0002.tif||",
        "R-0002|LNT-0003|LNT-0003.tif|Y|2",
        "R-0002|LNT-0004|missing_image.tif||",
        "R-0006|LNT-0008|LNT-0001.tif|Y|2",
        "R-0006|LNT-0009|LNT-0002.tif||",
    ]
    _write_text(root / "MANIFEST" / "pages.map", "\n".join(page_rows) + "\n")

    _write_text(
        root / "TEXT" / "r0001.txt",
        "Sidecar ledger paragraph one: Northwind freight £420.\n\nSecond paragraph.",
    )
    _write_text(root / "TEXT" / "r0002.txt", "Sidecar dock receipt text for R-0002.")
    _write_text(root / "TEXT" / "r0006.txt", "Sidecar conflict doc text.")
    _write_text(root / "TEXT" / "0" / "prefix_trap.txt", "Should not be found via VOL1.")
    _write_bytes(root / "NATIVES" / "ledger.xlsx", b"XLSX_PLACEHOLDER")
    _write_bytes(root / "IMAGES" / "LNT-0001.tif", b"II*\x00")
    _write_bytes(root / "IMAGES" / "LNT-0002.tif", b"II*\x00")
    _write_bytes(root / "IMAGES" / "LNT-0003.tif", b"II*\x00")
    _write_text(root / "EVIDENCE" / "calls.csv", "caller,callee\n555-0100,555-0199\n")
    _write_text(root / "secret.txt", "never resolve via .. traversal")


class DialectIntakeTest(unittest.TestCase):
    def test_custom_lantern_dialect_path_inline_and_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            delivery = base / "lantern_drop"
            _build_lantern_delivery(delivery, mode="path")
            dialect_path = base / "lantern.json"
            dialect_path.write_text(
                json.dumps(_lantern_dialect_dict()), encoding="utf-8"
            )
            dialect = load_dialect_file(dialect_path)

            # Ambiguous TEXT_COL without text_mode is refused
            with self.assertRaises(IntakeError):
                list(iter_documents(delivery, "P1", dialect=dialect))

            # Explicit path mode
            docs = list(
                iter_documents(delivery, "P1", text_mode="path", dialect=dialect)
            )
            by_key = {d["key"]: d for d in docs}
            # Control files excluded from physical, while EVIDENCE/calls.csv stays indexed
            self.assertIn("file:EVIDENCE/calls.csv", by_key)
            self.assertNotIn("file:MANIFEST/records.psv", by_key)
            self.assertNotIn("file:MANIFEST/pages.map", by_key)

            r1 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0001")
            self.assertEqual(r1["status"], "text")
            self.assertEqual(r1["metadata"]["dialect"], "lantern-archive")
            self.assertEqual(r1["metadata"]["text_source"], "TEXT/r0001.txt")
            self.assertEqual(r1["metadata"]["native_source"], "NATIVES/ledger.xlsx")
            self.assertEqual(r1["metadata"]["opt_pages"], ["LNT-0001", "LNT-0002"])
            self.assertIn("\u201cNorthwind\u201d", r1["title"])
            self.assertIn("£420", r1["passages"][0]["text"])

            r2 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0002")
            self.assertEqual(r2["status"], "partial")
            self.assertEqual(r2["metadata"]["opt_missing_images"], 1)
            self.assertTrue(r2["metadata"]["native_missing"])

            r3 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0003")
            self.assertEqual(r3["status"], "held")
            self.assertEqual(r3["metadata"]["reason"], "unavailable_text_reference")

            r4 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0004")
            self.assertEqual(r4["status"], "held")
            self.assertEqual(r4["metadata"]["reason"], "unavailable_text_reference")

            r5 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0005")
            self.assertEqual(r5["status"], "held")
            self.assertEqual(r5["metadata"]["reason"], "unavailable_text_reference")

            r6 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0006")
            self.assertEqual(r6["status"], "partial")
            self.assertTrue(r6["metadata"]["opt_unresolved"])

            r7 = next(d for d in docs if d["metadata"].get("doc_id") == "R-0007")
            self.assertEqual(r7["status"], "held")
            self.assertTrue(r7["metadata"]["opt_unresolved"])

            # Custom OCR_LINK path header works without --text-mode
            ocr_delivery = base / "lantern_ocr_drop"
            _build_lantern_delivery(ocr_delivery, mode="path", use_ocr_link=True)
            ocr_docs = list(iter_documents(ocr_delivery, "P1_OCR", dialect=dialect))
            ocr_r1 = next(d for d in ocr_docs if d["metadata"].get("doc_id") == "R-0001")
            self.assertEqual(ocr_r1["status"], "text")
            self.assertEqual(ocr_r1["metadata"]["text_source"], "TEXT/r0001.txt")

            # Inline mode tests custom ¶ inline newline & non-mangling of identifiers
            inline_delivery = base / "lantern_inline_drop"
            _build_lantern_delivery(inline_delivery, mode="inline")
            inline_docs = list(
                iter_documents(inline_delivery, "P2", text_mode="inline", dialect=dialect)
            )
            r1_in = next(
                d for d in inline_docs if d["metadata"].get("doc_id") == "R-0001"
            )
            self.assertEqual(r1_in["status"], "text")
            self.assertEqual(r1_in["metadata"]["text_role"], "inline")
            full_inline = "\n".join(p["text"] for p in r1_in["passages"])
            self.assertIn("Paragraph two for R-0001.", full_inline)
            self.assertEqual(r1_in["metadata"]["doc_id"], "R-0001")

    def test_delimited_pages_group_by_doc_id_and_reject_interleaved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            delivery = base / "drop"
            _write_text(
                delivery / "MANIFEST" / "records.psv",
                "RECORD_ID|FIRST_BATES|LAST_BATES|OCR_LINK\n"
                "D1|B001|B002|d1.txt\n",
            )
            _write_text(delivery / "TEXT" / "d1.txt", "Body for D1")
            _write_bytes(delivery / "IMAGES" / "p1.tif", b"II*\x00")
            _write_bytes(delivery / "IMAGES" / "p2.tif", b"II*\x00")
            _write_text(
                delivery / "MANIFEST" / "pages.map",
                "RECORD_ID|PAGE_ID|IMAGE_LINK\n"
                "D1|B001|p1.tif\n"
                "D1|B002|p2.tif\n",
            )
            dialect_path = base / "docgroup.json"
            dialect_path.write_text(
                json.dumps(_lantern_dialect_dict(dat_encoding="utf-8")),
                encoding="utf-8",
            )
            dialect = load_dialect_file(dialect_path)
            docs = list(
                iter_documents(delivery, "P1", text_mode="path", dialect=dialect)
            )
            d1 = next(d for d in docs if d["metadata"].get("doc_id") == "D1")
            self.assertEqual(d1["status"], "text")
            self.assertEqual(d1["metadata"]["opt_pages"], ["B001", "B002"])

            # Non-contiguous doc_id blocks abort cleanly
            _write_text(
                delivery / "MANIFEST" / "pages.map",
                "RECORD_ID|PAGE_ID|IMAGE_LINK\n"
                "D1|B001|p1.tif\n"
                "D2|B003|p2.tif\n"
                "D1|B002|p1.tif\n",
            )
            with self.assertRaises(IntakeError):
                list(iter_documents(delivery, "P1", text_mode="path", dialect=dialect))

    def test_missing_declared_dat_file_aborts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            delivery = base / "empty_manifest"
            _write_text(delivery / "EVIDENCE" / "notes.txt", "Loose note.")
            dialect_path = base / "declared.json"
            dialect_path.write_text(
                json.dumps(_lantern_dialect_dict()), encoding="utf-8"
            )
            dialect = load_dialect_file(dialect_path)
            with self.assertRaises(IntakeError) as ctx:
                list(iter_documents(delivery, "P1", text_mode="path", dialect=dialect))
            self.assertNotIn("MANIFEST/records.psv", str(ctx.exception))

    def test_builtin_ipro_lfp_dialect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            delivery = Path(tmp) / "ipro_drop"
            _write_text(
                delivery / "prod.dat",
                "DOCID\tBEGBATES\tENDBATES\tTEXTPATH\n"
                "DOC1\tIP-0001\tIP-0002\ttxt/doc1.txt\n"
                "DOC2\tIP-0003\tIP-0003\ttxt/doc2.txt\n"
                "DOC3\tIP-0004\tIP-0004\ttxt/doc3.txt\n"
                "DOC4\tIP-0004\tIP-0005\ttxt/doc4.txt\n"
                "DOC5\tIP-0006\tIP-0006\ttxt/doc5.txt\n",
            )
            _write_text(
                delivery / "prod.lfp",
                "VN,VOL01,VOL01\n"
                "OF,DOC1,Native.docx\n"
                "IM,IP-0001,D,0,@VOL01;IMG\\001;IP-0001.tif;2\n"
                "IM,IP-0002,,0,@VOL01;\\IMG\\001\\;IP-0002.tif;2\n"
                "IM,IP-0003,C,0,@VOL01;IMG\\001;IP-0003.tif;2\n"
                "IM,IP-0004,D,0,@VOL01;IMG\\001;IP-0004.tif;2\n"
                "IM,IP-0006,D,0,@VOL01;\\..\\secret;leak.tif;2\n"
                "FT,DOC1,fulltext ignored\n",
            )
            for i in range(1, 6):
                _write_text(delivery / "txt" / f"doc{i}.txt", f"Body text {i}")
            for i in range(1, 5):
                _write_bytes(delivery / "IMG" / "001" / f"IP-000{i}.tif", b"II*\x00")

            docs = list(iter_documents(delivery, "P_LFP", dialect="ipro-lfp"))
            by_id = {
                d["metadata"]["doc_id"]: d
                for d in docs
                if d["metadata"].get("format") == "dat"
            }
            self.assertEqual(by_id["DOC1"]["status"], "text")
            self.assertNotIn("opt_missing_images", by_id["DOC1"]["metadata"])
            self.assertEqual(by_id["DOC1"]["metadata"]["dialect"], "ipro-lfp")
            self.assertEqual(
                by_id["DOC1"]["metadata"]["opt_pages"], ["IP-0001", "IP-0002"]
            )
            self.assertEqual(by_id["DOC2"]["status"], "text")
            self.assertEqual(by_id["DOC2"]["metadata"]["opt_pages"], ["IP-0003"])
            self.assertTrue(by_id["DOC3"]["metadata"]["opt_unresolved"])
            self.assertTrue(by_id["DOC4"]["metadata"]["opt_unresolved"])
            self.assertEqual(by_id["DOC5"]["status"], "partial")
            self.assertEqual(by_id["DOC5"]["metadata"]["opt_missing_images"], 1)

            # Malformed IM cases must abort cleanly
            for bad_lfp in (
                "IM,IP-0001,X,0,@VOL01;IMG;IP-0001.tif;2\n",
                "IM,IP-0001,,0,@VOL01;IMG;IP-0001.tif;2\n",
                "IM,IP-0001,D,bad,@VOL01;IMG;IP-0001.tif;2\n",
                "IM,IP-0001,D,0,VOL01;IMG;IP-0001.tif;2\n",
                "IM,IP-0001,D,0,@VOL01;\n",
                "IM,IP-0001,D\n",
            ):
                _write_text(delivery / "prod.lfp", bad_lfp)
                with self.assertRaises(IntakeError):
                    list(iter_documents(delivery, "P_LFP", dialect="ipro-lfp"))

    def test_builtin_pipe_dat_and_default_compatibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pipe_dir = base / "pipe_drop"
            _write_text(
                pipe_dir / "load.dat",
                "DOCID|PRODBEG|PRODEND|OCRFILE|TITLE\n"
                "P1|PB-001|PB-001|ocr/pb1.txt|Notice One\n",
            )
            _write_text(
                pipe_dir / "load.opt",
                "PB-001,VOL1,img/pb1.tif,Y,,,1\n",
            )
            _write_text(pipe_dir / "ocr" / "pb1.txt", "Pipe DAT OCR contents.")
            _write_bytes(pipe_dir / "img" / "pb1.tif", b"II*\x00")

            pipe_docs = list(iter_documents(pipe_dir, "P_PIPE", dialect="pipe-dat"))
            pipe_dat = [d for d in pipe_docs if d["metadata"].get("format") == "dat"]
            self.assertEqual(len(pipe_dat), 1)
            self.assertEqual(pipe_dat[0]["status"], "text")
            self.assertEqual(pipe_dat[0]["bates_start"], "PB-001")
            self.assertEqual(pipe_dat[0]["metadata"]["dialect"], "pipe-dat")

            # Default dialect metadata must stay unchanged (no dialect key injected)
            def_dir = base / "default_drop"
            _write_text(
                def_dir / "default.dat",
                "DOCID\tBEGBATES\tENDBATES\tTEXTPATH\n"
                "D1\tDF-001\tDF-001\ttxt/df1.txt\n",
            )
            _write_text(def_dir / "txt" / "df1.txt", "Default DAT text.")
            def_docs = list(iter_documents(def_dir, "P_DEF"))
            def_dat = [d for d in def_docs if d["metadata"].get("format") == "dat"]
            self.assertEqual(len(def_dat), 1)
            self.assertNotIn("dialect", def_dat[0]["metadata"])

    def test_cli_end_to_end_dialects_ingest_replay_search_and_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            delivery = base / "lantern_drop"
            case = base / "case_dir"
            _build_lantern_delivery(delivery, mode="path")
            dialect_path = base / "lantern.json"
            dialect_path.write_text(
                json.dumps(_lantern_dialect_dict()), encoding="utf-8"
            )

            # Template round-trips through load_dialect_file
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["dialects", "--template"])
            self.assertEqual(rc, 0)
            tpl_path = base / "template.json"
            tpl_path.write_text(buf.getvalue(), encoding="utf-8")
            parsed_tpl = load_dialect_file(tpl_path)
            self.assertEqual(parsed_tpl.name, "custom-vendor")
            self.assertEqual(dialect_template()["name"], "custom-vendor")

            # List built-ins
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["dialects"])
            self.assertEqual(rc, 0)
            listed = json.loads(buf.getvalue())
            self.assertEqual(
                set(listed["dialects"]), {"default", "ipro-lfp", "pipe-dat"}
            )

            # CLI ingest with --dialect-file + --text-mode path
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(
                    [
                        "ingest",
                        "--case",
                        str(case),
                        "--root",
                        str(delivery),
                        "--production",
                        "PROD_A",
                        "--dialect-file",
                        str(dialect_path),
                        "--text-mode",
                        "path",
                    ]
                )
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["dialect"], "lantern-archive")

            # Identical replay does not duplicate documents
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(
                    [
                        "add",
                        "--case",
                        str(case),
                        "--root",
                        str(delivery),
                        "--production",
                        "PROD_A",
                        "--dialect-file",
                        str(dialect_path),
                        "--text-mode",
                        "path",
                    ]
                )
            self.assertEqual(rc, 0)
            replay_out = json.loads(buf.getvalue())
            self.assertEqual(replay_out["inserted"], 0)
            self.assertEqual(replay_out["updated"], 0)
            self.assertEqual(replay_out["unchanged"], out["ingest"]["inserted"])

            # Search, bates, and read on ingested case
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(
                    ["search", "--case", str(case), "Northwind", "--mode", "keyword"]
                )
            self.assertEqual(rc, 0)
            search_res = json.loads(buf.getvalue())
            self.assertEqual(len(search_res["results"]), 2)
            dat_hit = next(
                r for r in search_res["results"] if r["bates_start"] == "LNT-0001"
            )
            pid = dat_hit["passage_id"]

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["read", "--case", str(case), pid])
            self.assertEqual(rc, 0)
            self.assertIn("420", json.loads(buf.getvalue())["text"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["bates", "--case", str(case), "LNT-0001"])
            self.assertEqual(rc, 0)
            self.assertEqual(len(json.loads(buf.getvalue())["results"]), 1)

            # Report --list-gaps (--json and plain text) shows content-free diagnostics
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["report", "--case", str(case), "--list-gaps", "--json"])
            self.assertEqual(rc, 0)
            rep = json.loads(buf.getvalue())
            reasons = {g.get("reason") for g in rep["gaps"]}
            self.assertIn("unavailable_text_reference", reasons)
            self.assertTrue(any(g.get("opt_missing_images") == 1 for g in rep["gaps"]))
            self.assertTrue(any(g.get("native_missing") is True for g in rep["gaps"]))
            self.assertTrue(any(g.get("opt_unresolved") is True for g in rep["gaps"]))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main(["report", "--case", str(case), "--list-gaps"])
            self.assertEqual(rc, 0)
            txt_rep = buf.getvalue()
            self.assertIn("reason=unavailable_text_reference", txt_rep)
            self.assertIn("opt_missing_images=1", txt_rep)
            self.assertIn("native_missing=true", txt_rep)
            self.assertIn("opt_unresolved=true", txt_rep)
            self.assertNotIn("C:\\WINDOWS\\win.ini", txt_rep)

            # Physical calls.csv is also searchable
            with CaseIndex(case / "case.sqlite3") as store:
                csv_hits = store.literal("555-0199")
                self.assertEqual(len(csv_hits["results"]), 1)

            # Refuse combining non-default --dialect with --dialect-file
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli.main(
                    [
                        "add",
                        "--case",
                        str(case),
                        "--root",
                        str(delivery),
                        "--production",
                        "PROD_B",
                        "--dialect",
                        "pipe-dat",
                        "--dialect-file",
                        str(dialect_path),
                    ]
                )
            self.assertEqual(rc, 2)
            self.assertIn("cannot_combine_dialect_and_dialect_file", err.getvalue())

            # Refuse --dialect-file placed inside --root
            inside_dialect = delivery / "inside.json"
            inside_dialect.write_text(
                json.dumps(_lantern_dialect_dict()), encoding="utf-8"
            )
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli.main(
                    [
                        "add",
                        "--case",
                        str(case),
                        "--root",
                        str(delivery),
                        "--production",
                        "PROD_C",
                        "--dialect-file",
                        str(inside_dialect),
                    ]
                )
            self.assertEqual(rc, 2)
            self.assertIn("dialect_file_must_be_outside_delivery", err.getvalue())

    def test_security_and_validation_negatives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            real_file = base / "real.json"
            real_file.write_text(json.dumps(_lantern_dialect_dict()), encoding="utf-8")

            # Symlink refused
            sym_file = base / "sym.json"
            os.symlink(real_file, sym_file)
            with self.assertRaises(DialectError):
                load_dialect_file(sym_file)

            # Oversize dialect file refused
            big_file = base / "big.json"
            big_file.write_bytes(b" " * (MAX_DIALECT_BYTES + 1))
            with self.assertRaises(DialectError):
                load_dialect_file(big_file)

            # Unknown JSON key refused without echoing key name
            bad_key_file = base / "bad_key.json"
            payload = _lantern_dialect_dict()
            payload["SECRET_UNKNOWN_KEY"] = True
            bad_key_file.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(DialectError) as ctx:
                load_dialect_file(bad_key_file)
            self.assertNotIn("SECRET_UNKNOWN_KEY", str(ctx.exception))

            # Disallowed codecs refused without echoing codec name
            for codec in ("rot-13", "hex", "zlib"):
                bad_enc = base / "bad_enc.json"
                bad_enc.write_text(
                    json.dumps(_lantern_dialect_dict(dat_encoding=codec)),
                    encoding="utf-8",
                )
                with self.assertRaises(DialectError) as ctx:
                    load_dialect_file(bad_enc)
                self.assertNotIn(codec, str(ctx.exception))

            # Colliding field aliases across roles refused
            collide = base / "collide.json"
            bad_fields = dict(_lantern_dialect_dict()["fields"])
            bad_fields["title"] = ["DOC_SUBJECT", "RECORD_ID"]
            collide.write_text(
                json.dumps(_lantern_dialect_dict(fields=bad_fields)), encoding="utf-8"
            )
            with self.assertRaises(DialectError):
                load_dialect_file(collide)

            # Ambiguous text header colliding with mapped role refused
            amb_collide = base / "amb_collide.json"
            amb_collide.write_text(
                json.dumps(
                    _lantern_dialect_dict(
                        ambiguous_text_headers=["TEXT_COL", "DOC_SUBJECT"]
                    )
                ),
                encoding="utf-8",
            )
            with self.assertRaises(DialectError):
                load_dialect_file(amb_collide)

            # Built-in name collision refused in custom dialect file
            reserved = base / "reserved.json"
            reserved.write_text(
                json.dumps(_lantern_dialect_dict(name="default")), encoding="utf-8"
            )
            with self.assertRaises(DialectError):
                load_dialect_file(reserved)

            # Traversal and bare root/drive prefixes/roots refused
            for bad_prefix in ("..", "E:\\..\\foo", "/", "C:\\", "."):
                bad_pref = base / "bad_pref.json"
                bad_pref.write_text(
                    json.dumps(_lantern_dialect_dict(strip_path_prefixes=[bad_prefix])),
                    encoding="utf-8",
                )
                with self.assertRaises(DialectError):
                    load_dialect_file(bad_pref)

            for field_name in ("text_roots", "native_roots", "image_roots"):
                for bad_root in ("..", "TEXT/../SECRETS", "/abs", "C:\\root", ""):
                    bad_rt = base / "bad_rt.json"
                    bad_rt.write_text(
                        json.dumps(_lantern_dialect_dict(**{field_name: [bad_root]})),
                        encoding="utf-8",
                    )
                    with self.assertRaises(DialectError):
                        load_dialect_file(bad_rt)

            # Conflicting CLI vs dialect text_mode refused
            delivery = base / "conflict_drop"
            _build_lantern_delivery(delivery, mode="path")
            dialect_path_mode = LoadDialect(
                **{
                    **_lantern_dialect_dict(text_mode="path"),
                    "dat_delimiter": "|",
                    "dat_quote": '"',
                    "dat_files": ("MANIFEST/records.psv",),
                    "dat_extensions": (),
                    "ambiguous_text_headers": ("TEXT_COL",),
                    "page_format": "delimited",
                    "page_files": ("MANIFEST/pages.map",),
                    "page_extensions": (),
                    "strip_path_prefixes": ("E:\\LANTERN_EXPORT\\", "VOL1"),
                    "text_roots": ("TEXT",),
                    "native_roots": ("NATIVES",),
                    "image_roots": ("IMAGES",),
                }
            )
            with self.assertRaises(IntakeError):
                list(
                    iter_documents(
                        delivery, "P1", text_mode="inline", dialect=dialect_path_mode
                    )
                )

            # Strict encoding mismatch on cp1252 file when dialect requires utf-8 aborts cleanly
            utf8_file = base / "utf8_only.json"
            utf8_file.write_text(
                json.dumps(_lantern_dialect_dict(dat_encoding="utf-8")),
                encoding="utf-8",
            )
            utf8_dialect = load_dialect_file(utf8_file)
            with self.assertRaises(IntakeError):
                list(
                    iter_documents(
                        delivery, "P1", text_mode="path", dialect=utf8_dialect
                    )
                )

            # Direct LoadDialect instantiation inherits default aliases unless disabled
            direct = LoadDialect(
                name="py-vendor", fields={"doc_id": ("RECORD_ID",)}
            )
            direct_roles = direct.role_lookup()
            self.assertEqual(direct_roles["RECORDID"], "doc_id")
            self.assertEqual(direct_roles["BEGBATES"], "bates_start")

            # API resolve_dialect checks
            self.assertEqual(resolve_dialect("default").name, "default")
            self.assertEqual(get_dialect("pipe-dat").dat_delimiter, "|")
            with self.assertRaises(DialectError):
                resolve_dialect("nonexistent-dialect")


if __name__ == "__main__":
    unittest.main()

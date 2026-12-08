"""Invented, local-only deliveries. Run: PYTHONPATH=src python -m unittest discover -s tests -p test_intake.py."""

import codecs
import csv
import importlib.util
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from discovery_weave import intake
from discovery_weave.intake import IntakeError, iter_documents

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"


def as_csv(rows, delimiter=",", quote='"'):
    out = io.StringIO(newline="")
    csv.writer(
        out,
        delimiter=delimiter,
        quotechar=quote,
        quoting=csv.QUOTE_ALL,
        lineterminator="\r\n",
    ).writerows(rows)
    return out.getvalue()


def package(members, compression=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buf.getvalue()


def pdf_fixture():
    # Two real PDF pages; only the first has a native text stream.
    stream = b"BT /F1 12 Tf 18 72 Td (Copper sails at noon.) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 120 120] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 120 120] /Resources << >> >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = io.BytesIO(b"")
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + obj + b"\nendobj\n")
    start = out.tell()
    out.write(b"xref\n0 7\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % start)
    return out.getvalue()


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="fictional-delivery-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "delivery"
        self.root.mkdir()

    def put(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def docs(self, **kwargs):
        return list(iter_documents(self.root, "Invented supplement", **kwargs))

    @staticmethod
    def bodies(doc):
        return [p["text"] for p in doc["passages"]]

    def test_whole_approved_tree_occurrences_and_replay(self):
        self.put("text/note.TXT", "The thimble was dry.")
        self.put("unlisted.md", "A separately delivered sketch.")
        self.put("unknown.xyz", b"Not a supported format.")
        dat = self.put(
            "index.dat",
            "BEGBATES,ENDBATES,TEXTPATH,CUSTODIAN\n00001,00001,text\\note.TXT,Orchid\n",
        )
        result = self.docs()
        self.assertEqual(result, self.docs())
        self.assertEqual(len({d["key"] for d in result}), 4)
        self.assertCountEqual(
            [d["status"] for d in result], ["text", "text", "text", "unsupported"]
        )
        (joined,) = [d for d in result if "bates_start" in d]
        self.assertEqual(
            (joined["bates_start"], joined["bates_end"], joined["custodian"]),
            ("00001", "00001", "Orchid"),
        )
        self.assertEqual(self.bodies(joined), ["The thimble was dry."])
        physical = next(d for d in result if d["key"] == "file:text/note.TXT")
        self.assertNotIn("bates_start", physical)
        self.assertNotEqual(physical["key"], joined["key"])
        dat.write_text(
            "BEGBATES,ENDBATES,TEXTPATH,CUSTODIAN\n00777,00777,,Zinnia\n00001,00001,text\\note.TXT,Orchid\n"
        )
        self.assertEqual(
            next(d for d in self.docs() if d.get("bates_start") == "00001")["key"],
            joined["key"],
        )

    def test_ambiguous_role_is_preflighted_before_any_result(self):
        self.put("00.txt", "Already present, not an early result.")
        self.put("a.dat", "BEGBATES,INLINETEXT\n0008,Acceptable\n")
        self.put("z.dat", "BEGBATES,Extracted Text\n0009,sidecar.txt\n")
        self.put("sidecar.txt", "Only supplied wording.")
        with self.assertRaises(IntakeError):
            next(iter(iter_documents(self.root, "Fiction")))
        logical = next(
            d for d in self.docs(text_mode="path") if d.get("bates_start") == "0009"
        )
        self.assertEqual(self.bodies(logical), ["Only supplied wording."])
        logical = next(
            d for d in self.docs(text_mode="inline") if d.get("bates_start") == "0009"
        )
        self.assertEqual(self.bodies(logical), ["sidecar.txt"])
        self.put(
            "z.dat", "BEGBATES,Extracted Text,TEXTPATH\n0009,sidecar.txt,other.txt\n"
        )
        with self.assertRaises(IntakeError):
            self.docs(text_mode="path")

    def test_header_identity_and_width_errors_do_not_print_content(self):
        private = "fictional-sensitive-token"
        for text in (
            "",
            f"0003,{private}\n",
            "TITLE,TEXT\nA,B\n",
            f"BEGBATES,TEXT\n, {private}\n",
            f"BEGBATES,TEXT\n1,{private},extra\n",
            f"BEGBATES,BEG_BATES\n{private},1\n",
            "BEGBATES,TEXT\n03,x\n03,y\n",
        ):
            with self.subTest(text=text):
                self.put("rows.dat", text)
                with self.assertRaises(IntakeError) as caught:
                    self.docs()
                self.assertNotIn(private, str(caught.exception))
                self.assertNotIn(str(self.base), str(caught.exception))
        self.put("rows.dat", "BEGBATES\n000001\n")
        self.assertEqual(self.docs()[0]["status"], "metadata_only")
        with self.assertRaises(IntakeError):
            self.docs(text_mode="guess")

    def test_concordance_thorn_escaping_embedded_return_and_encoding(self):
        text = as_csv(
            [
                ["BEGBATES", "ENDBATES", "INLINE TEXT", "Custodian"],
                ["000010", "000012", "first®second þ thorn, plus\x14column", "Rosé"],
            ],
            "\x14",
            "þ",
        )
        for encoding in ("cp1252", "utf-8-sig", "utf-16"):
            with self.subTest(encoding=encoding):
                self.put("load.dat", text.encode(encoding))
                (doc,) = self.docs()
                self.assertEqual(doc["custodian"], "Rosé")
                self.assertEqual(
                    self.bodies(doc), ["first\nsecond þ thorn, plus\x14column"]
                )
                self.assertEqual(doc["bates_start"], "000010")

    def test_tab_csv_multiline_leading_zero_family_explicit_only(self):
        rows = [
            [
                "DOCID",
                "BEGBATES",
                "TITLE",
                "INLINETEXT",
                "PARENTID",
                "BEGATTACH",
                "FAMILYID",
            ],
            [
                "child",
                "00007",
                "Map",
                "One line.\nSecond, unchanged.",
                "parent",
                "00001",
                "group",
            ],
            ["sibling", "00008", "Map", "", "", "00001", "group"],
        ]
        self.put("sheet.DAT", as_csv(rows, "\t").encode("utf-16"))
        child, sibling = sorted(self.docs(), key=lambda d: d["bates_start"])
        self.assertEqual(child["metadata"]["parent"], "parent")
        self.assertNotIn("parent", sibling["metadata"])
        self.assertEqual(self.bodies(child), ["One line.\nSecond, unchanged."])
        self.assertEqual(sibling["status"], "metadata_only")

    def test_missing_unsafe_and_ambiguous_paths_are_held(self):
        (self.base / "outside.txt").write_text("Never take the outside body.")
        self.put("text/good.txt", "Root-side text.")
        self.put("load/text/good.txt", "Different local text.")
        self.put("native.pdf", b"%PDF-not-a-source-of-OCR")
        (self.root / "text" / "pointer.txt").symlink_to(self.base / "outside.txt")
        (self.root / "elsewhere").symlink_to(self.base, target_is_directory=True)
        os.mkfifo(self.root / "stream.txt")
        paths = [
            "missing.txt",
            "../outside.txt",
            str(self.base / "outside.txt"),
            r"Q:\outside.txt",
            r"\\server\share\outside.txt",
            "text/pointer.txt",
            "elsewhere/outside.txt",
            "text/good.txt",
            "stream.txt",
            "native.pdf",
            "https://invalid.example/record",
        ]
        self.put(
            "load/rows.dat",
            as_csv(
                [["BEGBATES", "TEXTPATH"]] + [[str(i), v] for i, v in enumerate(paths)]
            ),
        )
        docs = self.docs()
        joined = [d for d in docs if "bates_start" in d]
        self.assertEqual(len(joined), len(paths))
        for doc in joined:
            self.assertEqual((doc["status"], doc["passages"]), ("held", []))
        self.assertFalse(
            any("Never take the outside body." in self.bodies(d) for d in docs)
        )
        self.assertFalse(any(d["key"].startswith("file:elsewhere/") for d in docs))

    def test_root_or_ancestor_symlink_is_not_an_approved_root(self):
        self.put("n/file.txt", "Invented text.")
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        for root in (alias, alias / "n"):
            with self.subTest(root=root), self.assertRaises(IntakeError):
                list(iter_documents(root, "Fiction"))

    def test_replaced_subdirectory_does_not_redirect_deferred_reads(self):
        self.put("00.txt", "Early.")
        self.put("zz/last.txt", "Original.")
        other = self.base / "other"
        other.mkdir()
        (other / "last.txt").write_text("Forbidden.")
        it = iter(iter_documents(self.root, "Fiction"))
        next(it)
        (self.root / "zz").rename(self.root / "moved")
        (self.root / "zz").symlink_to(other, target_is_directory=True)
        with self.assertRaises(IntakeError):
            list(it)

    def test_exact_opt_groups_no_numerical_range_or_page_level_ocr(self):
        self.put("text/whole.txt", "One account\fwith a break.")
        rows = [
            ["BEGBATES", "ENDBATES", "TEXTPATH"],
            ["00031", "00039", "text/whole.txt"],
            ["00041", "00044", ""],
            ["00050", "", ""],
            ["00060", "00060", ""],
        ]
        self.put("records.dat", as_csv(rows))
        self.put(
            "pictures.opt",
            "00031,V,imgs/1.tif,Y,,,3\nX0002,V,imgs/2.tif,,,,\n00039,V,imgs/3.tif,,,,\n"
            "00041,V,imgs/4.tif,Y,,,2\n00043,V,imgs/5.tif,,,,\n00050,V,imgs/6.tif,Y,,,1\n"
            "00060,V,imgs/7.tif,Y,,,1\n00060,V,imgs/8.tif,Y,,,1\n",
        )
        docs = {d["bates_start"]: d for d in self.docs() if "bates_start" in d}
        tagged = docs["00031"]
        self.assertEqual(tagged["metadata"]["opt_pages"], ["00031", "X0002", "00039"])
        self.assertEqual(self.bodies(tagged), ["One account\fwith a break."])
        self.assertNotIn("page", tagged["passages"][0]["locator"].lower())
        for key in ("00041", "00050", "00060"):
            self.assertNotIn("opt_pages", docs[key]["metadata"])

    def test_opt_framing_and_collision_do_not_create_a_relationship(self):
        self.put("nested/first.dat", "BEGBATES,ENDBATES\n001,002\n")
        self.put("second.dat", "BEGBATES,ENDBATES\n001,002\n")
        self.put("p.opt", "001,V,pic/a,Y,,,2\n002,V,pic/b,,,,\n")
        result = self.docs()
        self.assertEqual(len({d["key"] for d in result}), 2)
        self.assertTrue(all("opt_pages" not in d["metadata"] for d in result))
        self.put("p.opt", "001,V,pic/a,Y,,2\n")
        with self.assertRaises(IntakeError):
            self.docs()

    def test_empty_native_missing_native_and_conflicting_text_are_not_body(self):
        self.put("n.txt", "Loose body to keep separate.")
        self.put(
            "rows.dat",
            as_csv(
                [
                    ["DOCID", "TEXTPATH", "INLINETEXT", "NATIVEPATH"],
                    ["a", "", "", "n.txt"],
                    ["b", "", "", "missing.txt"],
                    ["c", "n.txt", "different body", ""],
                ]
            ),
        )
        records = {
            d["metadata"]["doc_id"]: d for d in self.docs() if "doc_id" in d["metadata"]
        }
        self.assertEqual(records["a"]["status"], "metadata_only")
        self.assertEqual(records["b"]["status"], "held")
        self.assertEqual(records["c"]["status"], "held")
        self.assertTrue(all(not d["passages"] for d in records.values()))

    def test_plain_and_csv_exact_cells_and_invalid_binary(self):
        self.put(
            "readme.md", codecs.BOM_UTF16_BE + "Snow on linen.".encode("utf-16-be")
        )
        self.put(
            "ledger.csv",
            as_csv([["code", "note"], ["00027", "two, words\nand another line"]]),
        )
        self.put("garbled.txt", b"abc\x00surprise")
        docs = {d["title"]: d for d in self.docs()}
        self.assertEqual(self.bodies(docs["readme.md"]), ["Snow on linen."])
        self.assertEqual(
            self.bodies(docs["ledger.csv"]),
            ["code\tnote", "00027\ttwo, words\nand another line"],
        )
        self.assertEqual(
            (docs["garbled.txt"]["status"], docs["garbled.txt"]["passages"]),
            ("failed", []),
        )

    def test_html_uses_only_static_text_not_attributes_or_scripts(self):
        self.put(
            "card.html",
            "<head><title>hidden-head</title></head><p>Fir &amp; <b>oak</b>.</p>"
            "<script>hidden-script</script><template>hidden-template</template><p hidden>hidden-item</p>"
            '<a href="https://invalid.example/hidden-href">Second item</a>',
        )
        (doc,) = self.docs()
        body = "\n".join(self.bodies(doc))
        self.assertEqual(doc["status"], "text")
        self.assertIn("Fir & oak.", body)
        self.assertIn("Second item", body)
        self.assertNotIn("hidden-", body)

    def test_eml_headers_body_only_attachment_only_mixed_and_alternative(self):
        self.put("headers.eml", "From: reed@example.invalid\r\nSubject: One envelope")
        self.put("body.eml", "An unadorned note.")
        start = 'From: reed@example.invalid\nSubject: Notes\nMIME-Version: 1.0\nContent-Type: multipart/mixed; boundary="edge"\n\n'
        attached = '--edge\nContent-Type: text/plain; name="enclosed.txt"\nContent-Disposition: attachment; filename="enclosed.txt"\n\nDo not make this the parent body.\n'
        self.put("attachment.eml", start + attached + "--edge--\n")
        self.put(
            "mixed.eml",
            start + '--edge\nContent-Type: multipart/alternative; boundary="alt"\n\n'
            "--alt\nContent-Type: text/plain; charset=utf-8\nContent-Transfer-Encoding: base64\n\nT25seSB0aGUgbWFpbiBib2R5Lg==\n"
            "--alt\nContent-Type: text/html\n\n<p>Duplicate alternative.</p>\n--alt--\n"
            + attached
            + "--edge--\n",
        )
        self.put("enclosed.txt", "Separately delivered wording.")
        docs = {d["title"]: d for d in self.docs()}
        for title in ("headers.eml", "attachment.eml"):
            self.assertEqual(docs[title]["status"], "headers_only")
            self.assertTrue(
                all("header" in p["locator"] for p in docs[title]["passages"])
            )
        self.assertEqual(self.bodies(docs["body.eml"]), ["An unadorned note."])
        self.assertEqual(
            docs["attachment.eml"]["metadata"]["attachments"], ["enclosed.txt"]
        )
        parts = self.bodies(docs["mixed.eml"])
        self.assertIn("Only the main body.", parts)
        self.assertFalse(
            any("parent body" in p or "Duplicate alternative" in p for p in parts)
        )
        self.assertEqual(
            self.bodies(docs["enclosed.txt"]), ["Separately delivered wording."]
        )
        self.assertNotIn("parent", docs["enclosed.txt"]["metadata"])

    def test_docx_body_tables_and_omitted_renditions(self):
        self.put(
            "notes.docx",
            package(
                {
                    "word/document.xml": f'<w:document xmlns:w="{W}"><w:body>'
                    "<w:p><w:r><w:t>Cot</w:t></w:r><w:r><w:t>ton</w:t><w:tab/><w:t>cord</w:t></w:r></w:p>"
                    "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Table note.</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
                    "</w:body></w:document>",
                    "word/header1.xml": "<unread/>",
                }
            ),
        )
        (doc,) = self.docs()
        self.assertEqual(doc["status"], "partial")
        self.assertEqual(self.bodies(doc), ["Cotton\tcord", "Table note."])
        self.assertEqual(len({p["locator"] for p in doc["passages"]}), 2)

    def test_xlsx_actual_workbook_relationships_and_cached_values_only(self):
        wb = f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets><sheet name="Colours" sheetId="6" r:id="r7"/></sheets></workbook>'
        rel = f'<Relationships xmlns="{PR}"><Relationship Id="r7" Type="{R}/worksheet" Target="/xl/worksheets/odd.xml"/></Relationships>'
        ss = f'<sst xmlns="{S}"><si><r><t>Amber</t></r><r><t xml:space="preserve"> hull</t></r></si></sst>'
        sh = f'<worksheet xmlns="{S}"><sheetData><row r="4"><c r="B4" t="s"><v>0</v></c><c r="D4" t="inlineStr"><is><t>0005</t></is></c><c r="F4"><f>1+4</f><v>5</v></c><c r="H4"><f>1+8</f></c></row></sheetData></worksheet>'
        self.put(
            "colours.xlsx",
            package(
                {
                    "xl/workbook.xml": wb,
                    "xl/_rels/workbook.xml.rels": rel,
                    "xl/sharedStrings.xml": ss,
                    "xl/worksheets/odd.xml": sh,
                    "xl/worksheets/orphan.xml": "<unread/>",
                }
            ),
        )
        (doc,) = self.docs()
        self.assertEqual(doc["status"], "partial")
        self.assertEqual(self.bodies(doc), ["Amber hull\t0005\t5"])
        self.assertIn("Colours row 4", doc["passages"][0]["locator"])

    def test_oversize_and_unsafe_office_files_do_not_emit_errors_or_fragments(self):
        self.put("bad.docx", b"fictional broken ZIP payload")
        self.put(
            "traverse.docx",
            package({"../unsafe.xml": b"not opened", "word/document.xml": "<x/>"}),
        )
        self.put(
            "dtd.docx",
            package(
                {
                    "word/document.xml": f'<!DOCTYPE x [<!ENTITY test "do not admit">]><w:document xmlns:w="{W}"><w:body/></w:document>'
                }
            ),
        )
        with mock.patch.object(intake, "MAX_FILE_BYTES", 4):
            self.assertTrue(
                all(d["status"] == "held" and not d["passages"] for d in self.docs())
            )
        docs = {d["title"]: d for d in self.docs()}
        self.assertEqual(docs["bad.docx"]["status"], "failed")
        for name in ("traverse.docx", "dtd.docx"):
            self.assertEqual(
                (docs[name]["status"], docs[name]["passages"]), ("held", [])
            )
        self.assertNotIn("do not admit", repr(docs))

    def test_inventory_and_read_work_budgets_abort_instead_of_silent_success(self):
        self.put("one.txt", "One body.")
        self.put("two.txt", "Two bodies.")
        with (
            mock.patch.object(intake, "MAX_ENTRIES", 1),
            self.assertRaises(IntakeError),
        ):
            self.docs()
        with (
            mock.patch.object(intake, "MAX_READ_BYTES", 12),
            self.assertRaises(IntakeError),
        ):
            self.docs()

    def test_conflicting_opt_boundaries_and_counts_are_visible_as_limitations(self):
        self.put(
            "g.dat",
            "BEGBATES,ENDBATES,INLINETEXT\n00011,00013,Still valid document text.\n00021,00022,\n",
        )
        self.put(
            "pages.opt",
            "00011,V,a.tif,Y,,,2\n00012,V,b.tif,,,,\n00021,V,c.tif,Y,,,9\n00022,V,d.tif,,,,\n",
        )
        docs = {d["bates_start"]: d for d in self.docs()}
        self.assertEqual(docs["00011"]["status"], "partial")
        self.assertEqual(docs["00021"]["status"], "held")
        for d in docs.values():
            self.assertTrue(d["metadata"]["opt_unresolved"])
            self.assertNotIn("opt_pages", d["metadata"])

    def test_large_quoted_field_chunks_reconstruct_one_document_exactly(self):
        from discovery_weave import _extract as ex

        body = ("A thread, then a stitch.\n" * 7000) + "End."
        self.put("body.dat", as_csv([["DOCID", "INLINETEXT"], ["A7", body]]))
        (doc,) = self.docs()
        self.assertGreater(len(doc["passages"]), 1)
        self.assertEqual("".join(self.bodies(doc)), body)
        self.assertTrue(
            all(
                len(p["text"]) <= ex.CHUNK and "chars" in p["locator"]
                for p in doc["passages"]
            )
        )

    def test_bounded_archive_and_csv_expansion_never_returns_prefixes(self):
        from discovery_weave import _extract as ex

        self.put("ledger.csv", "1,2,3,4\n5,6,7,8\n9,10,11,12\n")
        self.put(
            "many.docx",
            package(
                {
                    "word/document.xml": f'<w:document xmlns:w="{W}"><w:body/></w:document>',
                    "other/data": b"x",
                }
            ),
        )
        for attr, limit, name in [
            ("MAX_ZIP_MEMBERS", 1, "many.docx"),
            ("MAX_EXPANDED_BYTES", 2, "many.docx"),
            ("MAX_UNITS", 2, "ledger.csv"),
            ("MAX_COLUMNS", 3, "ledger.csv"),
        ]:
            with self.subTest(limit=attr), mock.patch.object(ex, attr, limit):
                doc = next(d for d in self.docs() if d["title"] == name)
                self.assertEqual((doc["status"], doc["passages"]), ("held", []))

    def test_relative_sidecar_only_in_dat_directory_and_mime_related_root(self):
        self.put("batch/note.txt", "Supplied locally.")
        self.put("nested.txt", "Independent.")
        self.put("batch/map.dat", "BEGBATES,TEXTPATH\n00017,.\\note.txt\n")
        self.put(
            "message.eml",
            'Subject: Parts\nMIME-Version: 1.0\nContent-Type: multipart/related; boundary="parts"; start="<root>"\n\n'
            "--parts\nContent-Type: text/plain\nContent-ID: <extra>\n\nUnselected resource.\n"
            "--parts\nContent-Type: text/html\nContent-ID: <root>\n\n<p>Chosen related body.</p>\n--parts--\n",
        )
        docs = self.docs()
        (logical,) = [d for d in docs if "bates_start" in d]
        self.assertEqual(self.bodies(logical), ["Supplied locally."])
        root = next(d for d in docs if d["title"] == "message.eml")
        self.assertIn("Chosen related body.", self.bodies(root))
        self.assertNotIn("Unselected resource.", self.bodies(root))

    def test_mime_malformed_multipart_preamble_does_not_become_body(self):
        self.put(
            "cut.eml",
            'Subject: Truncated\nContent-Type: multipart/mixed; boundary="absent"\n\nA bogus preamble.',
        )
        (doc,) = self.docs()
        self.assertEqual(doc["status"], "headers_only")
        self.assertNotIn("A bogus preamble.", self.bodies(doc))
        self.assertTrue(doc["metadata"]["body_incomplete"])

    def test_replaced_file_leaf_after_inventory_is_not_read(self):
        self.put("early.txt", "First.")
        target = self.put("late.txt", "Original.")
        (self.base / "not-delivered.txt").write_text("Wrong target.")
        it = iter(iter_documents(self.root, "Fiction"))
        next(it)
        target.unlink()
        target.symlink_to(self.base / "not-delivered.txt")
        with self.assertRaises(IntakeError):
            list(it)

    def test_optional_pdf_real_native_page_and_blank_page(self):
        self.put("card.pdf", pdf_fixture())
        (doc,) = self.docs()
        if importlib.util.find_spec("pypdf") is None:
            self.assertEqual((doc["status"], doc["passages"]), ("unsupported", []))
            return
        self.assertEqual(doc["status"], "partial")
        self.assertEqual([p["locator"] for p in doc["passages"]], ["page 1"])
        self.assertIn("Copper sails at noon.", doc["passages"][0]["text"])

    def test_sidecar_rereads_cannot_downgrade_entire_intake_budget_to_one_hold(self):
        side = self.put("text.txt", "Short.")
        ctl = self.put("map.dat", "BEGBATES,TEXTPATH\n0007,text.txt\n0008,text.txt\n")
        budget = ctl.stat().st_size + 2 * side.stat().st_size
        with (
            mock.patch.object(intake, "MAX_READ_BYTES", budget),
            self.assertRaises(IntakeError),
        ):
            self.docs()

    def test_eof_multipart_keeps_decoded_body_but_does_not_claim_completeness(self):
        self.put(
            "clipped.eml",
            'Subject: Brown twine\nContent-Type: multipart/mixed; boundary="end"\n\n'
            "--end\nContent-Type: text/plain\n\nReadable first part.",
        )
        (doc,) = self.docs()
        self.assertEqual(doc["status"], "partial")
        self.assertIn("Readable first part.", self.bodies(doc))

    def test_optional_pdf_malformed_input_does_not_emit_original_in_diagnostics(self):
        import subprocess
        import sys

        self.put("broken.pdf", b"%PDF-1.7\nprivate fictional parser diagnostic")
        code = (
            "from pathlib import Path; import sys; from discovery_weave.intake import iter_documents; "
            'd,=iter_documents(Path(sys.argv[1]), "Invented"); print(d["status"], len(d["passages"]))'
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", code, str(self.root)],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        self.assertIn(result.stdout.strip(), ("failed 0", "unsupported 0"))
        self.assertEqual(result.stderr, "")

    def test_overlay_cross_device_same_mount_admitted_and_different_mount_blocked(self):
        self.put("note.txt", "Admitted on same mount.")
        fd = intake._root_fd(self.root)
        try:
            tree = intake._Frozen(fd)
            self.assertIn(("note.txt",), tree.files)
            if tree.mnt_id is not None:
                self.assertTrue(intake._same_mount(fd, "note.txt", tree.mnt_id))
                self.assertFalse(intake._same_mount(fd, "note.txt", tree.mnt_id + 1))
            # Force cross-device check: same mount ID admits; different mount ID blocks.
            tree.device = -1
            tree.files.clear()
            tree.dirs = {(): intake._fingerprint(os.fstat(fd))}
            tree.visited_dirs = {tree.dirs[()][:2]}
            tree.blocked.clear()
            tree.entries = 0
            with mock.patch.object(intake, "_same_mount", return_value=True):
                tree.walk(fd, ())
            self.assertIn(("note.txt",), tree.files)
            self.assertNotIn(("note.txt",), tree.blocked)

            tree.files.clear()
            tree.dirs = {(): intake._fingerprint(os.fstat(fd))}
            tree.visited_dirs = {tree.dirs[()][:2]}
            tree.blocked.clear()
            tree.entries = 0
            with mock.patch.object(intake, "_same_mount", return_value=False):
                tree.walk(fd, ())
            self.assertNotIn(("note.txt",), tree.files)
            self.assertIn(("note.txt",), tree.blocked)
        finally:
            os.close(fd)

    def test_cdr_csv_and_xlsx_row_level_keeps_columns_together_and_leading_zeroes(self):
        self.put(
            "calls.csv",
            as_csv(
                [
                    ["call_id", "direction", "number", "duration"],
                    ["00041", "Incoming", "555-0192", "00:04:12"],
                    ["00042", "Outgoing", "555-0144", "00:01:05"],
                ]
            ),
        )
        wb = f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets><sheet name="Calls" sheetId="1" r:id="r1"/></sheets></workbook>'
        rel = f'<Relationships xmlns="{PR}"><Relationship Id="r1" Type="{R}/worksheet" Target="/xl/worksheets/sheet1.xml"/></Relationships>'
        sh = (
            f'<worksheet xmlns="{S}"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>call_id</t></is></c><c r="B1" t="inlineStr"><is><t>direction</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>00041</t></is></c><c r="B2" t="inlineStr"><is><t>Incoming</t></is></c><c r="C2" t="inlineStr"><is><t>555-0192</t></is></c></row>'
            "</sheetData></worksheet>"
        )
        self.put(
            "calls.xlsx",
            package(
                {
                    "xl/workbook.xml": wb,
                    "xl/_rels/workbook.xml.rels": rel,
                    "xl/worksheets/sheet1.xml": sh,
                }
            ),
        )
        docs = {d["title"]: d for d in self.docs()}
        csv_bodies = self.bodies(docs["calls.csv"])
        self.assertEqual(len(csv_bodies), 3)
        self.assertEqual(csv_bodies[1], "00041\tIncoming\t555-0192\t00:04:12")
        self.assertEqual(docs["calls.csv"]["passages"][1]["locator"], "row 2")
        xlsx_bodies = self.bodies(docs["calls.xlsx"])
        self.assertEqual(xlsx_bodies, ["call_id\tdirection", "00041\tIncoming\t555-0192"])
        self.assertEqual(
            docs["calls.xlsx"]["passages"][1]["locator"],
            "sheet Calls row 2 (A2, B2, C2)",
        )

    def test_srt_and_vtt_timecoded_transcripts(self):
        self.put(
            "interview.srt",
            "1\n00:00:01,200 --> 00:00:04,500\n<i>Detective</i>: State your name.\n\n"
            "2\n00:00:05,000 --> 00:00:08,100\nWitness: Robin Alvarez.\n",
        )
        # Multiple VTT cues crossing TRANSCRIPT_SEGMENT_CHARS so we test grouping too.
        filler = "Please confirm the gate log entry for lantern shift. " * 22
        self.put(
            "bodycam.vtt",
            "WEBVTT\n\nNOTE ignore this editorial note\n\n"
            "01:02.000 --> 01:05.500\n<v Officer Vance>Please step out.</v>\n\n"
            f"01:06.000 --> 01:25.000\n<01:06.500>{filler}\n\n"
            "01:26.000 --> 01:30.000\n<v Officer Vance>Keep hands visible.</v>\n",
        )
        self.put("broken.vtt", "NOT A WEBVTT HEADER\n\n00:01.000 --> 00:02.000\nNope.\n")
        self.put("broken.srt", "Just plain prose without any cues.\n")
        docs = {d["title"]: d for d in self.docs()}
        srt = docs["interview.srt"]
        self.assertEqual(srt["status"], "text")
        self.assertEqual(srt["metadata"]["cue_count"], 2)
        self.assertEqual(srt["passages"][0]["locator"], "transcript 00:00:01.200-00:00:08.100")
        self.assertNotIn("<i>", srt["passages"][0]["text"])
        self.assertIn("Detective: State your name.", srt["passages"][0]["text"])

        vtt = docs["bodycam.vtt"]
        self.assertEqual(vtt["status"], "text")
        self.assertEqual(vtt["metadata"]["cue_count"], 3)
        self.assertGreaterEqual(len(vtt["passages"]), 2)
        self.assertEqual(vtt["passages"][0]["locator"], "transcript 00:01:02.000-00:01:25.000")
        self.assertIn("Officer Vance: Please step out.", vtt["passages"][0]["text"])
        self.assertNotIn("ignore this editorial note", "\n".join(self.bodies(vtt)))
        self.assertNotIn("<01:06.500>", "\n".join(self.bodies(vtt)))
        self.assertEqual(docs["broken.vtt"]["status"], "failed")
        self.assertEqual(docs["broken.srt"]["status"], "failed")

    def test_boundary_aware_chunking_splits_cleanly_and_reconstructs_exact_text(self):
        from discovery_weave import _extract as ex

        sentence = "The dispatch log confirms the delivery arrived safely at the north pier. "
        para = (sentence * 12).strip() + "\n\n"
        text = para * 6 + "Final verified statement."
        self.put("statement.txt", text)
        (doc,) = self.docs()
        bodies = self.bodies(doc)
        self.assertGreater(len(bodies), 2)
        self.assertEqual("".join(bodies), text)
        for p in doc["passages"][:-1]:
            self.assertLessEqual(len(p["text"]), ex.CHUNK)
            self.assertTrue(
                p["text"].endswith(("\n", " ", "\t")),
                f"Chunk ended mid-word: {p['text'][-30:]!r}",
            )

    def test_intake_limits_large_profile_and_invalid_profile(self):
        self.put("one.txt", "First note.")
        self.put("two.txt", "Second note.")
        with mock.patch.object(intake, "MAX_ENTRIES", 1):
            with self.assertRaises(IntakeError):
                list(iter_documents(self.root, "Std", profile="standard"))
            docs = list(iter_documents(self.root, "Big", profile="large"))
            self.assertEqual(len(docs), 2)
        with self.assertRaises(IntakeError):
            list(iter_documents(self.root, "Bad", profile="unknown"))


if __name__ == "__main__":
    unittest.main()

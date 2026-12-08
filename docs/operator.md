# Operator guide

## Scope it first

Use Linux and Python 3.11+ with SQLite FTS5. Run as an unprivileged user. Make a case directory on private local storage **outside** the repository, source tree, and model cache. The CLI creates it mode 0700 with `init`; it refuses an existing target. Inputs are a frozen, approved folder and its subfolders. In normal operation mount it read-only. Keep a copy of the original delivery separate from the searchable derivative. A file and its referenced DAT row can both be catalogued. Counts of records do not equal the number of unique legal documents or pages.

## From delivery to search

1. Initialize a case once: `discovery-weave init --case "$CASE"` (its parent already exists).
2. Preserve the delivered folder structure. Assign a stable production label; do not rename conflicting files into a single flat folder. For loose files: `discovery-weave add --case "$CASE" --production P01 --root "$DELIVERY"`.
3. For a second production, use a new label, even if filenames or Bates repeat. `discovery-weave add --case "$CASE" --production P02 --root "$SUPPLEMENT" --text-mode path` is appropriate when the ambiguous DAT text column is a sidecar reference. Use `--text-mode inline` only when it contains the actual wording. Do not guess from a filename extension: prose can look like a filename. Use one unambiguous profile per delivery. A malformed or ambiguous schema must not partly publish a delivery.
4. Inspect the returned counts and `status`. Search by production as well as across productions and open material passages. Distinguish supplied OCR, native text and catalog metadata. A document-level sidecar does not establish which image page contains a sentence; a Bates range is not a page citation.
5. An unchanged replay with the same label and stable identity is a no-op. An explicitly supplied shorter correction replaces the former passages for that occurrence. Omitted documents survive an additive update. Don't use a changed or incomplete folder as a silent whole-production replacement. A citation to removed text is no longer current; do not substitute a different passage under its ID.
6. For meaning-based search, add `--model-dir` at intake or backfill with `embed`. Inspect vector coverage before treating a semantic miss as meaningful; do not mix models in one vector space. No chat model is required to build either index.

For a load file, start with its **header**. The reader needs a document ID (`DOCID`, for example) or beginning Bates (`BEGBATES`). A `TEXTPATH` such as `TEXT\notice.txt` references a text file; `INLINETEXT` carries wording. `Extracted Text` alone does not say which meaning was intended. DAT can use comma, tab, or the DC4 separator with thorn quotes. Common BOM-tagged Unicode files, UTF-8 and Windows-1252 are supported. A relative reference must identify exactly one admitted file relative to the delivery root or the DAT's parent; absolute drive paths, unsafe or ambiguous matches are not guessed. Keep leading zeroes in all identifiers. Parent/family fields are carried as supplied, not inferred. For an unsupported header/path scheme, develop and test a mapping on invented records first. Do not point the reader at a wider share to make paths resolve.

## Reopen a result in Python

For a Python program on the same machine, run this after the README example, with `work` still set:

```sh
CASE="$work/case" python - <<'PY'
import os
from pathlib import Path
from discovery_weave.store import CaseIndex

with CaseIndex(Path(os.environ['CASE']) / 'case.sqlite3', readonly=True) as index:
    record = index.bates('DEMO0001', production='SUPPLEMENT')['results'][0]
    passage = index.read(record['first_passage_id'])
    assert passage and passage['document_id'] == record['document_id']
    assert 'Friday' in passage['text']
    print(passage['production'], passage['locator'], passage['text'], sep='\n')
PY
```

## Coverage and non-goals

TXT, EML, supported Office containers, and native PDF text (optional `pypdf`) go through local readers. DAT describes logical documents; seven-column OPT describes image page breaks and paths. A text sidecar can make a document searchable even when the image file itself is not extracted. Missing links, ambiguous records, unsupported files and a missing PDF dependency must be visible as limitations. This is **not** blanket Relativity compatibility. Check the actual adapter/tests before making a format claim. No built-in OCR engine, transcription pipeline, mailbox/attachment recursion, automatic redaction, full-page viewer, comprehensive litigation hold, or original-document download service. Do not infer absent evidence from material that was not indexed.

Keyword and semantic rankings are bounded. Use literal scans for particular wording and inspect their declared passage/continuity scope and completion; even a complete in-scope negative cannot exclude synonyms or missing text. A reopened excerpt identifies what the extraction produced, not authenticity, privilege or legal significance. Check the original before relying on the evidence.

## Format and size limits in this release

Use this first release for a bounded pilot, not as a replacement for a large-case review engine. The reader allows 25,000 directory entries and 256 MiB of cumulative source reads per delivery (including repeated referenced sidecars). Files beyond 16 MiB and PDFs over 400 pages are not fully indexed. A delivery-wide limit or invalid load-file schema aborts the transaction; unsupported/held individual inputs are catalogued where the reader can safely do so. Keep production boundaries intact rather than arbitrarily splitting a DAT/OPT family across folders to evade a limit. Opening a larger fixture, raising a constant, or finishing a keyword query is not a production-size capacity test.

| Input | Searchable material and important limits |
|---|---|
| TXT/Markdown, HTML | Extracted text with document/chunk locators. HTML is static text, not a rendered page. |
| EML | Eligible MIME body; attachments are not recursively extracted. A header-only message is not a body. |
| DOCX / XLSX / CSV / TSV | Native Word main-body paragraphs/tables; stored spreadsheet cell values or available formula caches; delimited cells. No Office rendering, macro execution or formula recalculation. Hidden cells may be in scope. |
| PDF | Native text by page with the optional PDF dependency. Blank/scanned pages are not automatic OCR. |
| DAT + OPT | Header-bearing DAT; explicit paths vs inline text, exact Bates spelling. OPT links require unambiguous document boundaries. A linked TIFF/image is not itself searchable text. |
| Other files | Catalogued as unsupported where applicable; do not treat a missing hit as a negative finding. |

Literal search is case-sensitive within each indexed passage (not across passage boundaries). `scan_complete` describes the scan; `complete` means the returned page contains all matched passages. Inspect `matched_passages` and `next_offset`; a result limit is not a scan limit. To enumerate later pages, call the Python method `index.literal(phrase, offset=next_offset)` without intervening writes. Semantic ranking scans the stored vectors locally and is not optimized or benchmarked for millions of passages.

## Recovery and separation

Each case has its own SQLite file, containing both text and optional vectors, and its own optional tool token. Stop writers and close reader processes before an ordinary filesystem backup of the complete case directory including SQLite companion files; use approved encryption and retention. Restore into a new private directory, not over newer work. With only fictional data first, verify counts, a known old and new passage, an absent term and any semantic index before switching an application to a restored copy. Keep originals and the encoder revision separately: index backup is not backup of originals. One local operator and serialized writes are the reference workflow; concurrent review-fleet capacity has not been established. Do not place the writable database on a shared network filesystem merely because originals live on a share.

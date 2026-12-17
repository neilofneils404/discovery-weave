# Operator guide

## Scope it first

Use Linux and Python 3.11+ with SQLite FTS5. Run as an unprivileged user. Make a case directory on private local storage **outside** the repository, source tree, and model cache. The CLI creates it mode 0700 with `init`; it refuses an existing target. Inputs are a frozen, approved folder and its subfolders. In normal operation mount it read-only. Keep a copy of the original delivery separate from the searchable derivative. A file and its referenced DAT row can both be catalogued. Counts of records do not equal the number of unique legal documents or pages.

## From delivery to search

1. **One-command path:** `discovery-weave ingest --case "$CASE" --production P01 --root "$DELIVERY"` initializes a new private `0700` case directory (or opens an existing one), ingests the approved folder, optionally builds vectors (resumable via `--checkpoint`), and creates an exclusive `0600` `tool-token` if missing.
2. **Step-by-step path:** Initialize once with `discovery-weave init --case "$CASE"`, then add deliveries one at a time with `discovery-weave add --case "$CASE" --production P01 --root "$DELIVERY"`. Preserve the delivered folder structure and assign a stable production label; do not rename conflicting files into a single flat folder.
3. For a second production, use a new label, even if filenames or Bates repeat. `discovery-weave add --case "$CASE" --production P02 --root "$SUPPLEMENT" --text-mode path` is appropriate when the ambiguous DAT text column is a sidecar reference. Use `--text-mode inline` only when it contains the actual wording. Do not guess from a filename extension: prose can look like a filename. Use one unambiguous profile per delivery. A malformed or ambiguous schema must not partly publish a delivery.
4. Inspect coverage with `discovery-weave report --case "$CASE" --list-gaps` (or `--json`) and `status`. Gap listings include private titles, identifiers and fixed diagnostic fields (`reason`, `opt_unresolved`, `opt_missing_images`, `native_missing`, `pages_without_native_text`, `pages_failed`). Search by production, custodian, or document ID (`--production`, `--custodian`, `--document-id`) and open material passages with context (`read PASSAGE_ID --before 1 --after 1`) or sequentially (`document DOCUMENT_ID`). Distinguish supplied OCR, native text and catalog metadata. A document-level sidecar does not establish which image page contains a sentence; a Bates range is not a page citation.
5. An unchanged replay with the same label and stable identity is a no-op. An explicitly supplied shorter correction replaces the former passages for that occurrence. Omitted documents survive an additive update. Don't use a changed or incomplete folder as a silent whole-production replacement. A citation to removed text is no longer current; do not substitute a different passage under its ID.
6. For meaning-based search, pass `--model-dir` (built-in CPU encoder) or `--embed-url` + `--embed-model` (local Ollama/vLLM/llama.cpp `/v1/embeddings` server) to `ingest`, `add`, or `embed --checkpoint 16`. Inspect vector coverage before treating a semantic miss as meaningful; do not mix encoders in one vector space. No chat model is required to build either index.

### Page through extraction gaps

```sh
discovery-weave report --case "$CASE" --list-gaps
# If the first page shows more entries, follow its suggested offset.
discovery-weave report --case "$CASE" --list-gaps --offset 50 --json
```

Each page holds up to 50 records, grouped by status in this order — partial, metadata only, unsupported, held, failed, then headers only. JSON keeps the `gaps` array and adds `gap_page` with `total`, `offset`, `returned`, `next_offset` and `complete`. Start at zero and follow `next_offset` until it is null. `complete` means one page contains the whole list. A final page of a longer list still has `complete: false`. Keep the case unchanged while paging. Restart at zero if the case changes. Keep all listings private. Check vector coverage separately.

### Intake details

Intake works natively on Linux overlay filesystems (such as Docker container layers) by verifying Linux mount IDs (`mnt_id`) alongside device numbers while still blocking true mount crossings, symlinks, FIFOs, sockets, and devices.

For a load file, start with its **header**. The reader needs a document ID (`DOCID`, for example) or beginning Bates (`BEGBATES`). A `TEXTPATH` such as `TEXT\notice.txt` references a text file; `INLINETEXT` carries wording. `Extracted Text` (or custom `ambiguous_text_headers`) alone does not say which meaning was intended. DAT can use comma, tab, pipe, or the DC4 separator with thorn quotes. Common BOM-tagged Unicode files, UTF-8 and Windows-1252 are supported (or configured explicitly in a dialect). Built-in `--dialect` profiles (`default`, `ipro-lfp`, `pipe-dat`) and custom JSON configs via `--dialect-file` (kept outside `--root`; inspect built-ins and generate a starter JSON with `discovery-weave dialects [--template]`) can map custom headers, delimiters, encodings, IPRO `.lfp` or delimited page maps, `strip_path_prefixes`, and extra relative `text_roots`/`native_roots`/`image_roots`. A reference still must resolve unambiguously inside the approved folder with no `..` traversal or unstripped drive paths. Keep leading zeroes in all identifiers. Parent/family fields are carried as supplied, not inferred. Test custom mappings on invented records first; never point the reader at a wider share to make paths resolve.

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

TXT, EML, SRT/VTT transcripts, supported Office containers, delimited tables, and native PDF text (optional `pypdf`) go through local readers. Long prose units split on paragraph, newline, sentence, or whitespace boundaries (preserving exact character spans) rather than cutting mid-word. DAT describes logical documents; seven-column OPT describes image page breaks and paths. A text sidecar can make a document searchable even when the image file itself is not extracted. Missing links, ambiguous records, unsupported files and a missing PDF dependency must be visible as limitations. This is **not** blanket Relativity compatibility. Check the actual adapter/tests before making a format claim. No built-in OCR engine, audio transcription pipeline, mailbox/attachment recursion, automatic redaction, full-page viewer, comprehensive litigation hold, or original-document download service. Do not infer absent evidence from material that was not indexed.

Keyword and semantic rankings are bounded. Use literal scans for particular wording and inspect their declared passage/continuity scope and completion; even a complete in-scope negative cannot exclude synonyms or missing text. A reopened excerpt identifies what the extraction produced, not authenticity, privilege or legal significance. Check the original before relying on the evidence.

## Format and size limits in this release

Use `--profile standard` (default) for bounded deliveries or `--profile large` for heavier discovery productions. A delivery-wide limit or invalid load-file schema aborts the transaction; unsupported/held individual inputs are catalogued where the reader can safely do so. Keep production boundaries intact rather than arbitrarily splitting a DAT/OPT family across folders to evade a limit.

| Budget | `--profile standard` (default) | `--profile large` |
|---|---:|---:|
| Directory entries | 25,000 | 250,000 |
| Cumulative source reads | 256 MiB | 4 GiB |
| Single source file, including each control file | 16 MiB | 128 MiB |
| PDF pages / timeout / child RAM | 400 pages / 12s / 512 MiB | 2,000 pages / 60s / 1 GiB |
| Combined control files | 32 MiB | 256 MiB |
| Combined control data rows | 50,000 | 250,000 |
| Physical non-control files plus logical DAT rows | 50,000 | 250,000 |
| Extracted characters across passages | 134,217,728 | 1,073,741,824 |
| Passages | 250,000 | 1,000,000 |

These are simultaneous limits per intake. The standard DAT parser also counts the header against 50,000 rows in an individual DAT. See [capacity planning](capacity.md) for examples, additional format limits, benchmark instructions and the distinction between one delivery and the cumulative case.

| Input | Searchable material and important limits |
|---|---|
| TXT/Markdown, HTML | Extracted text with document/chunk locators split cleanly on paragraph/sentence boundaries. HTML is static text, not a rendered page. |
| SRT / VTT transcripts | Timecoded cue segments (`transcript HH:MM:SS.mmm-HH:MM:SS.mmm`), stripping formatting tags and converting WebVTT `<v Speaker>` tags. Malformed transcripts are marked `failed`. |
| EML | Eligible MIME body; attachments are not recursively extracted. A header-only message is not a body. |
| DOCX / XLSX / CSV / TSV | Native Word main-body paragraphs/tables; XLSX and CSV/TSV are indexed **by row** (`row N` or `sheet Name row N (A2..D2)`), keeping multi-column records searchable together and preserving leading zeroes. No Office rendering, macro execution or formula recalculation. Hidden cells may be in scope. |
| PDF | Native text by page with the optional PDF dependency. Blank/scanned pages are counted in `coverage_gaps` (`pdfs_with_unextracted_pages`); there is no automatic OCR. |
| DAT + OPT / LFP | Header-bearing DAT (comma, tab, DC4, or custom `--dialect` / `--dialect-file`); explicit paths vs inline text, exact Bates spelling. OPT, IPRO `.lfp`, or delimited page maps require unambiguous document boundaries. A linked TIFF/image is not itself searchable text. |
| Other files | Catalogued as `unsupported` and summarized by extension in `report`; do not treat a missing hit as a negative finding. |

Literal search supports both exact case-sensitive (`instr`) and Unicode case-insensitive (`--ignore-case` / `case_sensitive=False`) scans within each indexed passage (not across passage boundaries). `scan_complete` describes the scan; `complete` means the returned page contains all matched passages. Inspect `matched_passages` and `next_offset`; a result limit is not a scan limit. Semantic ranking uses vectorized NumPy scoring when installed (without importing NumPy for lexical commands).

## Recovery and separation

Each case has its own SQLite file, containing both text and optional vectors, and its own optional tool token. Stop writers and close reader processes before an ordinary filesystem backup of the complete case directory including SQLite companion files; use approved encryption and retention. Restore into a new private directory, not over newer work. With only fictional data first, verify counts, a known old and new passage, an absent term and any semantic index before switching an application to a restored copy. Keep originals and the encoder identity separately: index backup is not backup of originals. One local operator and serialized writes are the reference workflow; concurrent review-fleet capacity has not been established. Do not place the writable database on a shared network filesystem merely because originals live on a share.

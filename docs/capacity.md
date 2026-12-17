# How large a production can I import?

A production is one delivery. A case can hold many deliveries. Size each delivery against **all** the [intake limits](operator.md#format-and-size-limits-in-this-release) and size search against the **entire case**. The first limit reached determines what fits.

| Per import | Standard | Large |
|---|---:|---:|
| Total source reads, including repeated reads | 256 MiB | 4 GiB |
| Physical files other than controls plus logical DAT rows | 50,000 | 250,000 |
| Passages | 250,000 | 1,000,000 |
| PDF pages per file | 400 | 2,000 |

These are ceilings in the importer. They give no guarantee that a machine can finish extraction, that every page has text, or that searches will meet a deadline.

## Estimate before importing

- **Count how the files are packaged.** A delivery of one TIFF per page, ten pages per document, one TXT sidecar and one DAT row per document uses 12 catalog records per document. It also uses 11 control rows with one OPT row per page. The Large record budget alone permits at most 20,833 such documents. Counting 250,000 unique documents here would overstate capacity by a factor of twelve.
- **Count text and reads separately from disk usage.** The TXT file in this example can contribute passages both as a loose file and as a DAT reference. Its bytes can count twice. Image files can occupy disk and count as entries without being read for text. The toolkit has no built-in OCR.
- **Count passages after extraction.** One CSV row can produce one or more passages. Prose can split at up to 2,400 characters per passage. A case averaging ten passages per document would reach one million passages at 100,000 documents if no earlier limit applied. A single CSV with 200,001 nonempty, one-passage rows would exceed the Large per-file passage limit of 200,000. Standard allows 20,000 passages per file for this reader. Office archives also have independent expanded-size and member limits.
- **Inspect what actually became searchable.** A delivery-wide limit rolls back the text import. Individual files can be held or only partially extracted in an otherwise successful import. [Page through all extraction gaps](operator.md#page-through-extraction-gaps) and check eligible, embedded and missing passages. An `ingest` operation commits the text before optional embedding. After an interruption, resume with `embed` and the same encoder. Serialize writes and let the current backfill finish before changing the case.
- **Keep legitimate delivery boundaries.** Give each supplement a separate production label. Do not cut a DAT/OPT family apart to meet a budget. Replaying the same production label updates matching records, and omitted records remain. Verify corrections and coverage before relying on old citations.

## What sets search latency?

The SQLite implementation scores every vector within the selected scope for semantic ranking. Hybrid ranking does this plus keyword retrieval. Even a request for a single result can scan the entire case. At 384 float32 values per passage, one million passages contain about 1.43 GiB of numeric coordinates alone. The database also holds text, metadata and indexes. Working memory and physical disk reads depend on the machine, cache and workload.

Ranked search returns at most 40 passages via [HTTP or MCP](tools.md), 100 via the CLI or 200 via Python per call. Check `effective_mode` for fallback and inspect vector coverage. A ranked miss cannot prove absence. To look for exact wording, inspect the literal scan's completion and page through matches. It searches within passage boundaries.

## Measure on your machine

Install the package as described in the [quickstart](../README.md). From the checkout, start small and increase one step at a time. The benchmark takes no case path. It creates a disposable fictional delivery and SQLite database under the system temporary directory. Allow at least 4 GiB of free scratch space and enough RAM if using a memory-backed filesystem for the largest run.

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python scripts/benchmark.py --passages 10000
python scripts/benchmark.py --passages 100000
python scripts/benchmark.py --passages 1000000
```

The [benchmark](../scripts/benchmark.py) imports short CSV rows, writes artificial 384-dimensional vectors through the normal checkpointed backfill, searches for a planted match at the end and verifies that its citation reopens. It times the search call separately from the follow-up citation check. NumPy accelerates numeric scoring when installed. Without it, the pure Python scan may be much slower. No model download or inference occurs.

### Example run on one workstation

Linux on WSL2, memory-backed temporary storage, Intel Core Ultra 5 235H, Python 3.14.4, SQLite 3.46.1, NumPy 2.5.4. Each row represents an independent import and one reader. Times are medians of five warm searches for the same match after one warmup per mode.

| Passages | Database MiB | Text import | Numeric backfill | Semantic search | Hybrid search |
|---:|---:|---:|---:|---:|---:|
| 10,000 | 23.4 | 0.08 s | 1.01 s | 0.030 s | 0.031 s |
| 100,000 | 233.6 | 1.16 s | 10.99 s | 0.265 s | 0.233 s |
| 1,000,000 | 2,336.4 | 11.22 s | 101.90 s | 2.240 s | 2.247 s |

At one million passages the five semantic searches took 2.21–2.51 seconds. The fixture has short, regular rows and a unique target. Real extraction, model encoding, cold disk access, mixed questions, HTTP transport and generated answers can add substantial time. These figures measure the mechanics of ranking and reopening a planted match. They establish neither language quality nor a supported user count.

## Decide whether to use it

The reference workflow is one operator, one case at a time and serialized writes. For a pilot, agree on a time budget for an import, a typical question and a restore. Use invented material with realistic sizes, scanned pages, missing text, corrections and supplements. Check known hits and misses, revoked access in the front end, reopened citations, peak memory, free disk and recovery from an isolated backup. Run a separate [real encoder check](semantic.md) before evaluating meaning-based results. If multiple reviewers are required, measure their actual concurrency on an isolated setup before committing to a service level.

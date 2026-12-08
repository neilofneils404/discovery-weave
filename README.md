# Discovery Weave

Turn a folder of discovery into a local, citable SQLite index that an attorney, a Python script, or a locally hosted language model (via Ollama, vLLM, Open WebUI, or any MCP/OpenAPI client) can search. Handle loose files, timecoded transcripts (`.srt`/`.vtt`), row-grouped spreadsheets, native PDFs, and productions with DAT document records, OPT page maps, and supplied text. Add new deliveries without uploading the case to a cloud service or rebuilding earlier productions.

**Linux · Python 3.11+ · MIT · no model required for keyword or exact search.** The reference store is SQLite with FTS5 and optional on-disk vectors (with lazy NumPy acceleration when installed). It needs no separate database server. Search results identify the production, document, and exact passage you can reopen with surrounding context. For larger cases use `--profile large` (up to 128 MiB per file, 2,000 PDF pages, 4 GiB cumulative reads per delivery). See [format support and limits](docs/operator.md#format-and-size-limits-in-this-release) before importing. Do not assume every document, scanned image, or load-file dialect was extracted.

## Try it with invented records

```sh
git clone https://github.com/neilofneils404/discovery-weave.git
cd discovery-weave
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[pdf]'
python scripts/smoke.py
```

Or go from an approved folder to a ready-to-serve case in one command:

```sh
work=$(mktemp -d)
discovery-weave demo "$work/input"
discovery-weave ingest --case "$work/case" --production FIRST --root "$work/input/first"
discovery-weave add --case "$work/case" --production SUPPLEMENT --root "$work/input/supplement" --text-mode path
discovery-weave report --case "$work/case" --list-gaps
discovery-weave search --case "$work/case" 'shuttle'
discovery-weave bates --case "$work/case" DEMO0001
discovery-weave literal --case "$work/case" --ignore-case 'EAST ENTRANCE'
```

Ask what changed: Tuesday at the north gate was the original plan; the supplement says Friday at the east entrance. Neither document establishes who received the correction. Reopen a result with context using `discovery-weave read --case "$work/case" PASSAGE_ID --before 1 --after 1`, or browse sequentially with `discovery-weave document --case "$work/case" DOCUMENT_ID`.

## Choose a search route

| Need | Use |
|---|---|
| Words, case-insensitive/exact phrases, Bates lookups, or document browsing | Python, CLI, OpenAPI HTTP, or MCP (`discovery-weave mcp`); base install works offline with zero ML dependencies. |
| Semantic or hybrid search with built-in CPU encoder | Install `.[semantic]`, run `discovery-weave model install "$MODEL_DIR"`, then `embed --model-dir "$MODEL_DIR"`. See [semantic setup](docs/semantic.md). |
| Semantic search using your existing Ollama / vLLM / llama.cpp embedding server | Pass `--embed-url http://127.0.0.1:11434/v1 --embed-model YOUR_MODEL` (resumable with `--checkpoint`). See [semantic setup](docs/semantic.md). |
| An assistant (Open WebUI, vLLM/Ollama client, or MCP host) | Use `discovery-weave serve` (OpenAPI `/openapi.json` + MCP `/mcp` with Bearer auth) or `discovery-weave mcp` (stdio). See [tools](docs/tools.md). |
| Another delivery, coverage gaps, or large productions | Use `--profile large` and inspect `report --list-gaps`. Follow the [operator guide](docs/operator.md). |

For real work, use an access-controlled, read-only input folder whose **entire contents** are approved for the same audience. An unlisted loose file beside a DAT is still a file in scope. Do not include excluded natives, an unredacted version, internal notes or alternate OCR and expect the load file to hide them. Header-only, metadata-only, missing text, and a ranked miss are not findings about what happened. Never submit real or redacted discovery to this project or a hosted coding agent.

## Develop it

GitHub Actions are not active in this starter. Run the local checks below. The [CI templates](ci/README.md) are included for maintainers who choose to enable them later; no hosted pass is implied.

Start with [AGENTS.md](AGENTS.md), [contributing](CONTRIBUTING.md), [security](SECURITY.md) and the [roadmap](docs/roadmap.md). `make test` runs fictional regression tests; `make smoke` exercises the real CLI; `make semantic-smoke MODEL_DIR=/path/to/model` additionally exercises the real local CPU encoder. See the [MIT license](LICENSE). The project does not redistribute third-party models or depend on an office's accounts, hardware or file shares.

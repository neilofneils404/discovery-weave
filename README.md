<p align="center">
  <img src="assets/logo.svg" alt="Discovery Weave" width="480">
</p>

**Give your local AI the tools to search discovery, follow leads, and explain what it found with citations.**

**Using Open WebUI in your office?** Try [Weave Reader](docs/office-assistant.md), an optional assistant for a dedicated, locally hosted workspace. Reviewers can ask what arrived, compare a supplement and reopen cited passages from a saved chat. The [single-file tool](examples/openwebui_tool.py) rechecks access for each lookup. Start with the fictional rehearsal and verify your own model, source cards and denied-access cases before relying on the integration.

Keep the local LLM and front end you already run (Ollama, vLLM, llama.cpp, Open WebUI, or any MCP/OpenAPI client). Discovery Weave indexes an approved folder of discovery locally into a private SQLite database (`case.sqlite3`) and gives your model strictly read-only tools to search by **meaning or exact wording**, look up Bates numbers, browse surrounding passages, inspect what failed to extract, and show you the exact passage behind every answer.

> Ask questions a plain keyword box can't answer—*"What do the records say about this witness or company, what changed after the supplemental production, and which files still have unextracted pages?"*—and get an answer grounded in the exact production, document, Bates range, timestamp, or passage you can reopen and verify.

**Linux · Python 3.11+ · MIT · zero cloud fallbacks.** Handles loose files, timecoded transcripts (`.srt`/`.vtt`), row-grouped spreadsheets (`CSV`/`TSV`/`XLSX`), native PDFs, HTML, EML, DOCX, and productions with DAT/OPT load files. Add new productions anytime without uploading the case or rebuilding earlier deliveries. Use `--profile large` for heavier productions (up to 128 MiB per file, 2,000 PDF pages, 4 GiB cumulative reads per delivery). See [format support and limits](docs/operator.md#format-and-size-limits-in-this-release) before importing.

**How much fits?** Standard accepts at most 250,000 passages per import. Large accepts at most 1,000,000. Other limits may apply first. One document with ten page images and a text sidecar can consume twelve catalog records. See [sizing examples and the local benchmark](docs/capacity.md) before planning a deployment.

<p align="center">
  <img src="assets/how-it-works.jpg" alt="How Discovery Weave works: 1. Ask in plain English, 2. Your local AI searches by meaning and exact wording and brings related records together, 3. Review cited excerpts and check the original file separately. A search can miss records; no match does not mean it didn't happen." width="760">
</p>

## Quickstart: index discovery and wire up your local AI

### 1. Install and run the offline self-check

```sh
git clone https://github.com/neilofneils404/discovery-weave.git
cd discovery-weave
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[pdf]'          # add ',semantic' if using the built-in CPU encoder
python scripts/smoke.py
```

### 2. Index a fictional delivery (with semantic search ready)

Generate the invented observatory demo, index both deliveries into one private case directory, and inspect coverage gaps. `ingest` creates the private case directory **and** generates the private `tool-token` automatically—no separate `init` or `keygen` needed.

Pick **one** embedding path if you want meaning-based (`semantic` / `hybrid`) search alongside keyword, literal, and Bates tools:

- **Option A — Use your existing Ollama / vLLM / llama.cpp embedding server** (zero extra Python dependencies):

  ```sh
  work=$(mktemp -d)
  discovery-weave demo "$work/input"

  discovery-weave ingest --case "$work/case" --production FIRST --root "$work/input/first" \
    --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
  discovery-weave ingest --case "$work/case" --production SUPPLEMENT --root "$work/input/supplement" \
    --text-mode path --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
  ```

- **Option B — Use the built-in offline CPU encoder** (requires `pip install '.[pdf,semantic]'`):

  ```sh
  MODEL_DIR="$HOME/.local/share/discovery-weave/minilm-l6-v2-int8"
  discovery-weave model install "$MODEL_DIR"

  work=$(mktemp -d)
  discovery-weave demo "$work/input"

  discovery-weave ingest --case "$work/case" --production FIRST --root "$work/input/first" \
    --model-dir "$MODEL_DIR"
  discovery-weave ingest --case "$work/case" --production SUPPLEMENT --root "$work/input/supplement" \
    --text-mode path --model-dir "$MODEL_DIR"
  ```

*(For keyword/exact/Bates search only, run the same `ingest` commands without `--embed-url` or `--model-dir`; you can backfill vectors anytime later with `discovery-weave embed`.)*

Check what was indexed and what could not be extracted:

```sh
discovery-weave report --case "$work/case" --list-gaps
```

### 3. Connect your local AI and inspect citations

Your model receives strictly read-only tools (`weave_search`, `weave_literal`, `weave_bates`, `weave_read` with neighbor context, `weave_document`, `weave_documents`, `weave_status`) scoped to `$work/case`.

- **Ask your local tool-capable model directly from the terminal** (works with Ollama, vLLM, llama.cpp, etc.):

  ```sh
  python examples/ask_local.py --case "$work/case" \
    --base http://127.0.0.1:11434/v1 --model YOUR_MODEL_ID \
    --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
  # (or pass --model-dir "$MODEL_DIR" for Option B; omit both for keyword-only)
  ```

  Ask: *"When and where does the shuttle leave, and did anything change?"* The tool loop forces the model to cite returned source labels (`[S1]`, `[S2]`) and prints the exact reopened passages behind the answer (Tuesday at the north gate in `FIRST`, updated to Friday at the east entrance in `SUPPLEMENT`).

- **Open WebUI / OpenAPI / Streamable HTTP MCP server** (uses the `tool-token` already created by `ingest`):

  ```sh
  discovery-weave serve --case "$work/case" --port 8765 \
    --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
  ```

  Point Open WebUI (or any OpenAPI/MCP client) at `http://127.0.0.1:8765` (`/openapi.json` or `/mcp`) with the Bearer token from `"$work/case/tool-token"`. See [tools](docs/tools.md) for Docker internal-network setup and stdio MCP (`discovery-weave mcp`).

### 4. Direct CLI search (optional)

```sh
discovery-weave search --case "$work/case" --mode hybrid 'When does the bus leave?' \
  --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
discovery-weave bates --case "$work/case" DEMO0001
discovery-weave literal --case "$work/case" --ignore-case 'EAST ENTRANCE'
discovery-weave read --case "$work/case" PASSAGE_ID --before 1 --after 1
```

## Choose a search route

| Need | Use |
|---|---|
| Connect Open WebUI, Ollama, vLLM, or any MCP/OpenAPI client | `discovery-weave serve` (OpenAPI `/openapi.json` + MCP `/mcp`), `discovery-weave mcp` (stdio), or `examples/ask_local.py`. See [tools](docs/tools.md). |
| Semantic + hybrid search via your local embedding server | Pass `--embed-url` + `--embed-model` to `ingest`, `embed`, `search`, `serve`, `mcp`, or `ask_local.py`. See [semantic setup](docs/semantic.md). |
| Semantic + hybrid search via the built-in CPU encoder | Install `.[semantic]`, run `discovery-weave model install "$MODEL_DIR"`, and pass `--model-dir "$MODEL_DIR"`. See [semantic setup](docs/semantic.md). |
| Exact wording, Bates lookups, or keyword search (no ML needed) | Base install works offline with zero ML dependencies (`search`, `literal --ignore-case`, `bates`, `document`). |
| Larger productions or coverage audits | Add `--profile large` to `ingest`/`add`, and inspect `discovery-weave report --list-gaps`. See the [operator guide](docs/operator.md). |

For real work, use an access-controlled, read-only input folder whose **entire contents** are approved for the same audience. An unlisted loose file beside a DAT is still a file in scope. Do not include excluded natives, an unredacted version, internal notes or alternate OCR and expect the load file to hide them. Header-only, metadata-only, missing text, and a ranked miss are not findings about what happened. Never submit real or redacted discovery to this project or a hosted coding agent.

## Develop it

GitHub Actions are not active in this starter. Run the local checks below. The [CI templates](ci/README.md) are included for maintainers who choose to enable them later; no hosted pass is implied.

Start with [AGENTS.md](AGENTS.md), [contributing](CONTRIBUTING.md), [security](SECURITY.md) and the [roadmap](docs/roadmap.md). `make test` runs fictional regression tests; `make smoke` exercises the real CLI; `make semantic-smoke MODEL_DIR=/path/to/model` additionally exercises the real local CPU encoder. See the [MIT license](LICENSE). The project does not redistribute third-party models or depend on an office's accounts, hardware or file shares.

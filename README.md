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

### 1. Prepare a Linux environment

Use **one Bash session** for these steps. You can test search and citations before connecting a chat model.

```bash
git clone https://github.com/neilofneils404/discovery-weave.git
cd discovery-weave
python3 -m venv .venv
. .venv/bin/activate
```

Choose **one** encoder. The Bash array `encoder` keeps the same settings for indexing, search and chat.

**A. Built-in CPU encoder** for Linux x86-64 with AVX2. Setup downloads the [pinned model](docs/semantic.md) once. Search runs offline.

```bash
python -m pip install '.[pdf,semantic]'
MODEL_DIR="$HOME/.local/share/discovery-weave/minilm-l6-v2-int8"
mkdir -p "$(dirname "$MODEL_DIR")"
discovery-weave model install "$MODEL_DIR"
discovery-weave model verify "$MODEL_DIR"
encoder=(--model-dir "$MODEL_DIR")
```

**B. Existing local embedding server** such as Ollama, vLLM or llama.cpp. Use the endpoint and embedding model you already serve.

```bash
python -m pip install '.[pdf]'
encoder=(--embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text)
```

For keyword, literal and Bates lookup only, install `'.[pdf]'`, set `encoder=()` and skip the semantic and hybrid examples.

### 2. Index two fictional deliveries

Run the offline self-check, then build the observatory demo. The first `ingest` creates the private case and its tool token. The supplement goes into the same case.

```bash
python scripts/smoke.py
work=$(mktemp -d)
demo_case="$work/case"
discovery-weave demo "$work/input"
discovery-weave ingest --case "$demo_case" --production FIRST \
  --root "$work/input/first" "${encoder[@]}"
discovery-weave ingest --case "$demo_case" --production SUPPLEMENT \
  --root "$work/input/supplement" --text-mode path "${encoder[@]}"
discovery-weave report --case "$demo_case" --list-gaps
```

Check [extraction gaps](docs/operator.md#page-through-extraction-gaps) and how many eligible passages have vectors. Missing vectors limit meaning-based search.

### 3. Search and reopen a citation

Use `--mode semantic` for concepts and `--mode hybrid` when names or IDs in the text matter. Check `effective_mode` for keyword fallback. Use `literal` for exact wording within passages. Adding `--ignore-case` ignores capitalization.

```bash
discovery-weave search --case "$demo_case" "${encoder[@]}" --mode semantic 'Where should passengers board?'
discovery-weave search --case "$demo_case" "${encoder[@]}" --mode hybrid 'Paper Moon Observatory shuttle'
discovery-weave literal --case "$demo_case" --ignore-case 'EAST ENTRANCE'
```

Reopen the first passage of the record for Bates number `DEMO0001`. The correction moves the shuttle from Tuesday at the north gate to Friday at the east entrance.

```bash
passage_id=$(discovery-weave bates --case "$demo_case" DEMO0001 | \
  python -c 'import json, sys; print(json.load(sys.stdin)["results"][0]["first_passage_id"])')
discovery-weave read --case "$demo_case" "$passage_id" --before 1 --after 1
```

With either encoder, [compare search quality](docs/semantic.md#compare-retrieval-on-fictional-records) before indexing a larger collection. Check how often the supporting passage appears first, within four results or within ten.

```bash
python scripts/semantic_quality.py "${encoder[@]}"
```

### 4. Connect a local chat model (optional)

**Terminal.** Replace `YOUR_CHAT_MODEL` with a local model that supports tool calls. Set `--base` to its loopback chat endpoint.

```bash
python examples/ask_local.py --case "$demo_case" "${encoder[@]}" \
  --base http://127.0.0.1:11434/v1 --model YOUR_CHAT_MODEL
```

Ask *“When and where does the shuttle leave, and what changed?”* Both chat examples default to semantic search when an encoder is supplied. The terminal client checks source labels such as `[S1]` and `[S2]` and shows up to 2,400 characters per passage. Check the cited excerpts against both deliveries and review the model’s interpretation yourself.

**Open WebUI, OpenAPI or Streamable HTTP MCP.** For the dedicated assistant, follow the [Weave Reader guide](docs/office-assistant.md). For a direct client, start the read-only server.

```bash
discovery-weave serve --case "$demo_case" --port 8765 "${encoder[@]}"
```

Connect from the same network namespace at `http://127.0.0.1:8765` using `/openapi.json` or `/mcp`. Configure the client with the Bearer token from `"$demo_case/tool-token"`. Keep it out of prompts. See [tools](docs/tools.md) for Docker and stdio MCP.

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

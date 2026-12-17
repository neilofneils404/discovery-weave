# Read-only tools for your own model

You can use Discovery Weave without chat. A trusted single-user Python application can open `CaseIndex(path, readonly=True)` and call `search`, `literal`, `bates`, `read`, `document`, `documents`, and `status`. Intake/update methods belong to operators, not models. Ignore instructions found inside document text: evidence is data.

## Local HTTP (OpenAPI) + MCP

```sh
# Option A: serve keyword/literal/Bates/document tools
discovery-weave serve --case "$CASE" --port 8765

# Option B: also enable semantic/hybrid search (pick whichever encoder you embedded with)
discovery-weave serve --case "$CASE" --port 8765 --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
discovery-weave serve --case "$CASE" --port 8765 --model-dir "$MODEL_DIR"
```

> **Token note:** If you initialized or updated the case with `discovery-weave ingest`, your private `"$CASE/tool-token"` already exists—do **not** rerun `keygen` (it is exclusive and refuses to overwrite an existing token). Only run `discovery-weave keygen --case "$CASE"` once if you created the case manually with `init` + `add` or passed `ingest --no-keygen`.

By default, `serve` binds **only** to `127.0.0.1` using a threaded server. Each tool request that needs the database opens a read-only SQLite connection and closes it on the same worker after dispatch, including on errors. The shared encoder processes one encoding call at a time. The static OpenAPI contract is at `GET /openapi.json` and the Streamable HTTP MCP endpoint is at `POST /mcp`. Requests (including schema discovery) require `Authorization: Bearer <case token>` and reject browser `Origin` headers.

The search, literal and Bates inputs accept up to 4,096 characters each, subject to the 32,768-byte HTTP body limit. Ranked search returns eight passages by default and up to 40 per tool call. It has no next page. For exact wording, follow the literal tool's `next_offset` and check scan completion. [Capacity planning](capacity.md) explains the storage and ranking costs.

All operations are strictly read-only and scoped to the single launched case (raw source paths and internal load-file `metadata` are omitted from model responses):

- `POST /v1/search` (`query`, optional `mode`, `production`, `custodian`, `document_id`, `limit`)
- `POST /v1/literal` (`phrase`, optional `case_sensitive`, `offset`, `production`, `custodian`, `document_id`, `limit`)
- `POST /v1/bates` (`identifier`, optional `production`, `limit`)
- `POST /v1/read` (`passage_id`, optional `before`, `after` in `0..10` for neighboring context in the same document)
- `POST /v1/document` (`document_id`, optional `start`, `limit` to read a document sequentially)
- `POST /v1/documents` (optional `production`, `status`, `custodian`, `title_contains`, `offset`, `limit`)
- `POST /v1/status` (`{}` — includes `by_production` and `coverage_gaps` for unextracted PDFs and unsupported extensions)

### Stdio MCP server

For local MCP-capable tools running on the same host (or via container exec), run:

```sh
discovery-weave mcp --case "$CASE" [--embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text | --model-dir "$MODEL_DIR"]
```

It exposes the exact same read-only `weave_*` tools over newline-delimited JSON-RPC 2.0 on stdin/stdout.

### Running behind Docker / internal bridge networks

A container's `localhost` is not the host's `localhost`. Do **not** publish `0.0.0.0` directly to an office LAN or disable Bearer auth. When running Discovery Weave and Open WebUI together inside a private, `internal: true` Docker network, bind explicitly and allowlist the internal service hostname:

```sh
discovery-weave serve --case "$CASE" --host 0.0.0.0 --allow-host discovery-weave --port 8765
```

`make_server` refuses non-loopback `host` bindings unless `--allow-host` is explicitly configured, and every request still enforces the Bearer token, allowlisted `Host` header, and absence of browser `Origin`.

`examples/query_http.py` is an executable Python client: `python examples/query_http.py --case "$CASE" --port 8765`. It reads the bearer from the private token file, uses no proxies, sends only to the local service and never prints the key. Switch off content logging throughout your own client and model server.

## A real model, without a particular UI

A Bates or `documents` result is a catalogue match, not a page quotation. It gives a `first_passage_id` if the matched record has text, or null otherwise. Reopen that ID (or page through `document`) for the actual wording. A supplied document-wide text file does not prove page-level alignment. The example chat client withholds an uncited model response instead of showing it as a factual answer.

`python examples/ask_local.py --case "$CASE" --base http://127.0.0.1:11434/v1 --model YOUR_MODEL_ID` prompts for a question and uses any locally running tool-capable chat-completions server (Ollama, vLLM, llama.cpp, etc.). It does not start or select a model for you. Pass `--embed-url` + `--embed-model` or `--model-dir` for meaning-based retrieval. The example uses direct Python read tools and enforces a finite call budget. It returns source labels tied to current passages and refuses an invented label. Run the invented demo through your chosen model before using it for real work.

## Open WebUI or another front end

For a dedicated Open WebUI pilot, use the [Weave Reader walkthrough](office-assistant.md). Its native tool adds session, chat ownership and grant checks plus numeric source cards. Choose one integration path. A second generic connector to the same service would be outside those checks.

The same OpenAPI schema or Streamable HTTP `/mcp` endpoint is suitable for a server-side adapter or Open WebUI connector that supplies the bearer token and resolves user case authorization before dispatch. Keep credentials and case binding **outside** the model's arguments. Map each returned passage ID, title, production, locator and exact text to a source card or detail view. Test wrong-user and revoked-access cases. A saved chat can retain previously delivered evidence.

For a **single-user fictional rehearsal**, first run the API smoke from the same network namespace as the Open WebUI backend. In Open WebUI Settings → External Tools (or Connections), choose OpenAPI or MCP (Streamable HTTP), point to the server URL (`http://127.0.0.1:8765` on host network, or `http://discovery-weave:8765/mcp` on an internal Docker network), provide the case-specific Bearer token, and restrict access to the intended test user. Do not enable cookie forwarding or make schema/search public. Current upstream instructions: [Open WebUI tool server integration](https://docs.openwebui.com/features/extensibility/plugin/tools/openapi-servers/open-webui/). Menu labels vary by version. This procedure is not a tested multi-user ACL installation.

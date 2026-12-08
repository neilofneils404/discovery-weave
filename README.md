# Discovery Weave

Turn a folder of discovery into a local index that a person, a Python program, or a locally hosted language model can search. Handle loose files and productions with DAT document records, OPT page maps, and supplied text. Add a new delivery without uploading the case to a chat service or rebuilding every earlier delivery.

**Linux · Python 3.11+ · MIT · no model required for keyword or exact search.** The reference store is SQLite with FTS5 and optional on-disk vectors. It needs no separate database server. The optional CPU encoder is separate from your chat model. Search results identify the production and exact passage you can reopen. This is a starter toolkit for bounded deliveries, not an e-discovery review platform. The initial reader has a 16 MiB limit per file and a 256 MiB cumulative read budget per delivery; see [format support and limits](docs/operator.md#format-and-size-limits-in-this-release) before planning a large import. Do not assume every document, image or load-file dialect was fully extracted.

## Try it with invented records

```sh
git clone https://github.com/neilofneils404/discovery-weave.git
cd discovery-weave
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[pdf]'
python scripts/smoke.py
```

The smoke test creates a temporary fictional observatory production, adds a later DAT/OPT supplement, checks the changed departure against the source, replays the delivery, verifies a shorter correction, and removes its scratch. To inspect the same workflow yourself:

```sh
work=$(mktemp -d)
discovery-weave demo "$work/input"
discovery-weave init --case "$work/case"
discovery-weave add --case "$work/case" --production FIRST --root "$work/input/first"
discovery-weave search --case "$work/case" 'shuttle'
discovery-weave add --case "$work/case" --production SUPPLEMENT --root "$work/input/supplement" --text-mode path
discovery-weave bates --case "$work/case" DEMO0001
discovery-weave literal --case "$work/case" 'east entrance'
discovery-weave status --case "$work/case"
```

Ask what changed: Tuesday at the north gate was the original plan; the supplement says Friday at the east entrance. Neither document establishes who received the correction. Reopen a result with `discovery-weave read --case "$work/case" PASSAGE_ID` rather than treating a match score as evidence. `PASSAGE_ID` is the `passage_id` from an actual result.

## Choose a search route

| Need | Use |
|---|---|
| Words, a production filter, exact wording, or a Bates lookup | Python or CLI; base install works offline and requires no chat or embedding model. |
| Different wording with similar meaning | Install the `semantic` extra and explicitly acquire the pinned CPU encoder. Use `embed`, then `search --mode semantic` or `hybrid`. See [semantic setup](docs/semantic.md). |
| An assistant that can search and read | Use the [read-only tool API or local-chat example](docs/tools.md). Open WebUI is optional. The tool server and chat model are separate; bring your own local model. |
| Another delivery, coverage or recovery | Follow the [operator guide](docs/operator.md). Keep the state outside both the checkout and input tree. |

For real work, use an access-controlled, read-only input folder whose **entire contents** are approved for the same audience. An unlisted loose file beside a DAT is still a file in scope. Do not include excluded natives, an unredacted version, internal notes or alternate OCR and expect the load file to hide them. Header-only, metadata-only, missing text, and a ranked miss are not findings about what happened. Never submit real or redacted discovery to this project or a hosted coding agent.

## Develop it

GitHub Actions are not active in this starter. Run the local checks below. The [CI templates](ci/README.md) are included for maintainers who choose to enable them later; no hosted pass is implied.

Start with [AGENTS.md](AGENTS.md), [contributing](CONTRIBUTING.md), [security](SECURITY.md) and the [roadmap](docs/roadmap.md). `make test` runs fictional regression tests; `make smoke` exercises the real CLI; `make semantic-smoke MODEL_DIR=/path/to/model` additionally exercises the real local encoder. See the [MIT license](LICENSE). The project does not redistribute third-party models or depend on an office's accounts, hardware or file shares.

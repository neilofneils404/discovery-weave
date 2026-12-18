# Optional local semantic search

Use semantic search to find differently worded passages. Use keyword or literal search for particular words, names or identifiers. A similarity score is a ranking signal, not proof that a passage supports a claim. Reopen the passage before using it.

## Set up once

### Option A: Built-in pinned CPU encoder (`all-MiniLM-L6-v2`)

From a virtual environment on Linux x86-64 with AVX2:

```sh
python -m pip install '.[semantic]'
MODEL_DIR="$HOME/.local/share/discovery-weave/minilm-l6-v2-int8"
mkdir -p "$(dirname "$MODEL_DIR")"
discovery-weave model install "$MODEL_DIR"
discovery-weave model verify "$MODEL_DIR"
```

(`python scripts/fetch_model.py "$MODEL_DIR"` remains equivalent from a source checkout.) Use a dedicated, operator-controlled directory **outside the checkout, the input tree and the case**. The installer creates the last directory if needed. It fetches only the tokenizer and the quantized graph listed below: **23,513,036 bytes** in total. No Hugging Face account, access token, shared model cache, GPU, PyTorch, or chat model is needed. The model is not bundled with the project.

An empty directory can be populated; an already complete directory can be verified offline without network or rewrites. Extra names, missing members in a nonempty directory, symlinks, multiply linked files, wrong sizes and digest mismatches are refused. No existing file is replaced or deleted. If a write was interrupted and left a partial pair, use a different empty directory; the command does not repair unverified files. Do not modify or rename the directory during installation. If the machine is offline, perform setup on a connected staging machine and copy **just these two files** into a new directory; run `discovery-weave model verify "$MODEL_DIR"` there for offline verification. Stage the Python dependency wheels separately if needed.

The local inference fixture has run with CPython **3.12.3** and **3.14.9**, `onnxruntime==1.31.0` (CPU), `tokenizers==0.23.3`, `numpy==2.5.4`. These three exact PyPI versions were used for inference, not just declared in packaging. This does not qualify every supported Python/CPU combination.

### Option B: Existing local `/v1/embeddings` server (Ollama, vLLM, llama.cpp)

If your office already hosts an embedding model locally (zero extra Python dependencies required):

```sh
discovery-weave embed --case "$CASE" --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
discovery-weave search --case "$CASE" --mode hybrid --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text 'shuttle departure'
```

`OpenAICompatibleEncoder` accepts only plain `http://` URLs targeting `/v1` or `/v1/embeddings` on loopback (`127.0.0.1`, `::1`, `localhost`), or private RFC1918 / single-label Docker service hostnames when `--allow-private-embed-host` is explicitly passed. Public/remote URLs and link-local addresses are refused. Its `identity` binds the model name and protocol so incompatible vectors are never mixed in one index.

## Compare retrieval on fictional records

From the installed checkout, run one of these commands with the encoder you plan to use.

```sh
python scripts/semantic_quality.py --model-dir "$MODEL_DIR"
# Or use the same local endpoint and model you intend to use at ingestion.
python scripts/semantic_quality.py --embed-url http://127.0.0.1:11434/v1 --embed-model nomic-embed-text
```

The [script](../scripts/semantic_quality.py) creates disposable indexes from invented text. It never takes a case path. Each question has a designated supporting passage and a plausible distraction. The second exercise mixes conflicting accounts and corrections into the first collection. The script checks coverage, requested search mode and every returned citation. It prints aggregate counts and the supporting passage's rank for each question in order. A dash means the passage fell outside the first ten.

| What to compare | Why it matters |
|---|---|
| First | A reviewer sees the supporting passage immediately. Even the strongest match can describe a different event. |
| Top 4 | The passage is on the first page in Weave Reader. |
| Top 10 | A reviewer can reach it by requesting more ranked results. |

For example, the built-in CPU model found 8 of 8 theater passages in the first four semantic results and 5 of 8 with hybrid search in one run. On the harder craft fair questions both modes found 3 of 5 in the first four. A timestamp before a correction can sound more relevant than the correction itself. Open competing sources and check the sequence.

These small illustrations cannot predict performance on a new collection or grade a chat answer. Before a pilot, have reviewers write a separate set of invented questions with known supporting locations, overlapping language, conflicting dates, duplicates and unanswered questions. Test the file formats and passage lengths they expect. Compare the same questions across models. Check extraction gaps and missing vectors first, then score first-page hits, source accuracy, unsupported answers and response time separately.

## Use it without network

For an initialized case with at least one indexed passage (`CASE` is its operator-selected directory):

```sh
discovery-weave embed --case "$CASE" --model-dir "$MODEL_DIR" --checkpoint 16
discovery-weave search --case "$CASE" --mode semantic --model-dir "$MODEL_DIR" 'When did the bus leave?'
discovery-weave search --case "$CASE" --mode hybrid --model-dir "$MODEL_DIR" 'shuttle departure'
```

`--checkpoint 16` (the default for `embed` and `ingest`) commits every 16 batches so interrupted jobs on large cases can resume cleanly without re-encoding completed passages; pass `--checkpoint 0` for a single all-or-nothing transaction. When `numpy` is installed, semantic cosine scoring runs vectorized in bounded chunks; base lexical workflows never import NumPy or ONNX Runtime.

In Python, `LocalEncoder(model_dir, threads=None).encode([text, ...])` returns one 384-component, L2-normalized vector per string, in input order (defaulting `intra_op_num_threads` to `min(4, os.cpu_count() or 1)`, configurable via `--threads`). Reuse the encoder instance for multiple calls. Its `identity` fingerprints the verified artifact digests and revision, window/pooling policy, CPU provider and the three library versions, not the directory name. Use `embed` to fill missing vectors for the same identity. To change identities, restore the original software/model pair or build a new case index; `embed` will not mix or replace incompatible vectors. A moved but otherwise identical model directory does not change the identity.

Construction of `LocalEncoder` verifies the exact local bytes and passes those bytes, not reopenable filenames, to the tokenizer and ONNX Runtime. It has no network or downloader path, uses only `CPUExecutionProvider`, disables ONNX telemetry and profiling, and does not log queries, passages or embeddings. Dependency/model installation is a separate, explicit network action. Search results, shell arguments and downstream client logs are separate disclosure surfaces; embeddings and indexes remain sensitive. Keyword search does not construct the encoder or import any of the three ML libraries.

### Long passages

The publisher configures MiniLM for up to 256 positions. This adapter **does not silently cut off the tail**. It disables the tokenizer file's saved truncation and padding, tokenizes the entire string, and passes at most 254 content wordpieces plus `[CLS]` and `[SEP]` to the graph at a time. Consecutive windows overlap by 32 content pieces for context. Each original token's first contextual embedding contributes once to the mean; repeated overlap is not pooled twice. The first `[CLS]` and last `[SEP]` contribute once. Empty text therefore has a defined two-token encoding. There is no padding in the mean. The final average is accumulated in float64 and L2-normalized. Queries and passages use the same procedure.

Inputs over **131,072 Unicode characters per string** are refused before tokenization; split them into smaller, citable passages. Even for accepted inputs, separate windows do not attend to the entire document and averaging can dilute a short relevant clause. This is not a substitute for extraction coverage, good passage boundaries or a literal scan.

## What is pinned

Publisher: `sentence-transformers/all-MiniLM-L6-v2` on Hugging Face, model card license **Apache-2.0**. Immutable revision `321b1453a093b6ed637ddb765600dbdd288610c8`. The project's code license does not relicense the model.

| File in `MODEL_DIR` | Publisher path | Bytes | SHA-256 |
|---|---|---:|---|
| `model_quint8_avx2.onnx` | `onnx/model_quint8_avx2.onnx` | 23,046,789 | `b941bf19f1f1283680f449fa6a7336bb5600bdcd5f84d10ddc5cd72218a0fd21` |
| `tokenizer.json` | `tokenizer.json` | 466,247 | `be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037` |

The graph's SHA-256 matches the publisher's [LFS pointer](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/raw/321b1453a093b6ed637ddb765600dbdd288610c8/onnx/model_quint8_avx2.onnx). The tokenizer is a normal Git file, not an LFS object: its SHA-256 was computed from the [exact raw file](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/raw/321b1453a093b6ed637ddb765600dbdd288610c8/tokenizer.json), and its Git blob ID `cb202bfe2e3c98645018a6d12f182a434c9d3e02` matched the [publisher's revision metadata](https://huggingface.co/api/models/sentence-transformers/all-MiniLM-L6-v2/revision/321b1453a093b6ed637ddb765600dbdd288610c8?blobs=true). The publisher's model and pooling configs are in the [same revision](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/321b1453a093b6ed637ddb765600dbdd288610c8).

## Reproduce the fictional check

```sh
DISCOVERY_WEAVE_MODEL_DIR="$MODEL_DIR" PYTHONPATH=src \
  python -m unittest discover -s tests -p 'test_semantic.py' -v
make semantic-smoke MODEL_DIR="$MODEL_DIR"
```

For the invented query *How were chilled meals kept fresh during transport?*, the CPU encoder ranked *A refrigerated van prevented packed lunches from spoiling.* first (cosine **0.555**), ahead of the catering invoice (**0.302**) and the driver's log (**0.101**). The query and top passage share no whole word. A separate pair identical through 300 words produced different vectors when only the tail changed. This is a small smoke test, not a retrieval-quality benchmark. The independent base fixture builds, searches and reopens an invented text passage in a fresh Python interpreter with ML imports actively denied. Omitting `DISCOVERY_WEAVE_MODEL_DIR` skips native inference tests; it never triggers a download.

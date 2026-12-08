# Working on Discovery Weave

This is a Linux discovery indexing and search toolkit built for criminal defense case teams and self-hosted local LLMs, not a chat application or cloud service. The repository, forks, CI, pull requests, and coding-agent contexts are public-data environments. Use only completely invented fixtures. Never request or open a real delivery, private path list, document, question, chat, log, embedding, model credential, or office deployment to debug a change. Run agents in a checkout without access to any of those things.

## Start here

1. Read [the architecture map](docs/architecture.md), `README.md`, `docs/operator.md`, `docs/tools.md` and `docs/roadmap.md`. Inspect the diff. Agree on one bounded behavior and the files each person/agent owns.
2. Work in a descriptive branch (`feat/...`, `fix/...`) or separate worktree with clean commits. Do not give a coding agent an evidence share, case directory, or deployment permission merely to develop a feature. Never commit generated deliveries, indexes, model files, caches, or output transcripts.
3. Write a fictional regression that fails before the change. Run `make test`, `make smoke` (natively inside Linux container/overlayfs environments without `TMPDIR` workarounds), `python3 scripts/check_tree.py`, and `git diff --check`; if you touched local ONNX embeddings, also run `make semantic-smoke MODEL_DIR=/path/to/verified/model` using only the fictional demo. Inspect actual printed citations. Do not count mock vectors as model evidence. State any skipped coverage honestly.
4. Update the relevant operator command, API example, or supported-format notes in the same PR. Include the exact tests run and known limits. Push feature branches and open pull requests when authorized by the maintainer; maintainers approve merges to `main`, releases, and disclosure.

## Working Preferences & Code Standards

- **Zero-bloat base runtime:** Keep the core toolkit Python 3.11+ stdlib-only. Optional packages (`pypdf`, `numpy`, `onnxruntime`, `tokenizers`) must be imported lazily on demand so lexical indexing and search never import or require ML dependencies.
- **Content-free diagnostics:** Keep errors and progress indicators fixed and content-free—never echo source passages, queries, tokens, or filesystem paths in exception messages, JSON error codes, or logs.
- **Focused, compatible modules:** Keep modules small and testable. Preserve backward compatibility for existing case indexes (`case.sqlite3` / `index.sqlite3`) or document compatibility boundaries before shipping.
- **Honest coverage reporting:** Surface unextracted/scanned PDF pages, unsupported formats, held files, and pagination limits explicitly (`status`, `report --list-gaps`). Never treat missing extraction or a ranked miss as proof of absence.

## Invariants

- An operator decides what the entire input folder is authorized to contain. Originals are read-only. The model gets a case-bound read interface (CLI, OpenAPI HTTP, or MCP), not a file browser, shell, SQL executor or index writer.
- Distinguish a physical file, a logical production row, an image page, a passage, and its vector. Do not turn metadata, a filename or an error into quoted body text. Preserve identifiers and leading zeroes. Do not deduce family, page or Bates alignment by filename similarity.
- Index one production at a time. Verify identical replay, a shorter correction, a separate production with the same names, rollback after invalid input, and refusal to reopen a stale citation.
- Keyword, exact wording and semantic retrieval answer different questions. Return the source location with a hit. Report partial/unsupported inputs, unextracted pages, and result limits. Do not describe ranked search or missing text as proof of absence.
- Runtime case processing must not fetch models, send telemetry or silently fall back to a hosted provider. Dependency/model acquisition (`discovery-weave model install`) is explicit and separate. Any optional embedding endpoint (`--embed-url`) must stay restricted to local loopback or explicitly opt-in private/internal container hosts. Never loosen Bearer authentication or expose unauthenticated/wildcard listeners to make a UI integration easier.

Suggested first assignment: take one unchecked item from `docs/roadmap.md`; deliver one fictional failure, one focused change and a demonstration from an installed copy. Maintainers approve merges, releases and disclosure.

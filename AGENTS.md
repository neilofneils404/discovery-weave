# Working on Discovery Weave

This is a Linux search toolkit, not a case or a chat application. The repository, forks, CI, pull requests, and coding-agent contexts are public-data environments. Use only completely invented fixtures. Never request or open a real delivery, private path list, document, question, chat, log, embedding, model credential, or office deployment to debug a change. Run agents in a checkout without access to any of those things.

## Start here

1. Read [the architecture map](docs/architecture.md), `README.md`, `docs/operator.md`, `docs/tools.md` and `docs/roadmap.md`. Inspect the diff. Agree on one bounded behavior and the files each person/agent owns.
2. Work in a branch or separate worktree. Do not give a coding agent a GitHub token, evidence share, case directory or deployment permission merely to develop a feature. Do not commit generated deliveries, indexes, model files, caches or output transcripts.
3. Write a fictional regression that fails before the change. Run `make test` and `make smoke`; if you touched embeddings, also run `make semantic-smoke MODEL_DIR=/path/to/verified/model` using only the fictional demo. Inspect actual printed citations. Do not count mock vectors as model evidence. State any skipped coverage.
4. Update the relevant operator command, API example or supported-format notes in the same PR. Include the exact tests run and known limits. Never publish or deploy from an agent task without maintainer authorization.

## Invariants

- An operator decides what the entire input folder is authorized to contain. Originals are read-only. The model gets a case-bound read interface, not a file browser, shell, SQL executor or index writer.
- Distinguish a physical file, a logical production row, an image page, a passage, and its vector. Do not turn metadata, a filename or an error into quoted body text. Preserve identifiers and leading zeroes. Do not deduce family, page or Bates alignment by filename similarity.
- Index one production at a time. Verify identical replay, a shorter correction, a separate production with the same names, rollback after invalid input, and refusal to reopen a stale citation. If a change requires rebuilding existing indexes, document the compatibility boundary before shipping.
- Keyword, exact wording and semantic retrieval answer different questions. Return the source location with a hit. Report partial/unsupported inputs and result limits. Do not describe ranked search or missing text as proof of absence.
- Runtime case processing must not fetch models, send telemetry or silently fall back to a hosted provider. Dependency/model acquisition is explicit and separate. Never loosen authentication or binding to make a UI integration easier.

Suggested first assignment: take one unchecked item from `docs/roadmap.md`; deliver one fictional failure, one focused change and a demonstration from an installed copy. Maintainers, not agents, approve merges, releases and disclosure.

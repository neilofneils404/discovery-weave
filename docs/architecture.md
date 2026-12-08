# Public implementation map

The repository is independent; a fresh checkout contains only software, docs and code that makes invented fixtures. No case files, vectors or model weights belong in Git.

```text
operator + one complete approved delivery
    -> intake.iter_documents(...)      physical files + logical DAT rows + supported page references
    -> store.CaseIndex.ingest(...)     an additive transaction for that production
        -> SQLite catalog + passages + FTS5
        -> optional local embedding vectors, kept in the same case database
    -> search / literal / bates / read / document / documents / status
        -> CLI, direct Python, or a fixed-case HTTP OpenAPI + MCP tool server
            -> optional tool-capable local chat model and its chosen front end
```

`src/discovery_weave/intake.py` owns input interpretation and limit profiles; `dialects.py` owns built-in (`default`, `ipro-lfp`, `pipe-dat`) and custom JSON load-file dialects with scoped relative path mapping. `store.py` owns record identity, current evidence, query scope and the embedded indexes. `semantic.py` owns the pinned local CPU encoder and optional local `/v1/embeddings` client; `_model_fetch.py` owns explicit model setup/verification. `http.py` and `mcp.py` own the authenticated read-only HTTP/OpenAPI/MCP contracts; `cli.py` owns operator commands; `demo.py` generates the reference deliveries. `examples/` contains replaceable clients; model runners never belong to intake. `scripts/smoke.py` is a small integration acceptance test, not a benchmark.

Keep locators in evidence units: a member/paragraph for a document or workbook cell/row where supported, a native PDF page when extracted by page, and a document or released Bates range when the only evidence is supplied document text. A source card should expose the exact passage given to the model. Map it separately to an authorized original viewer if you have one. Do not silently upgrade a locator's precision.

When reviewing a change, compare behavior with the same invented input, both before and after a supplement. A useful test distinguishes what was catalogued, where text actually exists, what ranked or literal search returned, and what the model finally attributed to a source. Those are four different questions.

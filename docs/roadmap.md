# Next contributions

Optimize for another operator reaching a cited answer from a folder, not for adding a new chat product. Scope one issue per PR and only test on fiction.

1. **Optional IT container starter kit (Dockerfile + internal compose).** Provide an optional `Dockerfile` and internal-network `docker-compose.yml` connecting Discovery Weave with Open WebUI + Ollama/vLLM for offices starting from scratch, without loosening Bearer or host checks.
2. **[Done] Intake profiles for additional vendors.** Built-in (`default`, `ipro-lfp`, `pipe-dat`) and custom JSON load-file dialects (`--dialect`, `--dialect-file`, `dialects --template`) supporting custom headers/delimiters/encodings/inline-newlines, IPRO `.lfp` and delimited page maps, scoped `strip_path_prefixes` + relative `text_roots`/`native_roots`/`image_roots`, and content-free `report --list-gaps` diagnostics. Verified with invented fixtures in `tests/test_dialects.py`.
3. **Optional local OCR.** Handle a mixed three-page invented PDF, label native vs OCR, preserve page anchors and show failed pages. No implicit network access, heavy model startup, or “all pages searchable” claim.
4. **Native Open WebUI citation-card wrapper & model qualification.** Package an optional Open WebUI Tool script emitting native source cards (`__event_emitter__`) over the authenticated API/MCP server, plus end-to-end qualification of a local chat model across a supplement and nonmember denial. Never give a model a case selector or arbitrary filesystem access.
5. **Scale and recovery.** Benchmark the vectorized SQLite vector scan on generated passages (e.g., 100k–1M passages); document memory, latency and versioned restore. Add an optional vector service only when size/performance warrants it; keep SQLite the authority for current evidence. Show compatibility gates and stale-vector suppression, not only top-k speed.

Starter question for a coding agent: “Read AGENTS.md and reproduce the invented demo. Choose one roadmap item, propose the smallest useful change, write a failing fictional test, and show exactly which acceptance check now passes. Do not read data outside the checkout or publish anything.”

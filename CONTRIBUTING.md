# Contributing

Operators, attorneys, developers and coding agents are welcome. A useful issue describes one observed problem and the result an operator should have seen. Recreate it from scratch with invented names, identifiers, content and file layout. Never attach a redacted real file, original filenames, an exported chat, a database or logs. Do not paste screenshots from real matters. If a problem cannot be illustrated safely, describe the format behavior only.

Read [AGENTS.md](AGENTS.md) for the invariants and local gates, then check the [roadmap](docs/roadmap.md). Open a focused issue or PR. Changes to formats need a positive fixture, a missing/ambiguous example, and a description of what remains unsupported. Search changes must show exact reopening on evidence both before and after a supplement. Adapters must demonstrate authorization and explain where inputs and outputs go. CI must use GitHub-hosted runners with fabricated data only, no production credentials or privileged PR triggers.

Run the local checks for every contribution. The [CI templates](ci/README.md) are examples, not active required checks. Include the commands, results, and any skipped tests in the PR; a missing hosted check is not a pass.

Contributions should be your own work or have a clearly documented, compatible provenance. Contributions are made under the project's MIT license. Model weights and third-party runtimes are separately licensed; this project does not ship them. See [SECURITY.md](SECURITY.md) for disclosure.

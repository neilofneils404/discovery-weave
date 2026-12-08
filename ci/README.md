# Local checks and optional CI templates

There are no active GitHub Actions workflows in this release. The two YAML files under `ci/templates/` are inert examples. Running the checks locally does not require a GitHub account or any GitHub token.

From a Linux checkout with the virtual environment active:

```sh
python -m pip install '.[pdf]'
python scripts/check_tree.py
make test
make smoke
```

To include the real CPU encoder, complete [semantic setup](../docs/semantic.md) first, then run:

```sh
DISCOVERY_WEAVE_MODEL_DIR="$MODEL_DIR" make test
make semantic-smoke MODEL_DIR="$MODEL_DIR"
```

The base suite is designed to skip native embedding tests if the operator has not supplied a model; it must never fetch one. The semantic checks use a pinned public encoder on entirely invented text. Their passing does not test a chat model.

A maintainer who wants hosted checks on their own repository can review `templates/test.yml` (Linux/Python matrix) and `templates/semantic.yml` (manually triggered real CPU encoder), then copy the desired file to `.github/workflows/` in a separate reviewed commit. Keep the action revisions pinned, runners GitHub-hosted, checkout credentials unpersisted, permissions read-only and every input fictional. Do not enable a self-hosted runner with access to actual discovery. Do not claim a hosted result until the run for that specific commit finishes.

#!/usr/bin/env python3
"""Explicit, anonymous installer for the two pinned public MiniLM assets. Linux."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

# Also usable directly from a checkout that has not been installed as a package.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from discovery_weave import _model_fetch, semantic
from discovery_weave._model_fetch import _PublicRedirects, _download  # noqa: F401


def install(destination: Path) -> None:
    return _model_fetch.install(destination, downloader=_download)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        type=Path,
        help="new, empty, or exactly verified local model directory",
    )
    args = parser.parse_args(argv)
    try:
        install(args.directory)
    except semantic.SemanticError as exc:
        print(f"Model setup refused: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print(
            "Model setup refused: could not access or exclusively create the local files",
            file=sys.stderr,
        )
        return 1
    print(
        f"Verified {semantic.REPO}@{semantic.REVISION} ({len(semantic.ASSETS)} assets)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

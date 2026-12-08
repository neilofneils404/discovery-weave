"""Check publicly tracked file types; a guardrail, not a secret scanner or content review."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

ROOT_FILES = {
    ".gitignore",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "Makefile",
    "README.md",
    "SECURITY.md",
    "pyproject.toml",
}
RULES = {
    "src": {".py"},
    "tests": {".py"},
    "examples": {".py"},
    "scripts": {".py"},
    "docs": {".md"},
    "ci": {".md", ".yml", ".yaml"},
    ".github": {".md", ".yml", ".yaml"},
}


def allowed(name):
    p = Path(name)
    return (
        not p.is_absolute()
        and not any(c in p.parts for c in (".", "..", "__pycache__", ".git"))
        and (
            name in ROOT_FILES
            or len(p.parts) > 1
            and p.suffix in RULES.get(p.parts[0], set())
        )
    )


def main():
    root = Path(__file__).resolve().parent.parent
    names = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"]).split(
        b"\0"
    )
    count = 0
    for raw in filter(None, names):
        name = os.fsdecode(raw)
        p = root / name
        if (
            not allowed(name)
            or p.is_symlink()
            or not p.is_file()
            or p.stat().st_size > 512_000
        ):
            print(
                "Refused non-source, unexpected, missing or oversized tracked file.",
                file=sys.stderr,
            )
            return 1
        try:
            if "\x00" in p.read_text(encoding="utf-8"):
                raise ValueError()
        except (ValueError, OSError):
            print("Refused non-text tracked file.", file=sys.stderr)
            return 1
        count += 1
    if not count:
        print("No tracked files.", file=sys.stderr)
        return 1
    print(f"{count} tracked files passed the source-only layout check.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

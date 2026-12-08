"""Check publicly tracked file types; a guardrail, not a secret scanner or content review."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

MAX_FILE_SIZE = 512_000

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
    "assets": {".svg", ".png", ".jpg"},
    "ci": {".md", ".yml", ".yaml"},
    ".github": {".md", ".yml", ".yaml"},
}
RASTER_MAGIC = {
    ".png": b"\x89PNG\r\n\x1a\n",
    ".jpg": b"\xff\xd8\xff",
}
UNSAFE_SVG_TOKENS = (
    "<script",
    "<foreignobject",
    "javascript:",
    "onload=",
    "onerror=",
    "onclick=",
)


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


def validate_tracked_file(name: str, data: bytes) -> bool:
    if not allowed(name) or len(data) > MAX_FILE_SIZE:
        return False
    p = Path(name)
    suffix = p.suffix
    if p.parts[0] == "assets" and suffix in RASTER_MAGIC:
        return data.startswith(RASTER_MAGIC[suffix])
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if "\x00" in text:
        return False
    if suffix == ".svg":
        lowered = text.lstrip().lower()
        if not (lowered.startswith("<svg") or lowered.startswith("<?xml")):
            return False
        if "<svg" not in lowered or "http://www.w3.org/2000/svg" not in lowered:
            return False
        if any(token in lowered for token in UNSAFE_SVG_TOKENS):
            return False
    return True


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
            or p.stat().st_size > MAX_FILE_SIZE
        ):
            print(
                "Refused unexpected, missing, or oversized tracked file.",
                file=sys.stderr,
            )
            return 1
        try:
            data = p.read_bytes()
        except OSError:
            print("Refused unreadable tracked file.", file=sys.stderr)
            return 1
        if not validate_tracked_file(name, data):
            print("Refused invalid tracked file content.", file=sys.stderr)
            return 1
        count += 1
    if not count:
        print("No tracked files.", file=sys.stderr)
        return 1
    print(f"{count} tracked files passed the repository layout check.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Time Discovery Weave on invented data only. This is a storage benchmark.

Run on Linux with the package installed. No model, existing case or network is
used. The artificial encoder tests numeric ranking and citation reopening, not
language understanding. Each size gets a new temporary directory.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
import random
import shutil
import sqlite3
import statistics
import tempfile
import time

from discovery_weave import __version__
from discovery_weave.intake import iter_documents
from discovery_weave.store import CaseIndex


class NumericFixture:
    """Deterministic distractors and one unambiguous best match on the last row."""

    identity = "discovery-weave-synthetic-384-v1"

    def __init__(self, target: str):
        self.target = target
        rng = random.Random(731)
        self.distractors = [
            [rng.uniform(-1, 1) for _ in range(384)] for _ in range(256)
        ]
        self.match = [1.0] + [0.0] * 383

    def encode(self, texts):
        return [
            self.match if text.split()[0] == self.target
            else self.distractors[int(text[1:8]) % len(self.distractors)]
            for text in texts
        ]


def delivery(folder: Path, count: int):
    folder.mkdir()
    for start in range(0, count, 1000):
        with (folder / f"block{start:07}.csv").open("w", encoding="ascii") as stream:
            for number in range(start, min(start + 1000, count)):
                stream.write(f"R{number:07},synthetic row {number % 101}\n")


def measure(reader, encoder, mode, repeats):
    durations = []
    for _ in range(repeats + 1):
        start = time.perf_counter()
        answer = reader.search(encoder.target, mode=mode, encoder=encoder, limit=8)
        durations.append((time.perf_counter() - start) * 1000)
        if answer["effective_mode"] != mode or not answer["results"]:
            raise RuntimeError("Requested ranking mode unavailable")
        first = answer["results"][0]
        citation = reader.read(first["passage_id"])
        if (
            first["text"].split()[0] != encoder.target
            or not citation
            or citation["text"] != first["text"]
            or citation["locator"] != first["locator"]
        ):
            raise RuntimeError("Synthetic ranking or citation check failed")
    warm = durations[1:]
    return {
        "median_ms": round(statistics.median(warm), 3),
        "min_ms": round(min(warm), 3),
        "max_ms": round(max(warm), 3),
    }


def run(root: Path, count: int, repeats: int) -> dict:
    if shutil.disk_usage(root).free < (64 << 20) + count * 4096:
        raise RuntimeError("Insufficient free space for the synthetic run")
    folder = root / "fiction"
    database = root / "case.sqlite3"
    delivery(folder, count)
    encoder = NumericFixture(f"R{count - 1:07}")
    profile = "large" if count > 250_000 else "standard"
    with CaseIndex(database) as writer:
        start = time.perf_counter()
        writer.ingest("fixture", iter_documents(folder, "fixture", profile=profile))
        loaded = time.perf_counter()
        coverage = writer.build_vectors(encoder, checkpoint_batches=16)
        done = time.perf_counter()
        if coverage["embedded_passages"] != count or coverage["missing_passages"]:
            raise RuntimeError("Unexpected numeric coverage")
    with CaseIndex(database, readonly=True) as reader:
        timings = {
            mode: measure(reader, encoder, mode, repeats)
            for mode in ("keyword", "semantic", "hybrid")
        }
    return {
        "fixture": "synthetic-384",
        "passages": count,
        "import_seconds": round(loaded - start, 3),
        "synthetic_backfill_seconds": round(done - loaded, 3),
        "database_bytes": database.stat().st_size,
        "warm_queries_per_mode": repeats,
        "ranking": timings,
        "reopened": True,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--passages", type=int, default=10_000, help="1 to 1000000")
    parser.add_argument("--repeats", type=int, default=5, help="1 to 100 after warmup")
    args = parser.parse_args()
    if not (1 <= args.passages <= 1_000_000 and 1 <= args.repeats <= 100):
        parser.error("passage count or repeat count out of range")
    try:
        import numpy
    except ImportError:
        numpy = None
    with tempfile.TemporaryDirectory(prefix="weave-benchmark-") as temp:
        result = run(Path(temp), args.passages, args.repeats)
    result.update(
        weave=__version__,
        python=platform.python_version(),
        sqlite=sqlite3.sqlite_version,
        numpy=numpy.__version__ if numpy is not None else None,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

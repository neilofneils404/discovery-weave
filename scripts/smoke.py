"""Exercise the installed operator workflow using only two freshly invented deliveries."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-dir", type=Path)
    args = p.parse_args()

    def cli(*parts, good=True):
        r = subprocess.run(
            [sys.executable, "-m", "discovery_weave", *map(str, parts)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if good and r.returncode != 0:
            raise RuntimeError(f"{parts[0]} did not complete: {r.stderr.strip()}")
        if not good and r.returncode == 0:
            raise RuntimeError(f"{parts[0]} was unexpectedly accepted")
        return json.loads(r.stdout if good else r.stderr)

    with tempfile.TemporaryDirectory(prefix="weave-fiction-") as temp:
        base = Path(temp)
        incoming = base / "deliveries"
        case = base / "case"
        opt = ("--case", case)
        cli("demo", incoming)
        cli("init", *opt)
        cli("add", *opt, "--production", "A", "--root", incoming / "first")
        assert cli("search", *opt, "Friday")["results"] == []
        cmd = ("add", *opt, "--production", "B", "--root", incoming / "supplement")
        refused = cli(*cmd, good=False)
        assert "text_mode" in refused["error"]
        assert cli("search", *opt, "Friday")["results"] == []
        added = cli(*cmd, "--text-mode", "path")
        assert added["inserted"] > 0
        replay = cli(*cmd, "--text-mode", "path")
        assert (
            replay["inserted"] == replay["updated"] == 0
            and replay["unchanged"] == added["inserted"]
        )
        looked = cli("bates", *opt, "DEMO0001")
        assert looked["results"]
        logical = next(
            row
            for row in looked["results"]
            if row["production"] == "B"
            and row["bates_start"] == "DEMO0001"
            and row["bates_end"] == "DEMO0002"
        )
        from_dat = cli("read", *opt, logical["first_passage_id"])
        assert (
            from_dat["document_id"] == logical["document_id"]
            and "Friday" in from_dat["text"]
        )
        assert (
            "correction.txt" not in from_dat["text"]
            and "page " not in from_dat["locator"].lower()
        )
        assert from_dat["metadata"]["opt_pages"] == ["DEMO0001", "DEMO0002"]
        hit = next(
            x
            for x in cli(
                "search", *opt, "Friday", "--production", "B", "--limit", "40"
            )["results"]
            if "Friday" in x["text"]
        )
        reopened = cli("read", *opt, hit["passage_id"])
        assert reopened["text"] == hit["text"] and reopened["locator"] == hit["locator"]
        assert (
            cli("literal", *opt, "north gate", "--production", "A")["results"]
            and cli("literal", *opt, "east entrance", "--production", "B")["results"]
        )
        old = cli("search", *opt, "violet", "--production", "A")["results"][0][
            "passage_id"
        ]
        (incoming / "first" / "notices" / "workshop.txt").write_text(
            "Short correction.", encoding="utf-8"
        )
        changed = cli("add", *opt, "--production", "A", "--root", incoming / "first")
        assert changed["updated"] >= 1 and not cli("search", *opt, "violet")["results"]
        cli("read", *opt, old, good=False)
        print(
            "PASS: invented mixed delivery, ambiguous mapping refusal, supplement, unchanged replay, Bates, literal scan, exact citation, shorter correction."
        )
        if args.model_dir:
            cli("embed", *opt, "--model-dir", args.model_dir)
            hits = cli(
                "search",
                *opt,
                "When and where is the bus leaving?",
                "--mode",
                "semantic",
                "--model-dir",
                args.model_dir,
                "--production",
                "B",
                "--limit",
                "3",
            )["results"]
            assert hits and any("shuttle" in x["text"].lower() for x in hits)
            hybrid = cli(
                "search",
                *opt,
                "shuttle departure",
                "--mode",
                "hybrid",
                "--model-dir",
                args.model_dir,
                "--limit",
                "3",
            )["results"]
            assert hybrid
            for x in (hits[0], hybrid[0]):
                assert cli("read", *opt, x["passage_id"])["text"] == x["text"]
            print(
                "PASS: real local CPU semantic and hybrid results reopened from the current store."
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

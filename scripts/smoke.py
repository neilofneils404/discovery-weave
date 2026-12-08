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

    def cli(*parts, good=True, parse_json=True):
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
        out = r.stdout if good else r.stderr
        return json.loads(out) if parse_json else out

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

        # Exercise one-command ingest, VTT transcript, case-insensitive literal, report, documents, document, and read context window.
        extra = base / "extra"
        extra.mkdir()
        filler = "Observed the harbor lantern log at pier seven. " * 25
        (extra / "radio.vtt").write_text(
            "WEBVTT\n\n"
            "00:01.000 --> 00:04.000\n<v Dispatcher>Check north pier.</v>\n\n"
            f"00:05.000 --> 00:20.000\n{filler}\n\n"
            "00:21.000 --> 00:25.000\n<v Dispatcher>LANTERN verified at pier.</v>\n",
            encoding="utf-8",
        )
        case2 = base / "case2"
        ing = cli("ingest", "--case", case2, "--production", "P1", "--root", extra)
        assert ing["ingest"]["inserted"] == 1 and ing["token_ready"] is True
        rep_text = cli("report", "--case", case2, "--list-gaps", parse_json=False)
        assert "Discovery Weave Case Report" in rep_text
        listed = cli("documents", "--case", case2, "--title", "RADIO")
        assert listed["total_documents"] == 1
        did = listed["results"][0]["document_id"]
        doc_pages = cli("document", "--case", case2, did, "--start", "0", "--limit", "5")
        assert doc_pages["total_passages"] >= 2
        ci = cli("literal", "--case", case2, "lantern verified", "--ignore-case")
        assert ci["matched_passages"] == 1
        win = cli("read", "--case", case2, ci["results"][0]["passage_id"], "--before", "1")
        assert len(win["before"]) == 1 and "Dispatcher:" in doc_pages["passages"][0]["text"]

        print(
            "PASS: invented mixed delivery, ambiguous mapping refusal, supplement, unchanged replay, Bates, literal scan, exact citation, shorter correction, ingest/report/document/VTT."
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

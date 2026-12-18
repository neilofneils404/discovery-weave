"""Compare first-page and top-ten retrieval with invented records and one chosen local encoder."""

import argparse
import random
import tempfile
from pathlib import Path

from discovery_weave.cli import _add_encoder_flags, _make_encoder
from discovery_weave.intake import iter_documents
from discovery_weave.store import CaseIndex

# Each triple has one question, one passage supporting the answer and one
# tempting alternative. Every search sees all records in the indicated set.
THEATER = (
    (
        "How will the actors get home after the late show?",
        "A shuttle will take the cast back to their neighborhoods after the final curtain.",
        "The company bus leaves the rehearsal hall for the theater at four in the afternoon.",
    ),
    (
        "Where can someone who uses a wheelchair enter the theater?",
        "The courtyard doors have a step-free ramp leading straight into the auditorium.",
        "The main entrance opens onto a flight of stairs beside the box office.",
    ),
    (
        "What will the dancers wear if it gets cold outside?",
        "For chilly evenings in the amphitheater, the ensemble has wool capes to pull over "
        "their stage outfits.",
        "The wardrobe team has fitted the dancers with lightweight cotton tunics for the summer "
        "festival.",
    ),
    (
        "How will the audience know when the break is almost over?",
        "Three chimes in the lobby will summon patrons back to their seats five minutes before "
        "the second act.",
        "The house lights will come up as soon as the first act ends.",
    ),
    (
        "Who is taking over for the lead on Saturday afternoon?",
        "The understudy, Robin Vale, will play the principal role at the weekend matinee.",
        "The regular lead, Casey Brook, will return for Saturday's evening performance.",
    ),
    (
        "What happens to the scenery if it rains overnight?",
        "The crew will wheel the painted backdrops into the covered loading bay whenever "
        "showers are forecast after dark.",
        "The outdoor seats will be dried with towels before the gates open following a storm.",
    ),
    (
        "Where should parents pick up the young performers?",
        "After the bows, children in the cast will meet their families at the studio door "
        "beside the fountain.",
        "Before rehearsal, parents should bring the young performers to the registration table "
        "in the lobby.",
    ),
    (
        "How can people who struggle to hear follow the dialogue?",
        "A screen above the stage will display live captions of every spoken line.",
        "The sound crew will play recorded music through the lobby speakers while patrons find "
        "their seats.",
    ),
)
FAIR = (
    (
        "How could the witness tell that the prize on the stand was the original?",
        "When I straightened the ribbon, I felt the little chip under the left handle. The "
        "potter had shown me that rough spot on the winning cup earlier. Both handles on the "
        "exhibition copy were smooth.",
        "I recognized the blue glaze on the ceramic trophy from across the aisle. When asked "
        "whether I could distinguish the original from the display copy, I said I couldn't at "
        "that distance.",
    ),
    (
        "Who actually took possession of the boxed award when the potter left?",
        "The potter passed the sealed carton across the counter to the volunteer running the "
        "raffle. I watched her put it beneath her stool before she signed the duplicate slip.",
        "The printed receipt names the fair secretary as the person receiving the trophy. A "
        "handwritten note says the secretary had already gone home and the name was left over "
        "from the blank form.",
    ),
    (
        "What was the actual time of the evening entry into the prize storeroom?",
        "The reader beside the prize shelves recorded a successful unlock at 6:42 p.m. During "
        "the closing check, the technician established that this unit was twelve minutes fast. "
        "The corrected entry was entered in the incident sheet as 6:30 p.m.",
        "The security desk initially reported that someone entered the prize storeroom at 6:42 "
        "p.m. That figure was copied directly from the reader before anyone checked its clock.",
    ),
    (
        "Which entrance could still be used to reach the awards area without a badge after "
        "closing?",
        "The spring on the pottery hall's rear delivery door had snapped. Once the traders "
        "left, I could still push it open from the yard and walk straight to the prize tables.",
        "We had been told that the public entrance to the awards area would remain open after "
        "closing. I tried it twice from outside, but the lock held until a steward tapped a "
        "badge.",
    ),
    (
        "What prompted the first physical check that revealed the trophy was gone?",
        "While gathering the tablecloths, I noticed the ribbon trailing out from under the "
        "velvet cover. I lifted the fabric to tuck the ribbon back in and found only the wooden "
        "base.",
        "A caller asking about the missing trophy prompted me to check the display table. By "
        "the time I got there, the volunteer collecting the linens had already reported the "
        "empty stand.",
    ),
)
MODES = ("keyword", "semantic", "hybrid")


def evaluate(reader, encoder, question, answer, mode):
    result = reader.search(
        question, mode=mode, limit=10,
        encoder=None if mode == "keyword" else encoder,
    )
    if result["effective_mode"] != mode or result["cautions"]:
        raise RuntimeError("Search mode or coverage check failed.")
    if mode != "keyword" and result["vector_coverage"]["missing_passages"]:
        raise RuntimeError("Incomplete vector coverage.")
    rank = 0
    for i, hit in enumerate(result["results"], 1):
        opened = reader.read(hit["passage_id"])
        if not opened or any(
            opened[k] != hit[k] for k in ("text", "locator", "document_id")
        ):
            raise RuntimeError("Citation did not reopen consistently.")
        if opened["text"].strip() == answer:
            rank = i
    return rank, len(result["results"])


def measure(encoder, trials, background=()):
    passages = [p for _, gold, other in (*trials, *background) for p in (gold, other)]
    random.Random(42).shuffle(passages)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        folder = root / "notes"
        folder.mkdir()
        for i, passage in enumerate(passages):
            (folder / f"note-{i:02}.txt").write_text(passage, encoding="utf-8")
        db = root / "case.sqlite3"
        with CaseIndex(db) as writer:
            stats = writer.ingest("DEMO", iter_documents(folder, "DEMO"), encoder=encoder)
            if stats["inserted"] != len(passages):
                raise RuntimeError("Fictional ingestion incomplete.")

        reopened = 0
        with CaseIndex(db, readonly=True) as reader:
            status = reader.status()
            if (
                status["passages"] != len(passages)
                or status["by_status"].get("text") != len(passages)
                or status["vector_coverage"]["embedded_passages"] != len(passages)
            ):
                raise RuntimeError("Fictional extraction or embedding incomplete.")
            print("Mode       First  Top 4  Top 10  Ranks by question (- = outside top ten)")
            for mode in MODES:
                ranks = []
                for question, answer, _ in trials:
                    rank, count = evaluate(reader, encoder, question, answer, mode)
                    ranks.append(rank)
                    reopened += count
                detail = " ".join(str(r or "-") for r in ranks)
                n = len(ranks)
                first_page = sum(1 <= rank <= 4 for rank in ranks)
                top_ten = sum(rank > 0 for rank in ranks)
                print(f"{mode:<10} {ranks.count(1)}/{n}    {first_page}/{n}    {top_ten}/{n}     {detail}")
        print(f"Reopened and matched {reopened} returned citations, including repeats.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    _add_encoder_flags(parser)
    args = parser.parse_args()
    if not (args.model_dir or args.embed_url or args.embed_model):
        parser.error("choose --model-dir or --embed-url with --embed-model")
    try:
        encoder = _make_encoder(args)
        print("Theater paraphrases (16 records)")
        measure(encoder, THEATER)
        print("Craft fair accounts and corrections (26 records including the theater notes)")
        measure(encoder, FAIR, background=THEATER)
    except Exception:
        raise SystemExit("Quality check failed. Verify the encoder and local installation.") from None


if __name__ == "__main__":
    main()

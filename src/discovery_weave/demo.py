"""Build two wholly invented deliveries. No downloads or real examples."""

from __future__ import annotations

import csv
from pathlib import Path


def _page(text: str) -> bytes:
    """A one-page, uncompressed PDF containing only an invented ASCII sentence."""
    payload = f"BT /F1 11 Tf 40 760 Td ({text}) Tj ET\n".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(payload) + payload + b"endstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    positions = []
    for n, body in enumerate(objects, 1):
        positions.append(len(data))
        data.extend(f"{n} 0 obj\n".encode() + body + b"\nendobj\n")
    pos = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in positions:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Root 1 0 R /Size {len(objects) + 1} >>\nstartxref\n{pos}\n%%EOF\n".encode()
    )
    return bytes(data)


def generate(root: Path) -> dict:
    """Require a new directory so a demo cannot overwrite anyone's material."""
    root.mkdir(mode=0o700, exist_ok=False)
    first = root / "first" / "notices"
    first.mkdir(parents=True)
    (first / "schedule.txt").write_text(
        "The Paper Moon Observatory shuttle is scheduled for Tuesday at the north gate.\n",
        encoding="utf-8",
    )
    (first / "workshop.txt").write_text(
        "The optics workshop calibrates mirrors with a violet lamp.\n", encoding="utf-8"
    )
    later = root / "supplement"
    for sub in ("DATA", "TEXT", "PAGES"):
        (later / sub).mkdir(parents=True)
    page1 = (
        "Dispatch correction: the shuttle will depart on Friday at the east entrance."
    )
    page2 = "This replaces the Tuesday departure at the north gate."
    (later / "PAGES" / "01.pdf").write_bytes(_page(page1))
    (later / "PAGES" / "02.pdf").write_bytes(_page(page2))
    (later / "TEXT" / "correction.txt").write_text(
        page1 + "\n" + page2 + "\n", encoding="utf-8"
    )
    with (later / "DATA" / "records.dat").open("w", encoding="cp1252", newline="") as f:
        out = csv.writer(f, delimiter="\x14", quotechar="þ", quoting=csv.QUOTE_ALL)
        out.writerow(["DOCID", "BEGBATES", "ENDBATES", "CUSTODIAN", "Extracted Text"])
        out.writerow(
            [
                "CHANGE-01",
                "DEMO0001",
                "DEMO0002",
                "Dispatch desk",
                r"TEXT\correction.txt",
            ]
        )
    with (later / "DATA" / "pages.opt").open("w", encoding="ascii", newline="") as f:
        out = csv.writer(f)
        out.writerow(["DEMO0001", "DEMO", r"PAGES\01.pdf", "Y", "", "", "2"])
        out.writerow(["DEMO0002", "DEMO", r"PAGES\02.pdf", "", "", "", ""])
    return {
        "created": ["first", "supplement"],
        "material": "fictional",
        "supplement_text_mode": "path",
    }

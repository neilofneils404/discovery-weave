"""Single-user loopback reader. Prompts for input to avoid putting queries in shell history."""

import argparse
import http.client
import json
from pathlib import Path

from discovery_weave.cli import case_db
from discovery_weave.http import _token


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", required=True, type=Path)
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args()
    try:
        db = case_db(a.case)
        token = _token(db.parent / "tool-token").decode("ascii")
        query = input("Search: ")
        conn = http.client.HTTPConnection("127.0.0.1", a.port, timeout=30)
        try:
            conn.request(
                "POST",
                "/v1/search",
                json.dumps({"query": query, "limit": 5}),
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token,
                },
            )
            resp = conn.getresponse()
            data = resp.read(2_000_001)
            if resp.status != 200 or len(data) > 2_000_000:
                raise ValueError("search refused")
            print(json.dumps(json.loads(data), ensure_ascii=True, indent=2))
        finally:
            conn.close()
        return 0
    except (ValueError, OSError, EOFError, http.client.HTTPException):
        print("Search unavailable; check the case, server, and token locally.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

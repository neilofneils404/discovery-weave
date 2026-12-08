#!/usr/bin/env python3
"""Explicit, anonymous installer for the two pinned public MiniLM assets. Linux."""

from __future__ import annotations

import argparse
from http.client import HTTPException
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

# Also usable directly from a checkout that has not been installed as a package.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from discovery_weave import semantic


class _PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (443, None)
            or not (
                host == "huggingface.co"
                or host.endswith(".huggingface.co")
                or host.endswith(".hf.co")
            )
        ):
            raise semantic.SemanticError("unexpected redirect for public model asset")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download(asset: semantic.Asset) -> bytes:
    # No cookies, hub client, model token, case path, query, or machine credentials.
    opener = build_opener(ProxyHandler({}), _PublicRedirects())
    url = f"https://huggingface.co/{semantic.REPO}/resolve/{semantic.REVISION}/{asset.upstream}"
    for attempt in range(3):
        # Freshen a possibly expired Hub CDN redirect on retry, without changing the pin.
        target = url if not attempt else url + f"?download=true&retry={time.time_ns()}"
        try:
            req = Request(
                target,
                headers={
                    "User-Agent": "discovery-weave-model-setup/1",
                    "Accept-Encoding": "identity",
                },
            )
            with opener.open(req, timeout=30) as response:
                if response.status != 200:
                    raise semantic.SemanticError(
                        "unexpected response for public model asset"
                    )
                return response.read(
                    asset.size + 1
                )  # Never buffer an unbounded response.
        except HTTPError as error:
            error.close()
            if error.code not in (403, 408, 429, 500, 502, 503, 504):
                raise semantic.SemanticError(
                    f"public model asset unavailable (HTTP {error.code})"
                ) from None
        except (URLError, OSError, HTTPException):
            pass
        if attempt < 2:
            time.sleep(1 + attempt)
    raise semantic.SemanticError(
        "public model download failed; check connectivity and retry the explicit installer"
    )


def install(destination: Path) -> None:
    dest = destination.absolute()
    if dest.parent.resolve(strict=True) != dest.parent:
        raise semantic.SemanticError(
            "choose a model directory under a real, non-symlink parent"
        )
    try:
        dest.mkdir(
            mode=0o700
        )  # Only a single new leaf; never create an unexpected path tree.
    except FileExistsError:
        pass
    with semantic._model_directory(dest) as fd:
        if os.listdir(fd):
            semantic._read_assets(
                fd
            )  # All present and correct, or refuse without network/writes.
            return
        # Check the entire pair before publishing either name. Never update an existing file.
        pending = {}
        for asset in semantic.ASSETS:
            data = _download(asset)
            asset.check(data)
            pending[asset.name] = data
        if os.listdir(fd):
            raise semantic.SemanticError(
                "model directory changed during setup; nothing was installed"
            )
        for asset in semantic.ASSETS:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(
                os.open(asset.name, flags, 0o600, dir_fd=fd), "wb"
            ) as output:
                output.write(pending.pop(asset.name))
                output.flush()
                os.fsync(output.fileno())
        os.fsync(fd)
        semantic._read_assets(fd)  # Independent readback of the exact installed files.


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

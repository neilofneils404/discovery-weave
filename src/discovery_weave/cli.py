"""Linux operator and local read interface. Only explicit commands touch state."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys

from . import __version__


class Usage(ValueError):
    """A fixed, content-free operator error."""


def case_db(case: Path) -> Path:
    case = case.absolute()
    info = case.lstat()
    if (
        case.resolve(strict=True) != case
        or not stat.S_ISDIR(info.st_mode)
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        raise Usage("case_must_be_an_owned_private_directory")
    db = case / "case.sqlite3"
    info = db.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise Usage("case_database_must_be_private")
    return db


def model(directory):
    if directory is None:
        return None
    from .semantic import LocalEncoder

    return LocalEncoder(directory)


def parse(argv):
    p = argparse.ArgumentParser(
        prog="discovery-weave",
        description="Local, citable discovery search; no cloud model required.",
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="create new, entirely fictional delivery folders")
    d.add_argument("directory", type=Path)
    for name, desc in [
        ("init", "create a new private case directory"),
        ("add", "ingest one approved folder; additive by default"),
        ("embed", "fill missing vectors using a local encoder"),
        ("search", "rank passages"),
        ("literal", "scan the indexed passages for a phrase"),
        ("bates", "look up a Bates identifier"),
        ("read", "reopen a current passage"),
        ("status", "report index coverage"),
        ("keygen", "create a private token for this case"),
        ("serve", "serve read-only tools on IPv4 loopback"),
    ]:
        c = sub.add_parser(name, help=desc)
        c.add_argument(
            "--case",
            type=Path,
            required=True,
            help="private directory outside your checkout and deliveries",
        )
        if name == "add":
            c.add_argument("--root", type=Path, required=True)
            c.add_argument("--production", required=True)
            c.add_argument(
                "--text-mode",
                choices=["path", "inline"],
                help="one explicit meaning for ambiguous DAT text columns",
            )
        if name in {"add", "embed", "search", "serve"}:
            c.add_argument(
                "--model-dir",
                type=Path,
                required=name == "embed",
                help="verified local encoder directory; never downloads on a query",
            )
        if name in {"search", "literal", "bates"}:
            c.add_argument("value", help="query, exact phrase, or Bates value")
            c.add_argument("--production")
            c.add_argument("--limit", type=int, default=10)
        if name == "search":
            c.add_argument("--mode", choices=("keyword", "semantic", "hybrid"))
        if name == "read":
            c.add_argument("passage_id")
        if name == "serve":
            c.add_argument(
                "--port", type=int, default=8765, help="loopback port, default 8765"
            )
    return p.parse_args(argv)


def run(args):
    from .store import CaseIndex

    cmd = args.command
    if cmd == "demo":
        from .demo import generate

        return generate(args.directory)
    if cmd == "init":
        case = args.case.absolute()
        if case.parent.resolve(strict=True) != case.parent or case.name in (
            "",
            ".",
            "..",
        ):
            raise Usage("choose_a_new_case_directory_under_a_real_parent")
        case.mkdir(mode=0o700, exist_ok=False)
        with CaseIndex(case / "case.sqlite3") as store:
            return store.status()
    db = case_db(args.case)
    if cmd == "keygen":
        target = db.parent / "tool-token"
        fd = os.open(
            target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
        return {"created": "tool-token", "token_printed": False}
    if cmd == "serve":
        from .http import serve

        if not 1 <= args.port <= 65535:
            raise Usage("invalid_port")
        serve(db, db.parent / "tool-token", args.port, model(args.model_dir))
        return None
    with CaseIndex(db, readonly=cmd not in ("add", "embed")) as store:
        if cmd == "add":
            from .intake import iter_documents

            root = args.root.absolute()
            case = db.parent
            if (
                root.resolve(strict=True) != root
                or root == case
                or root in case.parents
                or case in root.parents
            ):
                raise Usage("delivery_and_case_must_be_separate_real_directories")
            if args.model_dir:
                weights = args.model_dir.resolve(strict=True)
                if (
                    root == weights
                    or root in weights.parents
                    or weights in root.parents
                ):
                    raise Usage("delivery_and_model_must_be_separate")
            return store.ingest(
                args.production,
                iter_documents(root, args.production, text_mode=args.text_mode),
                encoder=model(args.model_dir),
            )
        if cmd == "embed":
            return store.build_vectors(model(args.model_dir))
        if cmd == "status":
            return store.status()
        if cmd == "read":
            result = store.read(args.passage_id)
            if result is None:
                raise Usage("passage_not_found")
            return result
        if not 1 <= args.limit <= 100:
            raise Usage("limit_must_be_between_1_and_100")
        shared = {"limit": args.limit, "production": args.production}
        if cmd == "literal":
            return store.literal(args.value, **shared)
        if cmd == "bates":
            return store.bates(args.value, **shared)
        if cmd == "search":
            mode = args.mode or ("hybrid" if args.model_dir else "keyword")
            if mode != "keyword" and args.model_dir is None:
                raise Usage("semantic_search_requires_model_dir")
            return store.search(
                args.value,
                mode=mode,
                encoder=model(args.model_dir) if mode != "keyword" else None,
                **shared,
            )
    raise Usage("unknown_command")


def main(argv=None):
    from .intake import IntakeError

    args = parse(argv)
    old = os.umask(0o077)
    try:
        result = run(args)
        if result is not None:
            print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 1
    except Usage as exc:
        code = str(exc)
    except IntakeError as exc:
        # The intake module emits fixed, content-free diagnostics, never source values.
        code = str(exc)
    except FileExistsError:
        code = "target_already_exists"
    except FileNotFoundError:
        code = "required_file_or_directory_missing"
    except ImportError:
        code = "optional_dependency_missing"
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        code = "operation_refused_check_input_profile_and_case_state"
    finally:
        os.umask(old)
    print(json.dumps({"error": code}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

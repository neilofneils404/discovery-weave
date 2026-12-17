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


def model(directory, *, threads: int | None = None):
    if directory is None:
        return None
    from .semantic import LocalEncoder

    return LocalEncoder(directory, threads=threads)


def _make_encoder(args):
    model_dir = getattr(args, "model_dir", None)
    threads = getattr(args, "threads", None)
    embed_url = getattr(args, "embed_url", None)
    embed_model = getattr(args, "embed_model", None)
    allow_private = bool(getattr(args, "allow_private_embed_host", False))
    if model_dir is not None and (embed_url is not None or embed_model is not None):
        raise Usage("choose_either_model_dir_or_embed_url")
    if embed_url is not None or embed_model is not None:
        if not embed_url or not embed_model:
            raise Usage("embed_url_and_embed_model_must_both_be_provided")
        from .semantic import OpenAICompatibleEncoder

        return OpenAICompatibleEncoder(
            embed_url, embed_model, allow_private_host=allow_private
        )
    if model_dir is not None:
        return model(model_dir, threads=threads)
    return None


def _add_encoder_flags(parser):
    parser.add_argument(
        "--model-dir",
        type=Path,
        help="verified local CPU encoder directory; never downloads on a query",
    )
    parser.add_argument(
        "--threads",
        type=int,
        help="CPU threads for --model-dir (1..64)",
    )
    parser.add_argument(
        "--embed-url",
        help="local OpenAI-compatible /v1 or /v1/embeddings endpoint (Ollama, vLLM, etc.)",
    )
    parser.add_argument(
        "--embed-model",
        help="embedding model name for --embed-url",
    )
    parser.add_argument(
        "--allow-private-embed-host",
        action="store_true",
        help="allow private IP or single-label container hostnames for --embed-url",
    )


def _create_token(case_dir: Path) -> None:
    target = case_dir / "tool-token"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secrets.token_urlsafe(32) + "\n")


def _ensure_token(case_dir: Path) -> bool:
    target = case_dir / "tool-token"
    if os.path.lexists(target):
        info = target.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise Usage("case_token_must_be_private_regular_file")
        return False
    _create_token(case_dir)
    return True


def _validate_case_and_root(case: Path, root: Path, model_dir: Path | None):
    case = case.absolute()
    root = root.absolute()
    if (
        root.resolve(strict=True) != root
        or root == case
        or root in case.parents
        or case in root.parents
    ):
        raise Usage("delivery_and_case_must_be_separate_real_directories")
    if model_dir is not None:
        weights = model_dir.resolve(strict=True)
        if root == weights or root in weights.parents or weights in root.parents:
            raise Usage("delivery_and_model_must_be_separate")


def _resolve_cli_dialect(args, root: Path):
    from .dialects import resolve_dialect

    if getattr(args, "dialect_file", None) is not None:
        if args.dialect != "default":
            raise Usage("cannot_combine_dialect_and_dialect_file")
        df = args.dialect_file.absolute()
        if os.path.islink(df):
            return resolve_dialect(dialect_file=df)
        root_abs = root.absolute()
        if df == root_abs or root_abs in df.parents or df in root_abs.parents:
            raise Usage("dialect_file_must_be_outside_delivery")
        try:
            df_real = df.resolve(strict=True)
            root_real = root.resolve(strict=True)
        except OSError:
            return resolve_dialect(dialect_file=df)
        if (
            df_real == root_real
            or root_real in df_real.parents
            or df_real in root_real.parents
        ):
            raise Usage("dialect_file_must_be_outside_delivery")
        return resolve_dialect(dialect=args.dialect, dialect_file=df)
    return resolve_dialect(dialect=args.dialect)


_GAP_STATUSES = (
    "partial",
    "metadata_only",
    "unsupported",
    "held",
    "failed",
    "headers_only",
)
_GAP_PAGE_SIZE = 50


def _format_report(report: dict) -> str:
    status = report["status"]
    vc = status["vector_coverage"]
    eligible = vc["eligible_passages"]
    embedded = vc["embedded_passages"]
    pct = f"{(100.0 * embedded / eligible):.1f}%" if eligible else "0.0%"
    lines = [
        "Discovery Weave Case Report",
        f"Productions: {status['productions']} | Documents: {status['documents']} | Passages: {status['passages']}",
        f"Vectors: {embedded}/{eligible} eligible ({pct})"
        + (
            f" [{vc['encoder_identity']}]"
            if vc.get("encoder_identity")
            else " [not embedded]"
        ),
        "Statuses: "
        + (
            ", ".join(f"{k}={v}" for k, v in status["by_status"].items())
            if status["by_status"]
            else "none"
        ),
    ]
    by_prod = status.get("by_production", {})
    if by_prod:
        lines.append("By production:")
        for prod, info in by_prod.items():
            st_summary = ", ".join(
                f"{k}={v}" for k, v in info["by_status"].items()
            )
            lines.append(
                f"  - {prod}: docs={info['documents']}, passages={info['passages']}, "
                f"vectors={info['embedded_passages']} ({st_summary})"
            )
    cov_gaps = status.get("coverage_gaps", {})
    unextracted_pdfs = cov_gaps.get("pdfs_with_unextracted_pages", 0)
    unsupported = cov_gaps.get("unsupported_by_format", {})
    if unextracted_pdfs or unsupported:
        lines.append("Coverage gaps (not fully searchable):")
        if unextracted_pdfs:
            lines.append(
                f"  - PDFs with blank/image-only pages (no OCR): {unextracted_pdfs}"
            )
        if unsupported:
            lines.append(
                "  - Unsupported formats: "
                + ", ".join(f".{fmt}={cnt}" for fmt, cnt in unsupported.items())
            )
    if "gaps" in report:
        page = report["gap_page"]
        start = page["offset"]
        shown = f"{start + 1}-{start + page['returned']}" if page["returned"] else "0"
        lines.append(f"Incomplete/unsupported documents ({shown} of {page['total']})")
        for g in report["gaps"]:
            bates = (
                f" [{g['bates_start']}..{g['bates_end']}]"
                if g.get("bates_start")
                else ""
            )
            details = []
            if g.get("reason"):
                details.append(f"reason={g['reason']}")
            if g.get("opt_unresolved"):
                details.append("opt_unresolved=true")
            if g.get("opt_missing_images"):
                details.append(f"opt_missing_images={g['opt_missing_images']}")
            if g.get("native_missing"):
                details.append("native_missing=true")
            if g.get("pages_without_native_text"):
                details.append(
                    f"pages_without_native_text={g['pages_without_native_text']}"
                )
            if g.get("pages_failed"):
                details.append(f"pages_failed={g['pages_failed']}")
            detail_text = f" ({'; '.join(details)})" if details else ""
            lines.append(
                f"  - [{g['production']}] {g['status']}: {g['title']}{bates} ({g['document_id']}){detail_text}"
            )
        if page["next_offset"] is not None:
            lines.append(f"Continue with --list-gaps --offset {page['next_offset']}")
    return "\n".join(lines)


def parse(argv):
    from .dialects import BUILTIN_DIALECTS

    p = argparse.ArgumentParser(
        prog="discovery-weave",
        description="Local, citable discovery search; no cloud model required.",
    )
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    d = sub.add_parser("demo", help="create new, entirely fictional delivery folders")
    d.add_argument("directory", type=Path)

    dl = sub.add_parser(
        "dialects",
        help="list built-in intake dialects or print a starter JSON template",
    )
    dl.add_argument(
        "--template",
        action="store_true",
        help="print a sample custom vendor dialect JSON template",
    )

    m = sub.add_parser("model", help="install or verify the pinned local CPU encoder")
    msub = m.add_subparsers(dest="model_action", required=True)
    for action, desc in [
        ("install", "download and verify the pinned MiniLM CPU encoder"),
        ("verify", "verify an existing local MiniLM directory offline"),
    ]:
        ma = msub.add_parser(action, help=desc)
        ma.add_argument("directory", type=Path)

    for name, desc in [
        ("init", "create a new private case directory"),
        ("add", "ingest one approved folder; additive by default"),
        ("ingest", "one-command init/add, optional embedding, and token setup"),
        ("embed", "fill missing vectors using a local encoder"),
        ("search", "rank passages"),
        ("literal", "scan the indexed passages for a phrase"),
        ("bates", "look up a Bates identifier"),
        ("read", "reopen a current passage"),
        ("document", "read sequential passages of one document"),
        ("documents", "list catalogued documents with filters"),
        ("status", "report index coverage"),
        ("report", "print a human-readable coverage and gap report"),
        ("keygen", "create a private token for this case"),
        ("serve", "serve read-only HTTP + MCP tools"),
        ("mcp", "run a read-only MCP stdio server for local clients"),
    ]:
        c = sub.add_parser(name, help=desc)
        c.add_argument(
            "--case",
            type=Path,
            required=True,
            help="private directory outside your checkout and deliveries",
        )
        if name in ("add", "ingest"):
            c.add_argument("--root", type=Path, required=True)
            c.add_argument("--production", required=True)
            c.add_argument(
                "--text-mode",
                choices=["path", "inline"],
                help="one explicit meaning for ambiguous DAT text columns",
            )
            c.add_argument(
                "--profile",
                choices=["standard", "large"],
                default="standard",
                help="intake limit profile (default: standard)",
            )
            c.add_argument(
                "--dialect",
                choices=sorted(BUILTIN_DIALECTS),
                default="default",
                help="built-in load-file intake dialect (default: default)",
            )
            c.add_argument(
                "--dialect-file",
                type=Path,
                help="JSON file defining a custom vendor load-file dialect",
            )
        if name == "ingest":
            c.add_argument(
                "--checkpoint",
                type=int,
                default=16,
                help="commit vectors every N batches when embedding (default: 16; 0 for atomic)",
            )
            c.add_argument(
                "--no-keygen",
                action="store_true",
                help="skip automatic private tool-token creation",
            )
        if name in {"add", "ingest", "embed", "search", "serve", "mcp"}:
            _add_encoder_flags(c)
        if name == "embed":
            c.add_argument(
                "--checkpoint",
                type=int,
                default=16,
                help="commit vectors every N batches (default: 16; 0 for single transaction)",
            )
        if name in {"search", "literal", "bates"}:
            c.add_argument("value", help="query, exact phrase, or Bates value")
            c.add_argument("--production")
            c.add_argument("--limit", type=int, default=10)
        if name in {"search", "literal"}:
            c.add_argument("--custodian")
            c.add_argument("--document-id")
        if name == "search":
            c.add_argument("--mode", choices=("keyword", "semantic", "hybrid"))
        if name == "literal":
            c.add_argument(
                "--ignore-case",
                action="store_true",
                help="perform Unicode case-insensitive substring matching",
            )
            c.add_argument("--offset", type=int, default=0)
        if name == "read":
            c.add_argument("passage_id")
            c.add_argument("--before", type=int, default=0)
            c.add_argument("--after", type=int, default=0)
        if name == "document":
            c.add_argument("document_id")
            c.add_argument("--start", type=int, default=0)
            c.add_argument("--limit", type=int, default=10)
        if name == "documents":
            c.add_argument("--production")
            c.add_argument("--status")
            c.add_argument("--custodian")
            c.add_argument("--title", dest="title_contains")
            c.add_argument("--offset", type=int, default=0)
            c.add_argument("--limit", type=int, default=20)
        if name == "report":
            c.add_argument("--json", action="store_true")
            c.add_argument(
                "--list-gaps",
                action="store_true",
                help=f"include up to {_GAP_PAGE_SIZE} incomplete or unsupported documents",
            )
            c.add_argument(
                "--offset",
                type=int,
                help="skip this many documents in the gap list (requires --list-gaps)",
            )
        if name == "serve":
            c.add_argument(
                "--port", type=int, default=8765, help="server port, default 8765"
            )
            c.add_argument(
                "--host",
                default="127.0.0.1",
                help="bind address (default 127.0.0.1; non-loopback requires --allow-host)",
            )
            c.add_argument(
                "--allow-host",
                action="append",
                dest="allow_hosts",
                help="explicitly permitted HTTP Host header value (repeatable)",
            )
    return p.parse_args(argv)


def _progress_printer():
    if not sys.stderr.isatty():
        return None

    def show(done: int, total: int) -> None:
        print(f"Embedded {done}/{total} passages", file=sys.stderr, flush=True)

    return show


def run(args):
    from .store import CaseIndex

    cmd = args.command
    if cmd == "demo":
        from .demo import generate

        return generate(args.directory)
    if cmd == "dialects":
        from .dialects import BUILTIN_DIALECTS, dialect_template

        if args.template:
            return dialect_template()
        return {
            "dialects": {
                name: {
                    "dat_extensions": list(d.dat_extensions),
                    "dat_delimiter": d.dat_delimiter or "auto",
                    "page_format": d.page_format,
                    "page_extensions": list(d.page_extensions),
                }
                for name, d in BUILTIN_DIALECTS.items()
            }
        }
    if cmd == "model":
        from . import _model_fetch

        if args.model_action == "install":
            _model_fetch.install(args.directory)
        return _model_fetch.verify(args.directory)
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
    if cmd == "ingest":
        from .intake import iter_documents

        if args.checkpoint < 0:
            raise Usage("checkpoint_must_be_nonnegative")
        case = args.case.absolute()
        if case.parent.resolve(strict=True) != case.parent or case.name in (
            "",
            ".",
            "..",
        ):
            raise Usage("choose_a_new_case_directory_under_a_real_parent")
        _validate_case_and_root(case, args.root, args.model_dir)
        active_dialect = _resolve_cli_dialect(args, args.root)
        enc = _make_encoder(args)
        if os.path.lexists(case):
            db = case_db(case)
        else:
            case.mkdir(mode=0o700, exist_ok=False)
            db = case / "case.sqlite3"
        with CaseIndex(db, readonly=False) as store:
            ingest_counts = store.ingest(
                args.production,
                iter_documents(
                    args.root.absolute(),
                    args.production,
                    text_mode=args.text_mode,
                    profile=args.profile,
                    dialect=active_dialect,
                ),
            )
            embed_summary = None
            if enc is not None:
                embed_summary = store.build_vectors(
                    enc,
                    checkpoint_batches=args.checkpoint,
                    on_progress=_progress_printer(),
                )
            token_created = False if args.no_keygen else _ensure_token(db.parent)
            status = store.status()
        out = {
            "production": args.production,
            "profile": args.profile,
            "ingest": ingest_counts,
            "token_created": token_created,
            "token_ready": os.path.lexists(db.parent / "tool-token"),
            "status": status,
        }
        if active_dialect.name != "default":
            out["dialect"] = active_dialect.name
        if embed_summary is not None:
            out["embed"] = embed_summary
        return out

    db = case_db(args.case)
    if cmd == "keygen":
        _create_token(db.parent)
        return {"created": "tool-token", "token_printed": False}
    if cmd == "serve":
        from .http import serve

        if not 1 <= args.port <= 65535:
            raise Usage("invalid_port")
        serve(
            db,
            db.parent / "tool-token",
            args.port,
            _make_encoder(args),
            host=args.host,
            allowed_hosts=args.allow_hosts,
        )
        return None
    if cmd == "mcp":
        from .mcp import serve_stdio

        serve_stdio(db, _make_encoder(args))
        return None
    with CaseIndex(db, readonly=cmd not in ("add", "embed")) as store:
        if cmd == "add":
            from .intake import iter_documents

            root = args.root.absolute()
            _validate_case_and_root(db.parent, root, args.model_dir)
            active_dialect = _resolve_cli_dialect(args, root)
            return store.ingest(
                args.production,
                iter_documents(
                    root,
                    args.production,
                    text_mode=args.text_mode,
                    profile=args.profile,
                    dialect=active_dialect,
                ),
                encoder=_make_encoder(args),
            )
        if cmd == "embed":
            if args.checkpoint < 0:
                raise Usage("checkpoint_must_be_nonnegative")
            enc = _make_encoder(args)
            if enc is None:
                raise Usage("embed_requires_model_dir_or_embed_url")
            return store.build_vectors(
                enc,
                checkpoint_batches=args.checkpoint,
                on_progress=_progress_printer(),
            )
        if cmd == "status":
            return store.status()
        if cmd == "report":
            if args.offset is not None and not args.list_gaps:
                raise Usage("report_offset_requires_list_gaps")
            offset = args.offset or 0
            if not 0 <= offset < 2**63:
                raise Usage("invalid_gap_offset")
            status = store.status()
            out = {"status": status}
            if args.list_gaps:
                counts = status["by_status"]
                total = sum(counts.get(s, 0) for s in _GAP_STATUSES)
                gaps = []
                # Translate the global offset to each status's stable document order.
                skip = offset
                for gap_status in _GAP_STATUSES:
                    if len(gaps) >= _GAP_PAGE_SIZE:
                        break
                    count = counts.get(gap_status, 0)
                    if skip >= count:
                        skip -= count
                        continue
                    batch = store.documents(
                        status=gap_status,
                        limit=_GAP_PAGE_SIZE - len(gaps),
                        offset=skip,
                    )
                    if batch["total_documents"] != count:
                        raise Usage("gap_counts_changed_repeat_report")
                    skip = 0
                    for row in batch["results"]:
                        meta = row.get("metadata") or {}
                        gap = {
                            "document_id": row["document_id"],
                            "production": row["production"],
                            "status": row["status"],
                            "title": row["title"],
                            "bates_start": row["bates_start"],
                            "bates_end": row["bates_end"],
                        }
                        for key in (
                            "reason",
                            "opt_unresolved",
                            "opt_missing_images",
                            "native_missing",
                            "pages_without_native_text",
                            "pages_failed",
                        ):
                            if key in meta and meta[key] not in (None, False, 0, ""):
                                gap[key] = meta[key]
                        gaps.append(gap)
                end = offset + len(gaps)
                out["gaps"] = gaps
                out["gap_page"] = {
                    "offset": offset,
                    "returned": len(gaps),
                    "total": total,
                    "next_offset": end if end < total else None,
                    "complete": len(gaps) == total,
                }
            if args.json:
                return out
            print(_format_report(out))
            return None
        if cmd == "read":
            result = store.read(
                args.passage_id, before=args.before, after=args.after
            )
            if result is None:
                raise Usage("passage_not_found")
            return result
        if cmd == "document":
            if not 1 <= args.limit <= 100:
                raise Usage("limit_must_be_between_1_and_100")
            result = store.document(
                args.document_id, start=args.start, limit=args.limit
            )
            if result is None:
                raise Usage("document_not_found")
            return result
        if cmd == "documents":
            if not 1 <= args.limit <= 100:
                raise Usage("limit_must_be_between_1_and_100")
            return store.documents(
                production=args.production,
                status=args.status,
                custodian=args.custodian,
                title_contains=args.title_contains,
                limit=args.limit,
                offset=args.offset,
            )
        if not 1 <= args.limit <= 100:
            raise Usage("limit_must_be_between_1_and_100")
        shared = {"limit": args.limit, "production": args.production}
        if cmd == "literal":
            return store.literal(
                args.value,
                offset=args.offset,
                case_sensitive=not args.ignore_case,
                document_id=args.document_id,
                custodian=args.custodian,
                **shared,
            )
        if cmd == "bates":
            return store.bates(args.value, **shared)
        if cmd == "search":
            enc = _make_encoder(args)
            mode = args.mode or ("hybrid" if enc is not None else "keyword")
            if mode != "keyword" and enc is None:
                raise Usage("semantic_search_requires_model_dir_or_embed_url")
            return store.search(
                args.value,
                mode=mode,
                encoder=enc if mode != "keyword" else None,
                document_id=args.document_id,
                custodian=args.custodian,
                **shared,
            )
    raise Usage("unknown_command")


def main(argv=None):
    from .dialects import DialectError
    from .intake import IntakeError
    from .semantic import SemanticError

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
    except (DialectError, IntakeError, SemanticError) as exc:
        # All three modules emit fixed, content-free diagnostics, never source values.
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

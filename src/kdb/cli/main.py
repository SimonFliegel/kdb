"""Command-line interface endpoints for kdb."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from kdb.checker.engine import KnowledgeChecker
from kdb.config import Settings
from kdb.models import CheckStatus, FactQuery
from kdb.pipeline.updater import ingest_file, update_source
from kdb.sources import IngestOptions, get_source, list_sources
from kdb.storage.sqlite_store import SQLiteKnowledgeStore


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _parse_properties(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    props = {p.strip().upper() for p in raw.split(",") if p.strip()}
    return props or None


def _cmd_check(args: argparse.Namespace, settings: Settings) -> int:
    query = FactQuery(
        subject=args.subject,
        predicate=args.predicate,
        expected_object=args.expected_object,
        source=args.source,
    )
    with SQLiteKnowledgeStore(settings.db_path) as store:
        checker = KnowledgeChecker(store)
        result = checker.check(query)

    if args.json:
        _print_json(result.to_dict())
    else:
        print(f"Status:     {result.status.value.upper()} (confidence: {result.confidence:.2f})")
        print(f"Reason:     {result.reason}")
        if result.resolved_subject:
            subj = result.resolved_subject
            print(f"Subject:    {subj.label} [{subj.id}] — {subj.description}")
        if result.evidence:
            print("Evidence:")
            for claim in result.evidence:
                pred = (
                    f"{claim.predicate} ({claim.predicate_label})"
                    if claim.predicate_label
                    else claim.predicate
                )
                print(f"  - {pred}: {claim.object_value} [{claim.source}]")

    if args.fail_on_contradiction and result.status == CheckStatus.CONTRADICTED:
        return 2
    return 0


def _cmd_batch_check(args: argparse.Namespace, settings: Settings) -> int:
    stream = sys.stdin if args.input == "-" else Path(args.input).open("r", encoding="utf-8")
    queries: list[FactQuery] = []
    try:
        for line_no, raw_line in enumerate(stream, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                print(f"Invalid JSON on line {line_no}: {exc}", file=sys.stderr)
                return 1
            queries.append(
                FactQuery(
                    subject=str(obj["subject"]),
                    predicate=str(obj["predicate"]),
                    expected_object=str(obj["object"]),
                    source=obj.get("source") or args.source,
                )
            )
    finally:
        if stream is not sys.stdin:
            stream.close()

    with SQLiteKnowledgeStore(settings.db_path) as store:
        checker = KnowledgeChecker(store)
        results = checker.check_batch(queries)

    for res in results:
        print(json.dumps(res.to_dict(), ensure_ascii=False))
    return 0


def _cmd_lookup(args: argparse.Namespace, settings: Settings) -> int:
    with SQLiteKnowledgeStore(settings.db_path) as store:
        entities = store.find_entities(
            args.query,
            source=args.source,
            limit=args.limit,
            exact=args.exact,
            language=args.language,
            include_meta=args.include_meta,
        )
        payload: list[dict[str, Any]] = []
        for ent in entities:
            entry = ent.to_dict()
            if args.claims:
                claims = store.get_claims(ent.id, source=args.source)
                entry["claims"] = [c.to_dict() for c in claims]
            payload.append(entry)

    if args.json:
        _print_json(payload)
    else:
        if not payload:
            print(f"No entities found matching '{args.query}'.")
            return 0
        for entry in payload:
            aliases = f" (aliases: {', '.join(entry['aliases'])})" if entry["aliases"] else ""
            print(f"- {entry['label']} [{entry['id']}]{aliases}")
            if entry["description"]:
                print(f"  {entry['description']}")
            if entry.get("url"):
                print(f"  url: {entry['url']}")
            if args.claims:
                for claim in entry.get("claims", []):
                    pred = (
                        f"{claim['predicate']} ({claim['predicate_label']})"
                        if claim.get("predicate_label")
                        else claim["predicate"]
                    )
                    print(f"    {pred} -> {claim['object_value']}")
    return 0


def _cmd_batch_lookup(args: argparse.Namespace, settings: Settings) -> int:
    stream = sys.stdin if args.input == "-" else Path(args.input).open("r", encoding="utf-8")
    try:
        with SQLiteKnowledgeStore(settings.db_path) as store:
            line_no = 0
            while True:
                # Use readline() instead of iterating over stream so interactive
                # stdin/stdout piping never blocks on Python's read-ahead buffer.
                raw_line = stream.readline()
                if not raw_line:
                    break
                line_no += 1
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    print(f"Invalid JSON on line {line_no}: {exc}", file=sys.stderr)
                    return 1

                if not isinstance(obj, dict) or "query" not in obj:
                    print(
                        f"Line {line_no} must be a JSON object with a 'query' field.",
                        file=sys.stderr,
                    )
                    return 1

                query_text = str(obj["query"])
                src = obj.get("source", args.source)
                limit = int(obj.get("limit", args.limit))
                exact = bool(obj.get("exact", args.exact))
                language = obj.get("language", args.language)
                include_meta = bool(obj.get("include_meta", args.include_meta))
                include_claims = bool(obj.get("claims", args.claims))

                entities = store.find_entities(
                    query_text,
                    source=src,
                    limit=limit,
                    exact=exact,
                    language=language,
                    include_meta=include_meta,
                )
                ent_payload: list[dict[str, Any]] = []
                for ent in entities:
                    entry = ent.to_dict()
                    if include_claims:
                        entry["claims"] = [
                            c.to_dict() for c in store.get_claims(ent.id, source=src)
                        ]
                    ent_payload.append(entry)

                print(
                    json.dumps(
                        {"query": query_text, "entities": ent_payload},
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
    finally:
        if stream is not sys.stdin:
            stream.close()
    return 0


def _make_progress_printer(label: str, quiet: bool) -> Any:
    start = time.monotonic()
    last_print = 0.0

    def _progress(entities: int, claims: int) -> None:
        nonlocal last_print
        if quiet:
            return
        now = time.monotonic()
        if now - last_print >= 5.0:
            elapsed = max(now - start, 0.001)
            rate = entities / elapsed
            print(
                f"{label} {entities:,} entities, {claims:,} claims ({rate:,.0f} entities/s)...",
                file=sys.stderr,
                flush=True,
            )
            last_print = now

    return _progress


def _cmd_ingest(args: argparse.Namespace, settings: Settings) -> int:
    source = get_source(args.source)
    props = _parse_properties(args.properties)
    if props is None and settings.default_properties:
        props = set(settings.default_properties)
    options = IngestOptions(
        language=args.language or settings.default_language,
        properties=props,
        max_entities=args.max_entities,
        workers=args.workers or settings.workers,
        require_label=args.require_label,
        include_meta=args.include_meta,
    )
    batch_size = args.batch_size or settings.batch_size

    with SQLiteKnowledgeStore(settings.db_path) as store:
        info = ingest_file(
            store,
            source,
            Path(args.file),
            options=options,
            replace_source=not args.no_replace,
            skip_fts=args.skip_fts,
            batch_size=batch_size,
            version=args.version,
            progress_callback=_make_progress_printer("Ingested", args.json),
        )

    if args.json:
        _print_json(info.to_dict())
    else:
        print(
            f"Ingested source '{info.name}' ({info.entity_count} entities, "
            f"{info.claim_count} claims) into {settings.db_path}"
        )
    return 0


def _cmd_update(args: argparse.Namespace, settings: Settings) -> int:
    source = get_source(args.source)
    props = _parse_properties(args.properties)
    if props is None and settings.default_properties:
        props = set(settings.default_properties)
    options = IngestOptions(
        language=args.language or settings.default_language,
        properties=props,
        max_entities=args.max_entities,
        workers=args.workers or settings.workers,
        require_label=args.require_label,
        include_meta=args.include_meta,
    )
    batch_size = args.batch_size or settings.batch_size

    dump_url = args.url
    if dump_url is None and source.name == "wikidata":
        dump_url = settings.wikidata_dump_url

    info = update_source(
        settings.db_path,
        source,
        dump_path=Path(args.file) if args.file else None,
        url=dump_url,
        dumps_dir=Path(args.dumps_dir) if args.dumps_dir else settings.dumps_dir,
        options=options,
        batch_size=batch_size,
        atomic=not args.no_atomic,
        skip_fts=args.skip_fts,
        version=args.version,
        progress_callback=_make_progress_printer("Processed", args.json),
    )

    if args.json:
        _print_json(info.to_dict())
    else:
        print(
            f"Updated source '{info.name}' -> version '{info.version}' "
            f"({info.entity_count} entities, {info.claim_count} claims) in {settings.db_path}"
        )
    return 0


def _cmd_status(args: argparse.Namespace, settings: Settings) -> int:
    with SQLiteKnowledgeStore(settings.db_path) as store:
        stats = store.stats()

    if args.json:
        _print_json(stats)
    else:
        print(f"Database: {stats['db_path']}")
        print(f"Entities: {stats['entity_count']}")
        print(f"Claims:   {stats['claim_count']}")
        if stats["sources"]:
            print("Sources:")
            for src in stats["sources"]:
                print(
                    f"  - {src['name']}: {src['entity_count']} entities, "
                    f"{src['claim_count']} claims (updated {src['updated_at']}, "
                    f"version {src['version']})"
                )
        else:
            print("Sources:  <none ingested yet>")
    return 0


def _cmd_sources(args: argparse.Namespace, _settings: Settings) -> int:
    registered = [
        {
            "name": s.name,
            "description": s.description,
            "default_dump_url": s.default_dump_url,
        }
        for s in list_sources()
    ]
    if args.json:
        _print_json(registered)
    else:
        print("Registered data sources:")
        for s in registered:
            print(f"  - {s['name']}: {s['description']}")
            if s["default_dump_url"]:
                print(f"    default URL: {s['default_dump_url']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db",
        default=None,
        help="Path to SQLite knowledge database (default: $KDB_DB_PATH or ./knowledge.db)",
    )
    common.add_argument(
        "--env-file",
        default=None,
        help="Path to .env file (default: ./.env if present)",
    )
    common.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    parser = argparse.ArgumentParser(
        prog="kdb",
        description="Local knowledge database & CLI for LLM knowledge checking.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # kdb check
    p_check = sub.add_parser(
        "check",
        parents=[common],
        help="Check a single (subject, predicate, object) fact",
    )
    p_check.add_argument("--subject", "-s", required=True, help="Entity label, alias, or ID")
    p_check.add_argument("--predicate", "-p", required=True, help="Property ID or label (e.g. P19 or 'place of birth')")
    p_check.add_argument("--object", "-o", dest="expected_object", required=True, help="Expected value or entity")
    p_check.add_argument("--source", default=None, help="Restrict check to a specific source")
    p_check.add_argument(
        "--fail-on-contradiction",
        action="store_true",
        help="Exit with code 2 when status is CONTRADICTED",
    )
    p_check.set_defaults(func=_cmd_check)

    # kdb batch-check
    p_batch = sub.add_parser(
        "batch-check",
        parents=[common],
        help="Check JSONL facts from a file or stdin ('-')",
    )
    p_batch.add_argument("input", help="Path to JSONL file or '-' for stdin")
    p_batch.add_argument("--source", default=None, help="Default source filter for queries")
    p_batch.set_defaults(func=_cmd_batch_check)

    # kdb lookup
    p_lookup = sub.add_parser(
        "lookup",
        parents=[common],
        help="Search entities by ID, label, or alias",
    )
    p_lookup.add_argument("query", help="Entity ID, name, or search text")
    p_lookup.add_argument("--source", default=None, help="Filter by data source")
    p_lookup.add_argument("--language", default=None, help="Filter by entity language (e.g. en, de)")
    p_lookup.add_argument("--exact", action="store_true", help="Only return exact ID/label/alias matches (skip FTS5 fuzzy search)")
    p_lookup.add_argument("--include-meta", action="store_true", help="Include Wikimedia disambiguation/category/template pages")
    p_lookup.add_argument("--limit", type=int, default=5, help="Max results (default: 5)")
    p_lookup.add_argument("--claims", action="store_true", help="Include stored claims")
    p_lookup.set_defaults(func=_cmd_lookup)

    # kdb batch-lookup
    p_batch_lookup = sub.add_parser(
        "batch-lookup",
        parents=[common],
        help="Stream JSONL entity lookups from a file or stdin ('-')",
    )
    p_batch_lookup.add_argument("input", help="Path to JSONL file or '-' for stdin")
    p_batch_lookup.add_argument("--source", default=None, help="Default source filter")
    p_batch_lookup.add_argument("--language", default=None, help="Default language filter")
    p_batch_lookup.add_argument("--exact", action="store_true", help="Default exact-match mode")
    p_batch_lookup.add_argument("--include-meta", action="store_true", help="Include Wikimedia disambiguation/category/template pages by default")
    p_batch_lookup.add_argument("--limit", type=int, default=5, help="Default max results per query (default: 5)")
    p_batch_lookup.add_argument("--claims", action="store_true", help="Include stored claims by default")
    p_batch_lookup.set_defaults(func=_cmd_batch_lookup)

    # kdb ingest
    p_ingest = sub.add_parser(
        "ingest",
        parents=[common],
        help="Ingest a local dump file into the database",
    )
    p_ingest.add_argument("--source", required=True, help="Data source name (e.g. wikidata)")
    p_ingest.add_argument("--file", required=True, help="Path to local dump file")
    p_ingest.add_argument("--language", default=None, help="Preferred language code (default: en)")
    p_ingest.add_argument("--properties", default=None, help="Comma-separated property IDs to keep (e.g. P19,P31,P569)")
    p_ingest.add_argument("--max-entities", type=int, default=None, help="Limit number of entities ingested")
    p_ingest.add_argument("--workers", type=int, default=None, help="Parallel parser worker processes (default: $KDB_WORKERS or 1)")
    p_ingest.add_argument("--batch-size", type=int, default=None, help="Entities per write transaction (default: $KDB_BATCH_SIZE)")
    p_ingest.add_argument("--require-label", action="store_true", help="Skip entities that lack a label in --language")
    p_ingest.add_argument("--include-meta", action="store_true", help="Include Wikimedia disambiguation/category/template pages during ingestion")
    p_ingest.add_argument("--skip-fts", action="store_true", help="Skip building FTS5 fuzzy index (much faster; exact lookups & checks still work)")
    p_ingest.add_argument("--version", default=None, help="Optional dump version tag")
    p_ingest.add_argument("--no-replace", action="store_true", help="Upsert without clearing existing source data")
    p_ingest.set_defaults(func=_cmd_ingest)

    # kdb update
    p_update = sub.add_parser(
        "update",
        parents=[common],
        help="Download (or use local file) and atomically update a data source",
    )
    p_update.add_argument("--source", default="wikidata", help="Data source name (default: wikidata)")
    p_update.add_argument("--file", default=None, help="Use a local dump file instead of downloading")
    p_update.add_argument("--url", default=None, help="Override dump download URL")
    p_update.add_argument("--dumps-dir", default=None, help="Directory to store downloaded dumps")
    p_update.add_argument("--language", default=None, help="Preferred language code (default: en)")
    p_update.add_argument("--properties", default=None, help="Comma-separated property IDs to keep")
    p_update.add_argument("--max-entities", type=int, default=None, help="Limit number of entities ingested")
    p_update.add_argument("--workers", type=int, default=None, help="Parallel parser worker processes (default: $KDB_WORKERS or 1)")
    p_update.add_argument("--batch-size", type=int, default=None, help="Entities per write transaction (default: $KDB_BATCH_SIZE)")
    p_update.add_argument("--require-label", action="store_true", help="Skip entities that lack a label in --language")
    p_update.add_argument("--include-meta", action="store_true", help="Include Wikimedia disambiguation/category/template pages during ingestion")
    p_update.add_argument("--skip-fts", action="store_true", help="Skip building FTS5 fuzzy index (much faster; exact lookups & checks still work)")
    p_update.add_argument("--version", default=None, help="Optional dump version tag")
    p_update.add_argument("--no-atomic", action="store_true", help="Update DB in-place instead of staging + atomic swap")
    p_update.set_defaults(func=_cmd_update)

    # kdb status
    p_status = sub.add_parser(
        "status",
        parents=[common],
        help="Show database statistics and ingested source versions",
    )
    p_status.set_defaults(func=_cmd_status)

    # kdb sources
    p_sources = sub.add_parser(
        "sources",
        parents=[common],
        help="List all registered data source plugins",
    )
    p_sources.set_defaults(func=_cmd_sources)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.from_env(
        db_path=getattr(args, "db", None),
        env_file=getattr(args, "env_file", None),
    )
    try:
        return int(args.func(args, settings))
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

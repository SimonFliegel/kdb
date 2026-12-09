"""Ingestion and atomic dump-update orchestration."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from kdb.models import Claim, Entity, SourceInfo
from kdb.sources.base import DataSource, IngestOptions
from kdb.storage.base import KnowledgeStore
from kdb.storage.sqlite_store import SQLiteKnowledgeStore

ProgressCallback = Callable[[int, int], None]


def _default_version(dump_path: Path) -> str:
    mtime = datetime.fromtimestamp(dump_path.stat().st_mtime, tz=timezone.utc)
    return f"{dump_path.name}@{mtime.strftime('%Y-%m-%dT%H:%M:%SZ')}"


def ingest_file(
    store: KnowledgeStore,
    source: DataSource,
    dump_path: Path,
    *,
    options: IngestOptions | None = None,
    replace_source: bool = True,
    bulk_load: bool | None = None,
    skip_fts: bool = False,
    batch_size: int = 1000,
    version: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> SourceInfo:
    """Stream a local dump file into `store` in batches and record source metadata."""
    if not dump_path.exists():
        raise FileNotFoundError(f"Dump file not found: {dump_path}")

    store.initialize()
    if replace_source:
        store.clear_source(source.name)

    use_bulk = replace_source if bulk_load is None else bulk_load
    entity_batch: list[Entity] = []
    claim_batch: list[Claim] = []
    total_entities = 0
    total_claims = 0

    if use_bulk:
        store.begin_bulk_load(skip_fts=skip_fts)
    try:
        for entity, claims in source.stream_entities(dump_path, options=options):
            entity_batch.append(entity)
            claim_batch.extend(claims)
            total_entities += 1
            total_claims += len(claims)

            if len(entity_batch) >= batch_size:
                store.upsert_batch(entity_batch, claim_batch)
                entity_batch.clear()
                claim_batch.clear()
                if progress_callback:
                    progress_callback(total_entities, total_claims)

        if entity_batch or claim_batch:
            store.upsert_batch(entity_batch, claim_batch)
            if progress_callback:
                progress_callback(total_entities, total_claims)
    finally:
        if use_bulk:
            store.end_bulk_load()
        else:
            store.analyze()

    info = SourceInfo(
        name=source.name,
        dump_location=str(dump_path.resolve()),
        version=version or _default_version(dump_path),
        updated_at=datetime.now(tz=timezone.utc).isoformat(),
        entity_count=total_entities,
        claim_count=total_claims,
        metadata={
            "language": (options.language if options else "en"),
            "properties": sorted(options.properties) if (options and options.properties) else None,
            "max_entities": options.max_entities if options else None,
        },
    )
    store.record_source_update(info)
    return info


def update_source(
    db_path: Path,
    source: DataSource,
    *,
    dump_path: Path | None = None,
    url: str | None = None,
    dumps_dir: Path = Path("dumps"),
    options: IngestOptions | None = None,
    batch_size: int = 1000,
    atomic: bool = True,
    skip_fts: bool = False,
    version: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> SourceInfo:
    """Download (if needed) and ingest a data source, optionally via atomic staging swap.

    When `atomic=True`, updates are applied to a staging copy of the database
    (preserving any other data sources already present) and atomically swapped
    into place so concurrent readers never observe a half-updated database.
    """
    resolved_dump = dump_path
    if resolved_dump is None:
        resolved_dump = source.download(dumps_dir, url=url)

    if not atomic or str(db_path) == ":memory:":
        with SQLiteKnowledgeStore(db_path) as store:
            return ingest_file(
                store,
                source,
                resolved_dump,
                options=options,
                replace_source=True,
                skip_fts=skip_fts,
                batch_size=batch_size,
                version=version,
                progress_callback=progress_callback,
            )

    db_path.parent.mkdir(parents=True, exist_ok=True)
    staging_path = db_path.with_suffix(db_path.suffix + ".staging")
    for leftover in (
        staging_path,
        Path(f"{staging_path}-wal"),
        Path(f"{staging_path}-shm"),
    ):
        if leftover.exists():
            leftover.unlink()

    if db_path.exists():
        # Copy live DB into staging so other ingested data sources remain intact
        shutil.copy2(db_path, staging_path)

    try:
        with SQLiteKnowledgeStore(staging_path) as staging_store:
            info = ingest_file(
                staging_store,
                source,
                resolved_dump,
                options=options,
                replace_source=True,
                skip_fts=skip_fts,
                batch_size=batch_size,
                version=version,
                progress_callback=progress_callback,
            )
            # Checkpoint WAL into main staging file before atomic replace
            staging_store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        # Remove stale sidecar files on target if any, then atomically replace
        for sidecar in (Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
            if sidecar.exists():
                sidecar.unlink()
        os.replace(staging_path, db_path)
        return info
    except Exception:
        for leftover in (
            staging_path,
            Path(f"{staging_path}-wal"),
            Path(f"{staging_path}-shm"),
        ):
            if leftover.exists():
                leftover.unlink()
        raise

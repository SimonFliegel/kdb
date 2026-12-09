"""High-level Python API for embedding kdb in other Python projects."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from kdb.checker.engine import KnowledgeChecker, _is_exact_entity_match
from kdb.config import Settings
from kdb.models import CheckResult, Claim, Entity, FactQuery, SourceInfo
from kdb.pipeline.updater import ProgressCallback, ingest_file, update_source
from kdb.sources import IngestOptions, get_source
from kdb.sources.registry import SourceRegistry, default_registry
from kdb.storage.base import KnowledgeStore
from kdb.storage.sqlite_store import SQLiteKnowledgeStore


def _coerce_query(
    item: FactQuery | tuple[str, str, str] | dict[str, Any],
) -> FactQuery:
    if isinstance(item, FactQuery):
        return item
    if isinstance(item, tuple) and len(item) == 3:
        return FactQuery(subject=item[0], predicate=item[1], expected_object=item[2])
    if isinstance(item, dict):
        expected = item.get("expected_object", item.get("object", ""))
        return FactQuery(
            subject=str(item["subject"]),
            predicate=str(item["predicate"]),
            expected_object=str(expected),
            source=item.get("source"),
        )
    raise TypeError(
        f"Unsupported query item {item!r}; expected FactQuery, 3-tuple, or dict."
    )


class KnowledgeBase:
    """Ergonomic Python client for querying, checking, and updating a kdb store.

    Example:
        with KnowledgeBase("knowledge.db") as kb:
            result = kb.check("Douglas Adams", "place of birth", "Cambridge")
            print(result.status, result.confidence)
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        env_file: str | Path | None = None,
        store: KnowledgeStore | None = None,
        registry: SourceRegistry | None = None,
    ) -> None:
        self.settings = Settings.from_env(db_path=db_path, env_file=env_file)
        self._owns_store = store is None
        self.store: KnowledgeStore = store or SQLiteKnowledgeStore(self.settings.db_path)
        self.store.initialize()
        self.registry = registry or default_registry
        self.checker = KnowledgeChecker(self.store, registry=self.registry)

    def close(self) -> None:
        """Close the underlying store if owned by this KnowledgeBase instance."""
        if self._owns_store:
            self.store.close()

    def __enter__(self) -> KnowledgeBase:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def check(
        self,
        subject: str,
        predicate: str,
        expected_object: str,
        *,
        source: str | None = None,
    ) -> CheckResult:
        """Verify a single (subject, predicate, expected_object) claim."""
        return self.checker.check(
            FactQuery(
                subject=subject,
                predicate=predicate,
                expected_object=expected_object,
                source=source,
            )
        )

    def check_batch(
        self,
        queries: Iterable[FactQuery | tuple[str, str, str] | dict[str, Any]],
    ) -> list[CheckResult]:
        """Verify an iterable of FactQuery objects, (subject, predicate, object) tuples, or dicts."""
        return self.checker.check_batch(_coerce_query(q) for q in queries)

    def lookup(
        self,
        query: str,
        *,
        source: str | None = None,
        limit: int = 5,
        exact: bool = False,
        language: str | None = None,
        include_meta: bool = False,
    ) -> list[Entity]:
        """Search entities by canonical ID, external ID, label, alias, or FTS."""
        return self.store.find_entities(
            query,
            source=source,
            limit=limit,
            exact=exact,
            language=language,
            include_meta=include_meta,
        )

    def exists(
        self,
        term: str,
        *,
        source: str | None = None,
        exact: bool = True,
        language: str | None = None,
        include_meta: bool = False,
    ) -> bool:
        """Check whether an entity/term exists in the knowledge base (useful for pseudo-word checks)."""
        matches = self.store.find_entities(
            term,
            source=source,
            limit=5,
            exact=exact,
            language=language,
            include_meta=include_meta,
        )
        if not matches:
            return False
        if not exact:
            return True
        return any(_is_exact_entity_match(ent, term) for ent in matches)

    def get_entity(self, entity_id: str) -> Entity | None:
        """Fetch an entity by its canonical ID (e.g. 'wikidata:Q42')."""
        return self.store.get_entity(entity_id)

    def get_claims(
        self,
        subject_id: str,
        *,
        predicates: Sequence[str] | None = None,
        source: str | None = None,
    ) -> list[Claim]:
        """Fetch claims for a canonical subject ID."""
        return self.store.get_claims(subject_id, predicates=predicates, source=source)

    def ingest(
        self,
        source_name: str,
        dump_path: str | Path,
        *,
        language: str | None = None,
        properties: set[str] | None = None,
        max_entities: int | None = None,
        replace_source: bool = True,
        version: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> SourceInfo:
        """Ingest a local dump file directly into this store."""
        source = self.registry.get(source_name)
        resolved_props = properties
        if resolved_props is None and self.settings.default_properties:
            resolved_props = set(self.settings.default_properties)
        options = IngestOptions(
            language=language or self.settings.default_language,
            properties=resolved_props,
            max_entities=max_entities,
        )
        return ingest_file(
            self.store,
            source,
            Path(dump_path),
            options=options,
            replace_source=replace_source,
            batch_size=self.settings.batch_size,
            version=version,
            progress_callback=progress_callback,
        )

    def update(
        self,
        source_name: str = "wikidata",
        *,
        dump_path: str | Path | None = None,
        url: str | None = None,
        language: str | None = None,
        properties: set[str] | None = None,
        max_entities: int | None = None,
        atomic: bool = True,
        version: str | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> SourceInfo:
        """Download (if needed) and update a source, optionally via atomic staging swap."""
        source = get_source(source_name) if self.registry is default_registry else self.registry.get(source_name)
        resolved_props = properties
        if resolved_props is None and self.settings.default_properties:
            resolved_props = set(self.settings.default_properties)
        options = IngestOptions(
            language=language or self.settings.default_language,
            properties=resolved_props,
            max_entities=max_entities,
        )
        resolved_url = url
        if resolved_url is None and source.name == "wikidata":
            resolved_url = self.settings.wikidata_dump_url

        if atomic and self._owns_store:
            # Close handle before atomic file swap, then let next call reopen cleanly
            self.store.close()
        try:
            return update_source(
                self.settings.db_path,
                source,
                dump_path=Path(dump_path) if dump_path else None,
                url=resolved_url,
                dumps_dir=self.settings.dumps_dir,
                options=options,
                batch_size=self.settings.batch_size,
                atomic=atomic,
                version=version,
                progress_callback=progress_callback,
            )
        finally:
            if atomic and self._owns_store:
                self.store.initialize()

    def status(self) -> dict[str, Any]:
        """Return database statistics and ingested source metadata."""
        return self.store.stats()


def open_db(
    db_path: str | Path | None = None,
    *,
    env_file: str | Path | None = None,
) -> KnowledgeBase:
    """Open a KnowledgeBase using settings from `.env`, environment variables, or `db_path`."""
    return KnowledgeBase(db_path=db_path, env_file=env_file)

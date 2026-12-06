"""Abstract storage interface so backends (SQLite, DuckDB, Postgres, etc.) are swappable."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from kdb.models import Claim, Entity, SourceInfo


class KnowledgeStore(ABC):
    """Abstract base class for knowledge database storage backends."""

    @abstractmethod
    def initialize(self) -> None:
        """Create schemas, tables, and indexes if they do not exist."""

    @abstractmethod
    def close(self) -> None:
        """Release underlying database connections or handles."""

    @abstractmethod
    def upsert_batch(self, entities: Sequence[Entity], claims: Sequence[Claim]) -> None:
        """Insert or update a batch of entities and their claims transactionally."""

    @abstractmethod
    def clear_source(self, source: str) -> None:
        """Remove all entities, claims, and metadata belonging to a specific data source."""

    @abstractmethod
    def get_entity(self, entity_id: str) -> Entity | None:
        """Fetch a single entity by its canonical ID (e.g. 'wikidata:Q42')."""

    @abstractmethod
    def find_entities(
        self,
        query: str,
        source: str | None = None,
        limit: int = 10,
        *,
        exact: bool = False,
        language: str | None = None,
    ) -> list[Entity]:
        """Resolve an entity by canonical ID, external ID, label, alias, or text search."""

    @abstractmethod
    def get_claims(
        self,
        subject_id: str,
        predicates: Sequence[str] | None = None,
        source: str | None = None,
    ) -> list[Claim]:
        """Return claims for a subject, optionally filtered by predicate(s) and source."""

    @abstractmethod
    def record_source_update(self, info: SourceInfo) -> None:
        """Persist metadata about a completed data source ingestion/update."""

    @abstractmethod
    def list_sources(self) -> list[SourceInfo]:
        """Return ingestion metadata for all populated data sources."""

    @abstractmethod
    def stats(self) -> dict[str, Any]:
        """Return summary statistics (entity count, claim count, sources)."""

    def __enter__(self) -> KnowledgeStore:
        self.initialize()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

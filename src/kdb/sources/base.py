"""Abstract DataSource interface for pluggable knowledge sources.

To add a new data source (e.g., DBpedia, Wikipedia, custom JSON/CSV):
1. Subclass `DataSource` and implement `stream_entities(...)`.
2. Optionally override `download(...)` and `resolve_predicate_aliases(...)`.
3. Register an instance with `kdb.sources.register_source(MySource())`.
"""

from __future__ import annotations

import shutil
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from kdb.models import Claim, Entity


@dataclass(slots=True)
class IngestOptions:
    """Common ingestion options supported across data sources."""

    language: str = "en"
    properties: set[str] | None = None
    max_entities: int | None = None
    workers: int = 1
    require_label: bool = False
    include_meta: bool = False
    extra: dict[str, object] = field(default_factory=dict)


class DataSource(ABC):
    """Abstract base class for any ingestible knowledge data source."""

    name: str
    description: str
    default_dump_url: str | None = None

    @abstractmethod
    def stream_entities(
        self,
        dump_path: Path,
        options: IngestOptions | None = None,
    ) -> Iterator[tuple[Entity, list[Claim]]]:
        """Stream normalized (Entity, list[Claim]) pairs from a local dump file.

        Implementations should stream lazily so multi-gigabyte dumps can be
        ingested with constant memory usage.
        """

    def download(
        self,
        dest_dir: Path,
        url: str | None = None,
        filename: str | None = None,
    ) -> Path:
        """Download the latest dump to `dest_dir` and return the local file path."""
        target_url = url or self.default_dump_url
        if not target_url:
            raise ValueError(
                f"Data source '{self.name}' has no default dump URL; pass --url or --file."
            )

        dest_dir.mkdir(parents=True, exist_ok=True)
        out_name = filename or Path(target_url.split("?")[0]).name or f"{self.name}-dump"
        dest_path = dest_dir / out_name
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")

        req = urllib.request.Request(
            target_url,
            headers={"User-Agent": "kdb/0.1 (local knowledge base updater)"},
        )
        with urllib.request.urlopen(req) as resp, tmp_path.open("wb") as out:
            shutil.copyfileobj(resp, out, length=1024 * 1024)

        tmp_path.replace(dest_path)
        return dest_path

    def resolve_predicate_aliases(self, predicate: str) -> list[str]:
        """Expand a human-readable predicate or ID into candidate predicate keys."""
        return [predicate]

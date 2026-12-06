"""Registry for pluggable knowledge data sources."""

from __future__ import annotations

from kdb.sources.base import DataSource


class SourceRegistry:
    """In-memory registry mapping source names to DataSource implementations."""

    def __init__(self) -> None:
        self._sources: dict[str, DataSource] = {}

    def register(self, source: DataSource) -> None:
        self._sources[source.name.lower()] = source

    def get(self, name: str) -> DataSource:
        key = name.lower()
        if key not in self._sources:
            available = ", ".join(sorted(self._sources)) or "<none>"
            raise KeyError(f"Unknown data source '{name}'. Available sources: {available}")
        return self._sources[key]

    def list_sources(self) -> list[DataSource]:
        return [self._sources[k] for k in sorted(self._sources)]


default_registry = SourceRegistry()


def register_source(source: DataSource) -> None:
    default_registry.register(source)


def get_source(name: str) -> DataSource:
    return default_registry.get(name)


def list_sources() -> list[DataSource]:
    return default_registry.list_sources()

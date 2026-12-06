"""Pluggable knowledge data sources.

Importing this package registers all built-in data sources (currently Wikidata).
"""

from kdb.sources.base import DataSource, IngestOptions
from kdb.sources.registry import SourceRegistry, default_registry, get_source, list_sources, register_source
from kdb.sources.wikidata import WikidataSource

# Register built-in sources
register_source(WikidataSource())

__all__ = [
    "DataSource",
    "IngestOptions",
    "SourceRegistry",
    "WikidataSource",
    "default_registry",
    "get_source",
    "list_sources",
    "register_source",
]

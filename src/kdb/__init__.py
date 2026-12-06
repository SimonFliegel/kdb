"""kdb — Modular local knowledge database for LLM knowledge checking."""

from kdb.checker.engine import KnowledgeChecker
from kdb.client import KnowledgeBase, open_db
from kdb.config import Settings
from kdb.models import CheckResult, CheckStatus, Claim, Entity, FactQuery, SourceInfo
from kdb.sources import DataSource, IngestOptions, get_source, list_sources, register_source
from kdb.storage import KnowledgeStore, SQLiteKnowledgeStore

__version__ = "0.1.0"

__all__ = [
    "CheckResult",
    "CheckStatus",
    "Claim",
    "DataSource",
    "Entity",
    "FactQuery",
    "IngestOptions",
    "KnowledgeBase",
    "KnowledgeChecker",
    "KnowledgeStore",
    "SQLiteKnowledgeStore",
    "Settings",
    "SourceInfo",
    "__version__",
    "get_source",
    "list_sources",
    "open_db",
    "register_source",
]

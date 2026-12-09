"""SQLite + FTS5 implementation of KnowledgeStore."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from kdb.models import Claim, Entity, SourceInfo
from kdb.storage.base import KnowledgeStore

_FTS_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

_SECONDARY_INDEX_NAMES = (
    # Legacy single-column names (dropped during bulk load if present)
    "idx_entities_external",
    "idx_entities_label_norm",
    "idx_aliases_norm",
    # Composite lookup indexes (high-selectivity key first)
    "idx_entities_external_src_lang",
    "idx_entities_label_norm_src_lang",
    "idx_entities_source",
    "idx_aliases_norm_src",
    "idx_aliases_source",
    "idx_claims_subject_pred",
    "idx_claims_subject_pred_lbl",
    "idx_claims_source",
)

_SECONDARY_INDEXES_SQL = """
CREATE INDEX IF NOT EXISTS idx_entities_external_src_lang ON entities(external_id, source, language);
CREATE INDEX IF NOT EXISTS idx_entities_label_norm_src_lang ON entities(label_norm, source, language);
CREATE INDEX IF NOT EXISTS idx_entities_source ON entities(source);
CREATE INDEX IF NOT EXISTS idx_aliases_norm_src ON entity_aliases(alias_norm, source, entity_id);
CREATE INDEX IF NOT EXISTS idx_aliases_source ON entity_aliases(source);
CREATE INDEX IF NOT EXISTS idx_claims_subject_pred ON claims(subject_id, predicate_norm);
CREATE INDEX IF NOT EXISTS idx_claims_subject_pred_lbl ON claims(subject_id, predicate_label_norm);
CREATE INDEX IF NOT EXISTS idx_claims_source ON claims(source);
"""


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _numeric_id_sort_value(external_id: str) -> int:
    """Extract numeric portion of IDs like 'Q90' -> 90 for fallback popularity ranking."""
    if len(external_id) > 1 and external_id[0] in ("Q", "P", "L") and external_id[1:].isdigit():
        return int(external_id[1:])
    if external_id.isdigit():
        return int(external_id)
    return 10**18


_META_DESCRIPTIONS: frozenset[str] = frozenset(
    {
        "wikimedia disambiguation page",
        "wikipedia disambiguation page",
        "wikimedia human name disambiguation page",
        "wikimedia category",
        "wikimedia disambiguation category",
        "wikimedia template",
        "wikimedia module",
        "wikimedia project page",
        "wikimedia user language template",
    }
)


def _is_meta_entity_row(row: sqlite3.Row) -> bool:
    """Return True if a row represents Wikimedia navigation/plumbing rather than a real entity."""
    desc = _norm(row["description"] or "")
    if not desc:
        return False
    if desc in _META_DESCRIPTIONS:
        return True
    return desc.startswith(("wikimedia disambiguation", "wikipedia disambiguation"))


def _row_popularity_key(row: sqlite3.Row) -> tuple[int, int, int]:
    """Rank candidate rows: higher popularity (sitelinks) first, then has description, then lower Q-ID."""
    popularity = int(row["popularity"] or 0)
    has_desc = 1 if (row["description"] or "").strip() else 0
    return (-popularity, -has_desc, _numeric_id_sort_value(row["external_id"]))


class SQLiteKnowledgeStore(KnowledgeStore):
    """Fast local knowledge store backed by SQLite with B-tree indexes and FTS5."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None
        self._in_bulk_load = False
        self._skip_fts = False

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            if str(self.db_path) != ":memory:":
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path))
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
        return self._conn

    def initialize(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                external_id TEXT NOT NULL,
                label TEXT NOT NULL,
                label_norm TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT 'en',
                url TEXT,
                popularity INTEGER NOT NULL DEFAULT 0,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS entity_aliases (
                entity_id TEXT NOT NULL,
                source TEXT NOT NULL,
                alias TEXT NOT NULL,
                alias_norm TEXT NOT NULL,
                PRIMARY KEY (entity_id, alias),
                FOREIGN KEY (entity_id) REFERENCES entities(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_id TEXT NOT NULL,
                predicate TEXT NOT NULL,
                predicate_norm TEXT NOT NULL,
                predicate_label TEXT,
                predicate_label_norm TEXT,
                object_id TEXT,
                object_value TEXT NOT NULL,
                datatype TEXT NOT NULL DEFAULT 'string',
                source TEXT NOT NULL,
                qualifiers_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE TABLE IF NOT EXISTS sources (
                name TEXT PRIMARY KEY,
                dump_location TEXT NOT NULL,
                version TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                entity_count INTEGER NOT NULL DEFAULT 0,
                claim_count INTEGER NOT NULL DEFAULT 0,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
                entity_id UNINDEXED,
                source UNINDEXED,
                label,
                aliases_text
            );
            """
            + _SECONDARY_INDEXES_SQL
        )
        # Lightweight migrations for existing databases (O(1) metadata-only ALTER TABLE)
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(entities)").fetchall()
        }
        if "url" not in cols:
            self.conn.execute("ALTER TABLE entities ADD COLUMN url TEXT")
        if "popularity" not in cols:
            self.conn.execute(
                "ALTER TABLE entities ADD COLUMN popularity INTEGER NOT NULL DEFAULT 0"
            )
        self.conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def begin_bulk_load(self, *, skip_fts: bool = False) -> None:
        """Optimize SQLite for massive bulk ingestion by deferring indexes and WAL."""
        self.initialize()
        self._in_bulk_load = True
        self._skip_fts = skip_fts
        self.conn.execute("PRAGMA foreign_keys = OFF;")
        self.conn.execute("PRAGMA journal_mode = OFF;")
        self.conn.execute("PRAGMA synchronous = OFF;")
        self.conn.execute("PRAGMA temp_store = MEMORY;")
        self.conn.execute("PRAGMA cache_size = -2000000;")  # ~2 GB page cache
        with self.conn:
            for idx_name in _SECONDARY_INDEX_NAMES:
                self.conn.execute(f"DROP INDEX IF EXISTS {idx_name}")

    def end_bulk_load(self) -> None:
        """Rebuild secondary indexes and (optionally) FTS5, then restore safe pragmas."""
        if not self._in_bulk_load:
            return
        try:
            with self.conn:
                self.conn.executescript(_SECONDARY_INDEXES_SQL)
                if not self._skip_fts:
                    self.conn.execute("DELETE FROM entities_fts")
                    self.conn.execute(
                        """
                        INSERT INTO entities_fts (entity_id, source, label, aliases_text)
                        SELECT
                            e.id,
                            e.source,
                            e.label,
                            COALESCE(GROUP_CONCAT(a.alias, ' | '), '')
                        FROM entities e
                        LEFT JOIN entity_aliases a ON a.entity_id = e.id
                        GROUP BY e.id
                        """
                    )
                self.conn.execute("ANALYZE;")
        finally:
            self._in_bulk_load = False
            self._skip_fts = False
            self.conn.execute("PRAGMA journal_mode = WAL;")
            self.conn.execute("PRAGMA synchronous = NORMAL;")
            self.conn.execute("PRAGMA foreign_keys = ON;")

    def analyze(self) -> None:
        """Populate sqlite_stat1 so SQLite picks high-selectivity lookup indexes."""
        self.conn.execute("ANALYZE;")
        self.conn.commit()

    def upsert_batch(self, entities: Sequence[Entity], claims: Sequence[Claim]) -> None:
        if not entities and not claims:
            return
        with self.conn:
            if entities:
                if not self._in_bulk_load:
                    entity_ids = [e.id for e in entities]
                    placeholders = ",".join("?" for _ in entity_ids)
                    # Remove previous aliases, FTS rows, and claims for re-ingested entities
                    self.conn.execute(
                        f"DELETE FROM entity_aliases WHERE entity_id IN ({placeholders})",
                        entity_ids,
                    )
                    self.conn.execute(
                        f"DELETE FROM entities_fts WHERE entity_id IN ({placeholders})",
                        entity_ids,
                    )
                    self.conn.execute(
                        f"DELETE FROM claims WHERE subject_id IN ({placeholders})",
                        entity_ids,
                    )

                self.conn.executemany(
                    """
                    INSERT OR REPLACE INTO entities (
                        id, source, external_id, label, label_norm,
                        description, language, url, popularity, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            e.id,
                            e.source,
                            e.external_id,
                            e.label,
                            _norm(e.label),
                            e.description,
                            e.language,
                            e.url,
                            e.popularity,
                            json.dumps(e.metadata, ensure_ascii=False) if e.metadata else "{}",
                        )
                        for e in entities
                    ],
                )

                alias_rows = [
                    (e.id, e.source, alias, _norm(alias))
                    for e in entities
                    for alias in dict.fromkeys(a.strip() for a in e.aliases if a.strip())
                ]
                if alias_rows:
                    self.conn.executemany(
                        """
                        INSERT OR IGNORE INTO entity_aliases (entity_id, source, alias, alias_norm)
                        VALUES (?, ?, ?, ?)
                        """,
                        alias_rows,
                    )

                if not self._in_bulk_load:
                    self.conn.executemany(
                        """
                        INSERT INTO entities_fts (entity_id, source, label, aliases_text)
                        VALUES (?, ?, ?, ?)
                        """,
                        [
                            (e.id, e.source, e.label, " | ".join(e.aliases))
                            for e in entities
                        ],
                    )

            if claims:
                self.conn.executemany(
                    """
                    INSERT INTO claims (
                        subject_id, predicate, predicate_norm,
                        predicate_label, predicate_label_norm,
                        object_id, object_value, datatype, source, qualifiers_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            c.subject_id,
                            c.predicate,
                            _norm(c.predicate),
                            c.predicate_label,
                            _norm(c.predicate_label) if c.predicate_label else None,
                            c.object_id,
                            c.object_value,
                            c.datatype,
                            c.source,
                            json.dumps(c.qualifiers, ensure_ascii=False) if c.qualifiers else "{}",
                        )
                        for c in claims
                    ],
                )

    def clear_source(self, source: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM claims WHERE source = ?", (source,))
            self.conn.execute("DELETE FROM entity_aliases WHERE source = ?", (source,))
            self.conn.execute("DELETE FROM entities_fts WHERE source = ?", (source,))
            self.conn.execute("DELETE FROM entities WHERE source = ?", (source,))
            self.conn.execute("DELETE FROM sources WHERE name = ?", (source,))

    def _hydrate_entities(self, rows: Sequence[sqlite3.Row]) -> list[Entity]:
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        placeholders = ",".join("?" for _ in ids)
        alias_rows = self.conn.execute(
            f"SELECT entity_id, alias FROM entity_aliases WHERE entity_id IN ({placeholders})",
            ids,
        ).fetchall()
        aliases_by_id: dict[str, list[str]] = {}
        for arow in alias_rows:
            aliases_by_id.setdefault(arow["entity_id"], []).append(arow["alias"])

        return [
            Entity(
                id=row["id"],
                source=row["source"],
                external_id=row["external_id"],
                label=row["label"],
                description=row["description"],
                aliases=aliases_by_id.get(row["id"], []),
                language=row["language"],
                url=row["url"],
                popularity=int(row["popularity"] or 0),
                metadata=json.loads(row["metadata_json"]),
            )
            for row in rows
        ]

    def get_entity(self, entity_id: str) -> Entity | None:
        row = self.conn.execute(
            "SELECT * FROM entities WHERE id = ?", (entity_id,)
        ).fetchone()
        if row is None:
            return None
        return self._hydrate_entities([row])[0]

    def find_entities(
        self,
        query: str,
        source: str | None = None,
        limit: int = 10,
        *,
        exact: bool = False,
        language: str | None = None,
        include_meta: bool = False,
    ) -> list[Entity]:
        q_raw = query.strip()
        if not q_raw:
            return []
        q_norm = _norm(q_raw)

        seen_ids: list[str] = []
        collected_rows: list[sqlite3.Row] = []

        def _add_rows(rows: Sequence[sqlite3.Row]) -> None:
            for r in rows:
                if r["id"] not in seen_ids:
                    seen_ids.append(r["id"])
                    collected_rows.append(r)
                    if len(collected_rows) >= limit:
                        return

        filter_clauses: list[str] = []
        filter_params: list[Any] = []
        if source:
            filter_clauses.append("source = ?")
            filter_params.append(source)
        if language:
            filter_clauses.append("language = ?")
            filter_params.append(language)
        extra_where = (" AND " + " AND ".join(filter_clauses)) if filter_clauses else ""

        join_clauses: list[str] = []
        if source:
            join_clauses.append("e.source = ?")
        if language:
            join_clauses.append("e.language = ?")
        join_where = (" AND " + " AND ".join(join_clauses)) if join_clauses else ""

        # Fetch a bounded candidate pool per match tier so we can rank by popularity
        # (sitelinks when available, else description + lower numeric Q-ID) before slicing.
        candidate_limit = max(limit * 20, 100)

        # 1. Exact canonical ID match
        _add_rows(
            self.conn.execute(
                f"SELECT * FROM entities WHERE id = ?{extra_where} LIMIT ?",
                (q_raw, *filter_params, limit),
            ).fetchall()
        )
        if len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 2. Exact external ID match (e.g. "Q42")
        ext_rows = self.conn.execute(
            f"SELECT * FROM entities WHERE external_id = ?{extra_where} LIMIT ?",
            (q_raw, *filter_params, candidate_limit),
        ).fetchall()
        ext_rows.sort(key=_row_popularity_key)
        _add_rows(ext_rows)
        if len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 3 & 4. Merge exact normalized label matches and exact normalized alias matches
        # before ranking by popularity, so obscure label matches cannot crowd out
        # famous alias matches (e.g. "Firefox" -> Mozilla Firefox Q698, "SIP" -> Q109133).
        label_rows = self.conn.execute(
            f"SELECT * FROM entities WHERE label_norm = ?{extra_where} LIMIT ?",
            (q_norm, *filter_params, candidate_limit),
        ).fetchall()

        alias_clauses: list[str] = []
        alias_params: list[Any] = []
        if source:
            alias_clauses.append("a.source = ?")
            alias_params.append(source)
        if language:
            alias_clauses.append("e.language = ?")
            alias_params.append(language)
        alias_where = (" AND " + " AND ".join(alias_clauses)) if alias_clauses else ""

        alias_rows = self.conn.execute(
            f"""
            SELECT e.* FROM entity_aliases a
            CROSS JOIN entities e ON e.id = a.entity_id
            WHERE a.alias_norm = ?{alias_where}
            LIMIT ?
            """,
            (q_norm, *alias_params, candidate_limit),
        ).fetchall()

        merged_by_id: dict[str, tuple[sqlite3.Row, int]] = {}
        for row in label_rows:
            if not include_meta and _is_meta_entity_row(row):
                continue
            merged_by_id[row["id"]] = (row, 0)  # 0 = label match tie-breaker
        for row in alias_rows:
            if not include_meta and _is_meta_entity_row(row):
                continue
            if row["id"] not in merged_by_id:
                merged_by_id[row["id"]] = (row, 1)  # 1 = alias match tie-breaker

        merged_rows = sorted(
            merged_by_id.values(),
            key=lambda item: (*_row_popularity_key(item[0]), item[1]),
        )
        _add_rows([row for row, _ in merged_rows])
        if exact or len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 5. FTS5 search fallback for partial/fuzzy queries
        tokens = _FTS_TOKEN_RE.findall(q_raw)
        if tokens:
            fts_query = " ".join(f'"{t}"*' for t in tokens)
            try:
                fts_rows = self.conn.execute(
                    f"""
                    SELECT e.* FROM entities_fts f
                    CROSS JOIN entities e ON e.id = f.entity_id
                    WHERE entities_fts MATCH ?{join_where}
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, *filter_params, candidate_limit),
                ).fetchall()
                if not include_meta:
                    fts_rows = [r for r in fts_rows if not _is_meta_entity_row(r)]
                _add_rows(fts_rows)
            except sqlite3.OperationalError:
                pass

        return self._hydrate_entities(collected_rows[:limit])

    def get_claims(
        self,
        subject_id: str,
        predicates: Sequence[str] | None = None,
        source: str | None = None,
    ) -> list[Claim]:
        sql = "SELECT * FROM claims WHERE subject_id = ?"
        params: list[Any] = [subject_id]

        if predicates:
            norm_preds = list(dict.fromkeys(_norm(p) for p in predicates if p.strip()))
            if norm_preds:
                ph = ",".join("?" for _ in norm_preds)
                sql += f" AND (predicate_norm IN ({ph}) OR predicate_label_norm IN ({ph}))"
                params.extend(norm_preds)
                params.extend(norm_preds)

        if source:
            sql += " AND source = ?"
            params.append(source)

        rows = self.conn.execute(sql, params).fetchall()
        return [
            Claim(
                subject_id=r["subject_id"],
                predicate=r["predicate"],
                predicate_label=r["predicate_label"],
                object_id=r["object_id"],
                object_value=r["object_value"],
                datatype=r["datatype"],
                source=r["source"],
                qualifiers=json.loads(r["qualifiers_json"]),
            )
            for r in rows
        ]

    def record_source_update(self, info: SourceInfo) -> None:
        with self.conn:
            self.conn.execute(
                """
                INSERT OR REPLACE INTO sources (
                    name, dump_location, version, updated_at,
                    entity_count, claim_count, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    info.name,
                    info.dump_location,
                    info.version,
                    info.updated_at,
                    info.entity_count,
                    info.claim_count,
                    json.dumps(info.metadata, ensure_ascii=False),
                ),
            )

    def list_sources(self) -> list[SourceInfo]:
        rows = self.conn.execute("SELECT * FROM sources ORDER BY name").fetchall()
        return [
            SourceInfo(
                name=r["name"],
                dump_location=r["dump_location"],
                version=r["version"],
                updated_at=r["updated_at"],
                entity_count=r["entity_count"],
                claim_count=r["claim_count"],
                metadata=json.loads(r["metadata_json"]),
            )
            for r in rows
        ]

    def stats(self) -> dict[str, Any]:
        entity_count = self.conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
        claim_count = self.conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
        return {
            "db_path": str(self.db_path),
            "entity_count": entity_count,
            "claim_count": claim_count,
            "sources": [s.to_dict() for s in self.list_sources()],
        }

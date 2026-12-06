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


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


class SQLiteKnowledgeStore(KnowledgeStore):
    """Fast local knowledge store backed by SQLite with B-tree indexes and FTS5."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: sqlite3.Connection | None = None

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

            CREATE INDEX IF NOT EXISTS idx_entities_external ON entities(external_id);
            CREATE INDEX IF NOT EXISTS idx_entities_label_norm ON entities(label_norm);
            CREATE INDEX IF NOT EXISTS idx_entities_source ON entities(source);
            CREATE INDEX IF NOT EXISTS idx_aliases_norm ON entity_aliases(alias_norm);
            CREATE INDEX IF NOT EXISTS idx_aliases_source ON entity_aliases(source);
            CREATE INDEX IF NOT EXISTS idx_claims_subject_pred ON claims(subject_id, predicate_norm);
            CREATE INDEX IF NOT EXISTS idx_claims_subject_pred_lbl ON claims(subject_id, predicate_label_norm);
            CREATE INDEX IF NOT EXISTS idx_claims_source ON claims(source);
            """
        )
        # Lightweight migration for existing databases created before `url` existed
        cols = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(entities)").fetchall()
        }
        if "url" not in cols:
            self.conn.execute("ALTER TABLE entities ADD COLUMN url TEXT")
        self.conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def upsert_batch(self, entities: Sequence[Entity], claims: Sequence[Claim]) -> None:
        if not entities and not claims:
            return
        with self.conn:
            if entities:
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
                        description, language, url, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                            json.dumps(e.metadata, ensure_ascii=False),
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
                            json.dumps(c.qualifiers, ensure_ascii=False),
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
        _add_rows(
            self.conn.execute(
                f"SELECT * FROM entities WHERE external_id = ?{extra_where} LIMIT ?",
                (q_raw, *filter_params, limit),
            ).fetchall()
        )
        if len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 3. Exact normalized label match
        _add_rows(
            self.conn.execute(
                f"SELECT * FROM entities WHERE label_norm = ?{extra_where} LIMIT ?",
                (q_norm, *filter_params, limit),
            ).fetchall()
        )
        if len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 4. Exact normalized alias match
        _add_rows(
            self.conn.execute(
                f"""
                SELECT e.* FROM entities e
                JOIN entity_aliases a ON a.entity_id = e.id
                WHERE a.alias_norm = ?{join_where}
                LIMIT ?
                """,
                (q_norm, *filter_params, limit),
            ).fetchall()
        )
        if exact or len(collected_rows) >= limit:
            return self._hydrate_entities(collected_rows[:limit])

        # 5. FTS5 search fallback for partial/fuzzy queries
        tokens = _FTS_TOKEN_RE.findall(q_raw)
        if tokens:
            fts_query = " ".join(f'"{t}"*' for t in tokens)
            try:
                _add_rows(
                    self.conn.execute(
                        f"""
                        SELECT e.* FROM entities_fts f
                        JOIN entities e ON e.id = f.entity_id
                        WHERE entities_fts MATCH ?{join_where}
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (fts_query, *filter_params, limit),
                    ).fetchall()
                )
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

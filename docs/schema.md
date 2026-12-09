# Database Schema

`kdb` stores all normalized knowledge data in a single SQLite database (default: `knowledge.db`) managed by [`SQLiteKnowledgeStore`](../src/kdb/storage/sqlite_store.py).

## Overview

```mermaid
erDiagram
    sources {
        TEXT name PK
        TEXT dump_location
        TEXT version
        TEXT updated_at
        INTEGER entity_count
        INTEGER claim_count
        TEXT metadata_json
    }

    entities {
        TEXT id PK
        TEXT source
        TEXT external_id
        TEXT label
        TEXT label_norm
        TEXT description
        TEXT language
        TEXT url
        INTEGER popularity
        TEXT metadata_json
    }

    entity_aliases {
        TEXT entity_id PK, FK
        TEXT alias PK
        TEXT source
        TEXT alias_norm
    }

    claims {
        INTEGER id PK
        TEXT subject_id
        TEXT predicate
        TEXT predicate_norm
        TEXT predicate_label
        TEXT predicate_label_norm
        TEXT object_id
        TEXT object_value
        TEXT datatype
        TEXT source
        TEXT qualifiers_json
    }

    entities_fts {
        TEXT entity_id
        TEXT source
        TEXT label
        TEXT aliases_text
    }

    entities ||--o{ entity_aliases : "has aliases"
    entities ||--o{ claims : "subject_id"
    entities ||--o| entities_fts : "indexed in (optional)"
    sources ||--o{ entities : "ingested from"
```

---

## Tables

### 1. `entities`

Stores one row per normalized entity across all data sources.

```sql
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
```

| Column | Type | Description |
| :--- | :--- | :--- |
| `id` | `TEXT` (PK) | Canonical namespaced entity ID, e.g. `wikidata:Q42`. |
| `source` | `TEXT` | Data source name, e.g. `wikidata`, `custom`. |
| `external_id` | `TEXT` | Source-native identifier, e.g. `Q42`. |
| `label` | `TEXT` | Primary display label, e.g. `Douglas Adams`. |
| `label_norm` | `TEXT` | Lowercased, whitespace-collapsed `label` used for exact case-insensitive lookups. |
| `description` | `TEXT` | Short entity description. |
| `language` | `TEXT` | ISO language code of `label`/`description`, e.g. `en`. |
| `url` | `TEXT` (nullable) | Canonical source URL, e.g. `http://www.wikidata.org/entity/Q42`. |
| `popularity` | `INTEGER` | Notability/popularity score (for Wikidata, `len(sitelinks)`; defaults to `0` if unavailable). |
| `metadata_json` | `TEXT` | JSON object of source-specific metadata (e.g. `{"wikidata_type": "item"}`). |

---

### 2. `entity_aliases`

Stores alternate names, acronyms, and synonyms for entities.

```sql
CREATE TABLE IF NOT EXISTS entity_aliases (
    entity_id TEXT NOT NULL,
    source TEXT NOT NULL,
    alias TEXT NOT NULL,
    alias_norm TEXT NOT NULL,
    PRIMARY KEY (entity_id, alias),
    FOREIGN KEY (entity_id) REFERENCES entities(id) ON DELETE CASCADE
);
```

| Column | Type | Description |
| :--- | :--- | :--- |
| `entity_id` | `TEXT` (PK, FK) | References `entities(id)`. |
| `source` | `TEXT` | Denormalized data source name so filtered alias queries can hit `idx_aliases_norm_src` before joining `entities`. |
| `alias` | `TEXT` (PK) | Original alias string, e.g. `DNA` or `QAH`. |
| `alias_norm` | `TEXT` | Lowercased, whitespace-collapsed `alias` used for exact case-insensitive lookups. |

---

### 3. `claims`

Stores normalized `(subject, predicate, object)` triples.

```sql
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
```

| Column | Type | Description |
| :--- | :--- | :--- |
| `id` | `INTEGER` (PK) | Auto-incrementing surrogate key. |
| `subject_id` | `TEXT` | Canonical subject entity ID, e.g. `wikidata:Q42`. |
| `predicate` | `TEXT` | Property ID or relation name, e.g. `P19`. |
| `predicate_norm` | `TEXT` | Normalized `predicate` (lowercased, whitespace-collapsed). |
| `predicate_label` | `TEXT` (nullable) | Human-readable predicate label, e.g. `place of birth`. |
| `predicate_label_norm` | `TEXT` (nullable) | Normalized `predicate_label`. |
| `object_id` | `TEXT` (nullable) | Canonical target entity ID if the claim points to another entity, e.g. `wikidata:Q350`. |
| `object_value` | `TEXT` | Literal value (e.g. `1952-03-11`, `42`) or external ID (`Q350`) resolved at query time via `object_id`. |
| `datatype` | `TEXT` | One of `entity`, `string`, `time`, `quantity`, `coordinate`, or `other`. |
| `source` | `TEXT` | Data source name. |
| `qualifiers_json` | `TEXT` | JSON object of optional claim qualifiers. |

---

### 4. `sources`

Tracks ingestion provenance and version metadata per data source.

```sql
CREATE TABLE IF NOT EXISTS sources (
    name TEXT PRIMARY KEY,
    dump_location TEXT NOT NULL,
    version TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    entity_count INTEGER NOT NULL DEFAULT 0,
    claim_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
```

| Column | Type | Description |
| :--- | :--- | :--- |
| `name` | `TEXT` (PK) | Registered source name, e.g. `wikidata`. |
| `dump_location` | `TEXT` | Resolved path to the ingested dump file. |
| `version` | `TEXT` | Version tag (defaults to `<filename>@<mtime>`). |
| `updated_at` | `TEXT` | UTC ISO-8601 timestamp of last ingestion. |
| `entity_count` | `INTEGER` | Number of entities ingested for this source. |
| `claim_count` | `INTEGER` | Number of claims ingested for this source. |
| `metadata_json` | `TEXT` | JSON object recording ingestion options (`language`, `properties`, `max_entities`). |

---

### 5. `entities_fts` (Optional FTS5 Virtual Table)

Full-text search index used as a fallback for partial/fuzzy queries when `--exact` is not set. Populated automatically unless ingested with `--skip-fts`.

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS entities_fts USING fts5(
    entity_id UNINDEXED,
    source UNINDEXED,
    label,
    aliases_text
);
```

---

## Indexes & Query Optimization

High-selectivity lookup keys are placed **first** in composite indexes so each index accelerates both unfiltered queries (`WHERE label_norm = ?`) and filtered queries (`WHERE label_norm = ? AND source = ? AND language = ?`):

```sql
CREATE INDEX IF NOT EXISTS idx_entities_external_src_lang
    ON entities(external_id, source, language);

CREATE INDEX IF NOT EXISTS idx_entities_label_norm_src_lang
    ON entities(label_norm, source, language);

CREATE INDEX IF NOT EXISTS idx_entities_source
    ON entities(source);

CREATE INDEX IF NOT EXISTS idx_aliases_norm_src
    ON entity_aliases(alias_norm, source, entity_id);

CREATE INDEX IF NOT EXISTS idx_aliases_source
    ON entity_aliases(source);

CREATE INDEX IF NOT EXISTS idx_claims_subject_pred
    ON claims(subject_id, predicate_norm);

CREATE INDEX IF NOT EXISTS idx_claims_subject_pred_lbl
    ON claims(subject_id, predicate_label_norm);

CREATE INDEX IF NOT EXISTS idx_claims_source
    ON claims(source);
```

### Runtime Pragmas & Planner Notes

- **Journal & safety:** Normal operation uses `PRAGMA journal_mode = WAL;`, `PRAGMA synchronous = NORMAL;`, and `PRAGMA foreign_keys = ON;`.
- **Bulk ingestion:** `begin_bulk_load()` temporarily disables WAL, `synchronous`, and `foreign_keys`, drops secondary indexes, and raises `cache_size` to ~2 GB; `end_bulk_load()` rebuilds all indexes, optionally populates `entities_fts`, runs `ANALYZE;` (populating `sqlite_stat1`), and restores safe pragmas.
- **Join order:** Alias and FTS5 lookups use `CROSS JOIN` (`FROM entity_aliases a CROSS JOIN entities e` / `FROM entities_fts f CROSS JOIN entities e`) so SQLite always seeks the high-selectivity lookup index first rather than scanning `entities` by `source`.

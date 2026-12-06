# kdb — Local Knowledge Database for LLM Fact Checking

`kdb` is a modular, local-first Python knowledge database and CLI designed for fast LLM knowledge checking without slow live API calls to Wikidata.

It starts with a streaming **Wikidata** JSON dump backend and is architected so you can plug in additional data sources (e.g., DBpedia, Wikipedia, internal CSV/JSON knowledge bases) or swap the storage backend (e.g., DuckDB, Postgres) without changing the CLI or checking engine.

## Architecture

```
src/kdb/
├── models.py          # Canonical source-agnostic Entity, Claim, FactQuery, CheckResult
├── config.py          # Settings and environment variable overrides
├── storage/
│   ├── base.py        # Abstract KnowledgeStore interface
│   └── sqlite_store.py# SQLite + FTS5 implementation (WAL mode, indexed triples)
├── sources/
│   ├── base.py        # Abstract DataSource interface (stream_entities, download)
│   ├── registry.py    # Pluggable source registry
│   └── wikidata.py    # Streaming .json / .json.gz / .json.bz2 Wikidata parser
├── checker/
│   └── engine.py      # KnowledgeChecker: entity resolution & claim verification
├── pipeline/
│   └── updater.py     # Batch ingestion & atomic staging-swap updater
└── cli/
    └── main.py        # CLI endpoints (`kdb check`, `batch-check`, `lookup`, `update`, ...)
```

## Quick Start

Install in editable mode (zero third-party runtime dependencies; Python 3.10+):

```bash
pip install -e .
# or run directly without installing:
PYTHONPATH=src python3 -m kdb --help
```

### 1. Ingest the included sample Wikidata dump

```bash
kdb update --source wikidata --file data/sample_wikidata.json
kdb status
```

### 2. Check facts via CLI

```bash
# Supported fact (using natural-language predicate or Wikidata P-ID)
kdb check -s "Douglas Adams" -p "place of birth" -o "Cambridge"
kdb check -s "Q42" -p "P569" -o "1952" --json

# Contradicted fact (returns ground-truth evidence)
kdb check -s "France" -p "capital" -o "Berlin" --json
```

### 3. Batch-check LLM outputs (JSONL / stdin)

```bash
cat <<'EOF' | kdb batch-check -
{"subject": "Douglas Adams", "predicate": "place of birth", "object": "Cambridge"}
{"subject": "France", "predicate": "capital", "object": "Berlin"}
EOF
```

### 4. Look up entities and their stored claims

```bash
kdb lookup "Douglas Adams" --claims
```

## Python API (Importable in Other Projects)

Install `kdb` into any project's virtualenv (`pip install -e /path/to/kdb`) and import it directly:

```python
import kdb
from kdb import CheckStatus

with kdb.open_db("knowledge.db") as kb:
    # Single fact check
    res = kb.check("Douglas Adams", "place of birth", "Cambridge")
    assert res.status == CheckStatus.SUPPORTED

    # Batch check (accepts FactQuery, (subject, predicate, object) tuples, or dicts)
    results = kb.check_batch([
        ("France", "capital", "Berlin"),
        {"subject": "United Kingdom", "predicate": "capital", "object": "London"},
    ])

    # Fast existence check (useful for pseudo-word / hallucination detection)
    is_known = kb.exists("Douglas Adams")       # True
    is_fake = kb.exists("Flibbertigibbetium")   # False
```

## Updating Dumps

Use either `kdb update` or the standalone `scripts/update_dump.py` script (friendly for cron/CI).

By default, updates run **atomically**: the updater copies the live database to a `.staging` file (preserving other data sources), clears and re-ingests only the target source, checkpoints WAL, and atomically swaps the file into place.

```bash
# Update from a local dump file (.json, .json.gz, or .json.bz2)
python3 scripts/update_dump.py --source wikidata --file /path/to/latest-all.json.bz2 \
  --language en \
  --properties P17,P19,P20,P27,P31,P36,P50,P106,P569,P570

# Download the latest official Wikidata dump and ingest (warning: full dump is ~100GB)
python3 scripts/update_dump.py --source wikidata --properties P17,P19,P31,P36,P569
```

> **Tip for Wikidata dumps:** Full Wikidata dumps contain 100M+ entities. Use `--properties` and/or `--max-entities` to build fast, focused knowledge bases for your specific LLM evaluation domain.

## Adding a New Data Source

1. Create a new module in `src/kdb/sources/` (e.g., `custom_csv.py`) subclassing `DataSource`:
   ```python
   from pathlib import Path
   from kdb.models import Claim, Entity, make_entity_id
   from kdb.sources.base import DataSource, IngestOptions

   class CustomJsonSource(DataSource):
       name = "custom"
       description = "Internal domain knowledge base"

       def stream_entities(self, dump_path: Path, options: IngestOptions | None = None):
           ...
           yield entity, claims
   ```
2. Register it in `src/kdb/sources/__init__.py` via `register_source(CustomJsonSource())`.
3. Ingest or update it with `kdb update --source custom --file my_data.json` — your Wikidata data stays untouched, and `kdb check` can query across all sources or filter with `--source custom`.

## Running Tests

```bash
pytest
```

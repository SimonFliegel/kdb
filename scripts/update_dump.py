#!/usr/bin/env python3
"""Convenience script to update a knowledge base dump (suitable for cron/CI).

Examples:
  # Update from a local dump file (atomic swap):
  python scripts/update_dump.py --source wikidata --file data/sample_wikidata.json

  # Download latest Wikidata dump and ingest only selected properties:
  python scripts/update_dump.py --source wikidata --properties P17,P19,P31,P36,P106,P569
"""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running directly without installing the package first
ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from kdb.cli.main import main


if __name__ == "__main__":
    sys.exit(main(["update", *sys.argv[1:]]))

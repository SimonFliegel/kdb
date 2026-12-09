"""Configuration defaults, .env loading, and environment overrides."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_DB_FILENAME = "knowledge.db"
DEFAULT_DATA_DIR = Path("data")
DEFAULT_DUMPS_DIR = Path("dumps")


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a standard .env file into a key/value dictionary."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, raw_val = line.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if not key:
            continue

        # Strip matching surrounding quotes or inline comments on unquoted values
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()

        values[key] = val

    return values


def _discover_dotenv(env_file: str | Path | None = None) -> Path | None:
    if env_file is not None:
        return Path(env_file).expanduser()
    if os.environ.get("KDB_ENV_FILE"):
        return Path(os.environ["KDB_ENV_FILE"]).expanduser()
    cwd_env = Path.cwd() / ".env"
    if cwd_env.is_file():
        return cwd_env
    return None


def _parse_properties(raw: str | None) -> frozenset[str] | None:
    if not raw:
        return None
    props = frozenset(p.strip().upper() for p in raw.split(",") if p.strip())
    return props or None


@dataclass(frozen=True)
class Settings:
    """Runtime settings for kdb.

    Precedence (highest to lowest):
      1. Explicit CLI flags
      2. Process environment variables
      3. Values in `.env`
      4. Built-in defaults
    """

    db_path: Path = Path(DEFAULT_DB_FILENAME)
    dumps_dir: Path = DEFAULT_DUMPS_DIR
    default_language: str = "en"
    batch_size: int = 1000
    workers: int = 1
    default_properties: frozenset[str] | None = None
    wikidata_dump_url: str | None = None

    @classmethod
    def from_env(
        cls,
        db_path: str | Path | None = None,
        env_file: str | Path | None = None,
    ) -> Settings:
        dotenv_path = _discover_dotenv(env_file)
        file_env = parse_dotenv(dotenv_path) if dotenv_path else {}

        def _get(key: str, default: str | None = None) -> str | None:
            if key in os.environ and os.environ[key] != "":
                return os.environ[key]
            if key in file_env and file_env[key] != "":
                return file_env[key]
            return default

        resolved_db = Path(
            db_path or _get("KDB_DB_PATH", DEFAULT_DB_FILENAME) or DEFAULT_DB_FILENAME
        ).expanduser()
        resolved_dumps = Path(
            _get("KDB_DUMPS_DIR", str(DEFAULT_DUMPS_DIR)) or str(DEFAULT_DUMPS_DIR)
        ).expanduser()
        language = _get("KDB_LANGUAGE", "en") or "en"
        batch_size = int(_get("KDB_BATCH_SIZE", "1000") or "1000")
        workers = max(1, int(_get("KDB_WORKERS", "1") or "1"))
        default_props = _parse_properties(_get("KDB_WIKIDATA_PROPERTIES"))
        dump_url = _get("KDB_WIKIDATA_DUMP_URL")

        return cls(
            db_path=resolved_db,
            dumps_dir=resolved_dumps,
            default_language=language,
            batch_size=batch_size,
            workers=workers,
            default_properties=default_props,
            wikidata_dump_url=dump_url,
        )

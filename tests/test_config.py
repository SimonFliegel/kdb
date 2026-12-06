"""Tests for .env parsing and Settings precedence."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kdb.config import Settings, parse_dotenv


class TestConfigAndDotenv(unittest.TestCase):
    def test_parse_dotenv_handles_quotes_comments_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment line",
                        "KDB_DB_PATH=/tmp/custom.db",
                        'export KDB_DUMPS_DIR="/mnt/external/dumps"',
                        "KDB_LANGUAGE='de'",
                        "KDB_BATCH_SIZE=2500 # inline comment",
                        "KDB_WIKIDATA_PROPERTIES=P19, p31, P569",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            parsed = parse_dotenv(env_path)
            self.assertEqual(parsed["KDB_DB_PATH"], "/tmp/custom.db")
            self.assertEqual(parsed["KDB_DUMPS_DIR"], "/mnt/external/dumps")
            self.assertEqual(parsed["KDB_LANGUAGE"], "de")
            self.assertEqual(parsed["KDB_BATCH_SIZE"], "2500")
            self.assertEqual(parsed["KDB_WIKIDATA_PROPERTIES"], "P19, p31, P569")

    def test_settings_precedence_cli_over_env_over_dotenv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "KDB_DB_PATH=from_dotenv.db\n"
                "KDB_LANGUAGE=de\n"
                "KDB_BATCH_SIZE=500\n"
                "KDB_WIKIDATA_PROPERTIES=P19,P31\n",
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"KDB_LANGUAGE": "fr"}, clear=True):
                settings = Settings.from_env(db_path="from_cli.db", env_file=env_path)
                self.assertEqual(settings.db_path, Path("from_cli.db"))
                self.assertEqual(settings.default_language, "fr")
                self.assertEqual(settings.batch_size, 500)
                self.assertEqual(settings.default_properties, frozenset({"P19", "P31"}))

            with patch.dict(os.environ, {}, clear=True):
                settings = Settings.from_env(env_file=env_path)
                self.assertEqual(settings.db_path, Path("from_dotenv.db"))
                self.assertEqual(settings.default_language, "de")

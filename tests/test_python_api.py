"""Tests for the high-level importable Python API (`kdb.KnowledgeBase` / `kdb.open_db`)."""

import tempfile
import unittest
from pathlib import Path

import kdb
from kdb import CheckStatus, FactQuery, KnowledgeBase

SAMPLE_DUMP = Path(__file__).resolve().parent.parent / "data" / "sample_wikidata.json"


class TestPythonAPI(unittest.TestCase):
    def test_knowledge_base_check_lookup_exists_and_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "api.db"

            with kdb.open_db(db_path) as kb:
                info = kb.ingest("wikidata", SAMPLE_DUMP)
                self.assertEqual(info.entity_count, 8)

                # Single check
                res = kb.check("Douglas Adams", "place of birth", "Cambridge")
                self.assertEqual(res.status, CheckStatus.SUPPORTED)
                self.assertEqual(res.confidence, 1.0)

                # Batch check with mixed input types (FactQuery, tuple, dict)
                batch = kb.check_batch(
                    [
                        FactQuery("Douglas Adams", "P569", "1952"),
                        ("France", "capital", "Berlin"),
                        {"subject": "United Kingdom", "predicate": "capital", "object": "London"},
                    ]
                )
                self.assertEqual(
                    [r.status for r in batch],
                    [CheckStatus.SUPPORTED, CheckStatus.CONTRADICTED, CheckStatus.SUPPORTED],
                )

                # Pseudo-word / term existence helper
                self.assertTrue(kb.exists("Douglas Adams"))
                self.assertTrue(kb.exists("DNA"))
                self.assertFalse(kb.exists("Flibbertigibbetium"))
                self.assertFalse(kb.exists("Douglas", exact=True))
                self.assertTrue(kb.exists("Douglas", exact=False))

                # Lookup & claims
                entities = kb.lookup("Cambridge")
                self.assertEqual(entities[0].external_id, "Q350")
                claims = kb.get_claims(entities[0].id, predicates=["P17"])
                self.assertEqual(claims[0].object_id, "wikidata:Q145")

                # Status
                status = kb.status()
                self.assertEqual(status["entity_count"], 8)

    def test_knowledge_base_atomic_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "update_api.db"
            with KnowledgeBase(db_path) as kb:
                info = kb.update("wikidata", dump_path=SAMPLE_DUMP, atomic=True)
                self.assertEqual(info.entity_count, 8)
                self.assertTrue(kb.exists("Paris"))

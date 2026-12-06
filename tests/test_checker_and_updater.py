"""Tests for KnowledgeChecker and atomic update_source pipeline."""

import tempfile
import unittest
from pathlib import Path

from kdb.checker.engine import KnowledgeChecker
from kdb.models import CheckStatus, Claim, Entity, FactQuery
from kdb.pipeline.updater import ingest_file, update_source
from kdb.sources.wikidata import WikidataSource
from kdb.storage.sqlite_store import SQLiteKnowledgeStore

SAMPLE_DUMP = Path(__file__).resolve().parent.parent / "data" / "sample_wikidata.json"


class TestCheckerAndUpdater(unittest.TestCase):
    def test_checker_supported_contradicted_and_not_found(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kdb.db"
            with SQLiteKnowledgeStore(db_path) as store:
                ingest_file(store, WikidataSource(), SAMPLE_DUMP)
                checker = KnowledgeChecker(store)

                # Supported via natural-language predicate and resolved object entity label
                res_ok = checker.check(
                    FactQuery(
                        subject="Douglas Adams",
                        predicate="place of birth",
                        expected_object="Cambridge",
                    )
                )
                self.assertEqual(res_ok.status, CheckStatus.SUPPORTED)
                self.assertEqual(res_ok.confidence, 1.0)
                self.assertEqual(res_ok.matched_claims[0].object_value, "Cambridge")

                # Supported via alias + year-prefix matching on time datatype
                res_year = checker.check(
                    FactQuery(subject="DNA", predicate="P569", expected_object="1952")
                )
                self.assertEqual(res_year.status, CheckStatus.SUPPORTED)

                # Contradicted returns ground-truth evidence
                res_bad = checker.check(
                    FactQuery(subject="France", predicate="capital", expected_object="Berlin")
                )
                self.assertEqual(res_bad.status, CheckStatus.CONTRADICTED)
                self.assertEqual(res_bad.evidence[0].object_value, "Paris")

                # Missing predicate on known subject
                res_missing_pred = checker.check(
                    FactQuery(
                        subject="France", predicate="place of birth", expected_object="Paris"
                    )
                )
                self.assertEqual(res_missing_pred.status, CheckStatus.NOT_FOUND)
                self.assertIsNotNone(res_missing_pred.resolved_subject)

                # Unknown subject
                res_unknown = checker.check(
                    FactQuery(
                        subject="Nonexistent Entity XYZ",
                        predicate="P31",
                        expected_object="human",
                    )
                )
                self.assertEqual(res_unknown.status, CheckStatus.NOT_FOUND)
                self.assertIsNone(res_unknown.resolved_subject)

    def test_checker_ambiguous_homonyms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ambig.db"
            with SQLiteKnowledgeStore(db_path) as store:
                e1 = Entity(id="custom:1", source="custom", external_id="1", label="Mercury")
                e2 = Entity(id="custom:2", source="custom", external_id="2", label="Mercury")
                store.upsert_batch(
                    [e1, e2],
                    [
                        Claim(
                            subject_id="custom:1",
                            predicate="type",
                            object_value="planet",
                            source="custom",
                        ),
                        Claim(
                            subject_id="custom:2",
                            predicate="type",
                            object_value="element",
                            source="custom",
                        ),
                    ],
                )
                checker = KnowledgeChecker(store)
                res = checker.check(
                    FactQuery(subject="Mercury", predicate="type", expected_object="planet")
                )
                self.assertEqual(res.status, CheckStatus.AMBIGUOUS)
                self.assertEqual(len(res.candidate_subjects), 2)

    def test_atomic_update_preserves_other_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "live.db"
            with SQLiteKnowledgeStore(db_path) as store:
                store.upsert_batch(
                    [Entity(id="custom:X1", source="custom", external_id="X1", label="Acme Corp")],
                    [
                        Claim(
                            subject_id="custom:X1",
                            predicate="hq",
                            object_value="Munich",
                            source="custom",
                        )
                    ],
                )

            info = update_source(db_path, WikidataSource(), dump_path=SAMPLE_DUMP, atomic=True)
            self.assertEqual(info.entity_count, 8)

            with SQLiteKnowledgeStore(db_path) as store:
                self.assertIsNotNone(store.get_entity("custom:X1"))
                self.assertIsNotNone(store.get_entity("wikidata:Q42"))
                self.assertFalse(db_path.with_suffix(".db.staging").exists())

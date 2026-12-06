"""Tests for SQLiteKnowledgeStore and multi-source isolation."""

import tempfile
import unittest
from pathlib import Path

from kdb.models import Claim, Entity, make_entity_id
from kdb.storage.sqlite_store import SQLiteKnowledgeStore


class TestSQLiteKnowledgeStore(unittest.TestCase):
    def test_store_upsert_and_lookup_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            with SQLiteKnowledgeStore(db_path) as store:
                e1 = Entity(
                    id=make_entity_id("wikidata", "Q42"),
                    source="wikidata",
                    external_id="Q42",
                    label="Douglas Adams",
                    description="English author",
                    aliases=["DNA", "Douglas Noel Adams"],
                )
                c1 = Claim(
                    subject_id=e1.id,
                    predicate="P19",
                    predicate_label="place of birth",
                    object_id="wikidata:Q350",
                    object_value="Q350",
                    datatype="entity",
                    source="wikidata",
                )
                store.upsert_batch([e1], [c1])

                self.assertIsNotNone(store.get_entity("wikidata:Q42"))
                self.assertEqual(store.find_entities("wikidata:Q42")[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Q42")[0].label, "Douglas Adams")
                self.assertEqual(store.find_entities("douglas adams")[0].external_id, "Q42")
                self.assertEqual(store.find_entities("DNA")[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Douglas")[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Douglas", exact=True), [])
                self.assertEqual(store.find_entities("DNA", exact=True)[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Douglas Adams", language="en")[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Douglas Adams", language="la"), [])

                claims = store.get_claims(e1.id, predicates=["P19"])
                self.assertEqual(len(claims), 1)
                self.assertEqual(claims[0].object_id, "wikidata:Q350")

    def test_clear_source_preserves_other_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "multi.db"
            with SQLiteKnowledgeStore(db_path) as store:
                wd = Entity(id="wikidata:Q1", source="wikidata", external_id="Q1", label="Universe")
                custom = Entity(
                    id="custom:C1", source="custom", external_id="C1", label="Internal Policy"
                )
                store.upsert_batch(
                    [wd, custom],
                    [
                        Claim(
                            subject_id=wd.id,
                            predicate="P31",
                            object_value="cosmos",
                            source="wikidata",
                        ),
                        Claim(
                            subject_id=custom.id,
                            predicate="owner",
                            object_value="Platform Team",
                            source="custom",
                        ),
                    ],
                )

                store.clear_source("wikidata")
                self.assertIsNone(store.get_entity("wikidata:Q1"))
                self.assertIsNotNone(store.get_entity("custom:C1"))
                self.assertEqual(len(store.get_claims("custom:C1")), 1)

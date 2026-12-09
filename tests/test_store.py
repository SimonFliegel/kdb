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

    def test_bulk_load_rebuilds_indexes_and_fts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "bulk.db"
            with SQLiteKnowledgeStore(db_path) as store:
                store.begin_bulk_load()
                store.upsert_batch(
                    [
                        Entity(
                            id="wikidata:Q42",
                            source="wikidata",
                            external_id="Q42",
                            label="Douglas Adams",
                            aliases=["DNA"],
                        )
                    ],
                    [
                        Claim(
                            subject_id="wikidata:Q42",
                            predicate="P19",
                            object_value="Cambridge",
                            source="wikidata",
                        )
                    ],
                )
                store.end_bulk_load()

                # Exact, alias, and FTS5 fuzzy lookups all work after end_bulk_load
                self.assertEqual(store.find_entities("DNA", exact=True)[0].external_id, "Q42")
                self.assertEqual(store.find_entities("Douglas")[0].external_id, "Q42")
                self.assertEqual(store.get_claims("wikidata:Q42", predicates=["P19"])[0].object_value, "Cambridge")

    def test_filtered_lookups_use_composite_indexes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "plan.db"
            with SQLiteKnowledgeStore(db_path) as store:
                entities = [
                    Entity(
                        id=f"wikidata:Q{i}",
                        source="wikidata",
                        external_id=f"Q{i}",
                        label=f"Entity {i}",
                        aliases=[f"Alias {i}"],
                    )
                    for i in range(1, 51)
                ]
                store.upsert_batch(entities, [])
                store.analyze()

                label_plan = " ".join(
                    r["detail"]
                    for r in store.conn.execute(
                        "EXPLAIN QUERY PLAN SELECT * FROM entities WHERE label_norm = ? AND source = ? AND language = ? LIMIT 5",
                        ("entity 42", "wikidata", "en"),
                    ).fetchall()
                )
                self.assertIn("idx_entities_label_norm_src_lang", label_plan)

                ext_plan = " ".join(
                    r["detail"]
                    for r in store.conn.execute(
                        "EXPLAIN QUERY PLAN SELECT * FROM entities WHERE external_id = ? AND source = ? AND language = ? LIMIT 5",
                        ("Q42", "wikidata", "en"),
                    ).fetchall()
                )
                self.assertIn("idx_entities_external_src_lang", ext_plan)

                alias_plan = " ".join(
                    r["detail"]
                    for r in store.conn.execute(
                        """
                        EXPLAIN QUERY PLAN
                        SELECT e.* FROM entity_aliases a
                        CROSS JOIN entities e ON e.id = a.entity_id
                        WHERE a.alias_norm = ? AND a.source = ? AND e.language = ?
                        LIMIT 5
                        """,
                        ("alias 42", "wikidata", "en"),
                    ).fetchall()
                )
                self.assertIn("idx_aliases_norm_src", alias_plan)
                self.assertNotIn("idx_entities_source", alias_plan)

    def test_popularity_and_fallback_disambiguation_ordering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rank.db"
            with SQLiteKnowledgeStore(db_path) as store:
                # Case 1: All popularity == 0 (existing DB without sitelinks):
                # Expect: has description + lower numeric Q-ID first.
                store.upsert_batch(
                    [
                        Entity(
                            id="wikidata:Q16823412",
                            source="wikidata",
                            external_id="Q16823412",
                            label="Paris",
                            description="",
                            popularity=0,
                        ),
                        Entity(
                            id="wikidata:Q830149",
                            source="wikidata",
                            external_id="Q830149",
                            label="Paris",
                            description="city in Texas",
                            popularity=0,
                        ),
                        Entity(
                            id="wikidata:Q90",
                            source="wikidata",
                            external_id="Q90",
                            label="Paris",
                            description="capital of France",
                            popularity=0,
                        ),
                    ],
                    [],
                )
                fallback_ids = [e.external_id for e in store.find_entities("Paris", exact=True, limit=3)]
                self.assertEqual(fallback_ids, ["Q90", "Q830149", "Q16823412"])

                # Case 2: Once sitelinks popularity is populated, higher popularity wins
                # even if its Q-ID is higher.
                store.upsert_batch(
                    [
                        Entity(
                            id="wikidata:Q100",
                            source="wikidata",
                            external_id="Q100",
                            label="Mercury",
                            description="minor entry",
                            popularity=5,
                        ),
                        Entity(
                            id="wikidata:Q308",
                            source="wikidata",
                            external_id="Q308",
                            label="Mercury",
                            description="planet in the Solar System",
                            popularity=250,
                        ),
                    ],
                    [],
                )
                pop_ids = [e.external_id for e in store.find_entities("Mercury", exact=True, limit=2)]
                self.assertEqual(pop_ids, ["Q308", "Q100"])

                # Case 3: Famous alias match must not be crowded out by obscure label matches
                # (e.g. "Firefox" -> Mozilla Firefox Q698 via alias vs obscure Q5451832 via label).
                store.upsert_batch(
                    [
                        Entity(
                            id="wikidata:Q5451832",
                            source="wikidata",
                            external_id="Q5451832",
                            label="Firefox",
                            description="1982 film",
                            popularity=0,
                        ),
                        Entity(
                            id="wikidata:Q9999999",
                            source="wikidata",
                            external_id="Q9999999",
                            label="Firefox",
                            description="obscure band",
                            popularity=0,
                        ),
                        Entity(
                            id="wikidata:Q698",
                            source="wikidata",
                            external_id="Q698",
                            label="Mozilla Firefox",
                            description="free and open-source web browser",
                            aliases=["Firefox"],
                            popularity=0,
                        ),
                    ],
                    [],
                )
                firefox_top = store.find_entities("Firefox", exact=True, limit=1)
                self.assertEqual(firefox_top[0].external_id, "Q698")

    def test_excludes_wikimedia_meta_pages_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "meta.db"
            with SQLiteKnowledgeStore(db_path) as store:
                store.upsert_batch(
                    [
                        Entity(
                            id="wikidata:Q2819168",
                            source="wikidata",
                            external_id="Q2819168",
                            label="AFQ",
                            description="Wikimedia disambiguation page",
                        )
                    ],
                    [],
                )

                # Excluded on name/alias lookup by default
                self.assertEqual(store.find_entities("AFQ", exact=True), [])
                self.assertEqual(store.find_entities("AFQ", exact=False), [])

                # Opt-in include_meta=True returns it
                self.assertEqual(
                    store.find_entities("AFQ", exact=True, include_meta=True)[0].external_id,
                    "Q2819168",
                )

                # Explicit ID lookup still works
                self.assertEqual(
                    store.find_entities("Q2819168", exact=True)[0].external_id,
                    "Q2819168",
                )

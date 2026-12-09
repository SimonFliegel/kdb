"""Tests for streaming WikidataSource (.json, .json.gz, .json.bz2) and filters."""

import bz2
import gzip
import tempfile
import unittest
from pathlib import Path

from kdb.sources.base import IngestOptions
from kdb.sources.wikidata import WikidataSource

SAMPLE_DUMP = Path(__file__).resolve().parent.parent / "data" / "sample_wikidata.json"


class TestWikidataSource(unittest.TestCase):
    def test_stream_sample_json(self) -> None:
        source = WikidataSource()
        records = list(source.stream_entities(SAMPLE_DUMP))
        self.assertEqual(len(records), 8)

        q42, q42_claims = records[0]
        self.assertEqual(q42.id, "wikidata:Q42")
        self.assertEqual(q42.label, "Douglas Adams")
        self.assertEqual(q42.url, "http://www.wikidata.org/entity/Q42")
        self.assertIn("DNA", q42.aliases)

        preds = {c.predicate: c for c in q42_claims}
        self.assertEqual(preds["P19"].object_id, "wikidata:Q350")
        self.assertEqual(preds["P569"].object_value, "1952-03-11")
        self.assertEqual(preds["P569"].datatype, "time")

    def test_stream_compressed_bz2_and_gz(self) -> None:
        raw = SAMPLE_DUMP.read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            gz_path = Path(tmp) / "sample.json.gz"
            bz2_path = Path(tmp) / "sample.json.bz2"
            gz_path.write_bytes(gzip.compress(raw))
            bz2_path.write_bytes(bz2.compress(raw))

            source = WikidataSource()
            self.assertEqual(len(list(source.stream_entities(gz_path))), 8)
            self.assertEqual(len(list(source.stream_entities(bz2_path))), 8)

    def test_property_and_max_entity_filters(self) -> None:
        source = WikidataSource()
        opts = IngestOptions(properties={"P19"}, max_entities=2)
        records = list(source.stream_entities(SAMPLE_DUMP, options=opts))
        self.assertEqual(len(records), 2)
        _, claims_q42 = records[0]
        self.assertEqual([c.predicate for c in claims_q42], ["P19"])

    def test_parallel_workers_and_require_label(self) -> None:
        source = WikidataSource()
        opts = IngestOptions(workers=2, require_label=True)
        records = list(source.stream_entities(SAMPLE_DUMP, options=opts))
        self.assertEqual(len(records), 8)
        self.assertEqual(records[0][0].id, "wikidata:Q42")

        records_missing = list(
            source.stream_entities(
                SAMPLE_DUMP, options=IngestOptions(language="la", require_label=True)
            )
        )
        self.assertEqual(records_missing, [])

    def test_skips_wikimedia_meta_items_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "meta.json"
            dump.write_text(
                '[\n'
                '{"type":"item","id":"Q2819168","labels":{"en":{"language":"en","value":"AFQ"}},'
                '"descriptions":{"en":{"language":"en","value":"Wikimedia disambiguation page"}},'
                '"claims":{"P31":[{"rank":"normal","mainsnak":{"snaktype":"value","property":"P31",'
                '"datavalue":{"type":"wikibase-entityid","value":{"id":"Q4167410"}}}}]}}\n'
                ']\n',
                encoding="utf-8",
            )
            source = WikidataSource()
            self.assertEqual(list(source.stream_entities(dump)), [])
            included = list(source.stream_entities(dump, options=IngestOptions(include_meta=True)))
            self.assertEqual(len(included), 1)
            self.assertEqual(included[0][0].external_id, "Q2819168")

"""End-to-end CLI tests."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from kdb.cli.main import main

SAMPLE_DUMP = Path(__file__).resolve().parent.parent / "data" / "sample_wikidata.json"


def _run_cli(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main(argv)
    return rc, buf.getvalue()


class TestCLI(unittest.TestCase):
    def test_cli_update_check_lookup_and_batch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "cli.db"

            # 1. Update from sample dump
            rc, out = _run_cli(
                [
                    "update",
                    "--db",
                    str(db_path),
                    "--source",
                    "wikidata",
                    "--file",
                    str(SAMPLE_DUMP),
                    "--json",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["entity_count"], 8)

            # 2. Check supported fact
            rc, out = _run_cli(
                [
                    "check",
                    "--db",
                    str(db_path),
                    "--json",
                    "-s",
                    "Douglas Adams",
                    "-p",
                    "place of birth",
                    "-o",
                    "Cambridge",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["status"], "supported")

            # 3. Check contradicted fact with --fail-on-contradiction
            rc, out = _run_cli(
                [
                    "check",
                    "--db",
                    str(db_path),
                    "--json",
                    "--fail-on-contradiction",
                    "-s",
                    "France",
                    "-p",
                    "capital",
                    "-o",
                    "Berlin",
                ]
            )
            self.assertEqual(rc, 2)
            self.assertEqual(json.loads(out)["status"], "contradicted")

            # 4. Lookup with claims, url, --exact, and --language
            rc, out = _run_cli(
                ["lookup", "--db", str(db_path), "--json", "--claims", "--exact", "--language", "en", "Douglas Adams"]
            )
            self.assertEqual(rc, 0)
            lookup_out = json.loads(out)
            self.assertEqual(lookup_out[0]["external_id"], "Q42")
            self.assertEqual(lookup_out[0]["url"], "http://www.wikidata.org/entity/Q42")
            self.assertEqual(len(lookup_out[0]["claims"]), 4)

            # Fuzzy query with --exact returns empty
            rc, out = _run_cli(
                ["lookup", "--db", str(db_path), "--json", "--exact", "Douglas"]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out), [])

            # 4b. Batch-lookup from JSONL file
            lookup_batch_file = Path(tmp) / "lookups.jsonl"
            lookup_batch_file.write_text(
                "\n".join(
                    [
                        json.dumps({"query": "DNA", "exact": True}),
                        json.dumps({"query": "Douglas", "exact": True}),
                        json.dumps({"query": "Paris", "language": "en"}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rc, out = _run_cli(["batch-lookup", "--db", str(db_path), str(lookup_batch_file)])
            self.assertEqual(rc, 0)
            bl_lines = [json.loads(line) for line in out.strip().splitlines()]
            self.assertEqual(len(bl_lines), 3)
            self.assertEqual(bl_lines[0]["entities"][0]["external_id"], "Q42")
            self.assertEqual(bl_lines[1]["entities"], [])
            self.assertEqual(bl_lines[2]["entities"][0]["external_id"], "Q90")

            # 5. Batch-check from JSONL file
            batch_file = Path(tmp) / "queries.jsonl"
            batch_file.write_text(
                "\n".join(
                    [
                        json.dumps(
                            {"subject": "United Kingdom", "predicate": "capital", "object": "London"}
                        ),
                        json.dumps(
                            {"subject": "United Kingdom", "predicate": "capital", "object": "Paris"}
                        ),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            rc, out = _run_cli(["batch-check", "--db", str(db_path), str(batch_file)])
            self.assertEqual(rc, 0)
            lines = [json.loads(line) for line in out.strip().splitlines()]
            self.assertEqual([r["status"] for r in lines], ["supported", "contradicted"])

            # 6. Status & sources
            rc, out = _run_cli(["status", "--db", str(db_path), "--json"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out)["entity_count"], 8)

            rc, out = _run_cli(["sources", "--json"])
            self.assertEqual(rc, 0)
            self.assertTrue(any(s["name"] == "wikidata" for s in json.loads(out)))

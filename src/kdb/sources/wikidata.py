"""Streaming Wikidata JSON dump data source (.json, .json.gz, .json.bz2)."""

from __future__ import annotations

import bz2
import gzip
import json
import shutil
import subprocess
from collections import deque
from collections.abc import Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import orjson as _orjson

    def _json_loads(raw: str) -> Any:
        return _orjson.loads(raw)
except ImportError:
    _json_loads = json.loads

from kdb.models import Claim, Entity, make_entity_id
from kdb.sources.base import DataSource, IngestOptions

# Common Wikidata property labels -> P-IDs for convenient natural-language queries.
# Property entities (P*) ingested from a dump are also resolved dynamically by the checker.
COMMON_WIKIDATA_PREDICATES: dict[str, str] = {
    "country": "P17",
    "place of birth": "P19",
    "birthplace": "P19",
    "place of death": "P20",
    "sex or gender": "P21",
    "gender": "P21",
    "country of citizenship": "P27",
    "citizenship": "P27",
    "nationality": "P27",
    "instance of": "P31",
    "type": "P31",
    "capital": "P36",
    "official language": "P37",
    "author": "P50",
    "educated at": "P69",
    "alma mater": "P69",
    "occupation": "P106",
    "employer": "P108",
    "founder": "P112",
    "located in": "P131",
    "genre": "P136",
    "headquarters location": "P159",
    "headquarters": "P159",
    "award received": "P166",
    "creator": "P170",
    "developer": "P178",
    "subclass of": "P279",
    "part of": "P361",
    "country of origin": "P495",
    "date of birth": "P569",
    "birth date": "P569",
    "date of death": "P570",
    "death date": "P570",
    "inception": "P571",
    "founded": "P571",
    "publication date": "P577",
    "population": "P1082",
    "area": "P2046",
}

COMMON_PID_TO_LABEL: dict[str, str] = {
    pid: label for label, pid in reversed(list(COMMON_WIKIDATA_PREDICATES.items()))
}

# Wikidata P31 (instance of) classes representing Wikimedia navigation/plumbing pages
# rather than real-world entities. Excluded by default unless include_meta=True.
WIKIMEDIA_META_P31_IDS: frozenset[str] = frozenset(
    {
        "Q4167410",   # Wikimedia disambiguation page
        "Q22808320",  # Wikimedia human name disambiguation page
        "Q4167836",   # Wikimedia category
        "Q15407973",  # Wikimedia disambiguation category
        "Q11266439",  # Wikimedia template
        "Q15184295",  # Wikimedia module
        "Q14204246",  # Wikimedia project page
        "Q19842659",  # Wikimedia user language template
    }
)


def _is_wikimedia_meta_item(raw_claims: Any) -> bool:
    if not isinstance(raw_claims, dict):
        return False
    p31_stmts = raw_claims.get("P31")
    if not isinstance(p31_stmts, list):
        return False
    for stmt in p31_stmts:
        if stmt.get("rank") == "deprecated":
            continue
        mainsnak = stmt.get("mainsnak")
        if not isinstance(mainsnak, dict):
            continue
        datavalue = mainsnak.get("datavalue")
        if not isinstance(datavalue, dict):
            continue
        val = datavalue.get("value")
        if isinstance(val, dict) and val.get("id") in WIKIMEDIA_META_P31_IDS:
            return True
    return False


@contextmanager
def _open_dump(path: Path) -> Iterator[Iterator[str]]:
    suffix = path.suffix.lower()
    if suffix == ".bz2":
        # Prefer multi-core (lbzip2/pbzip2) or out-of-process bzip2 so decompression
        # runs on a separate CPU core from JSON parsing and SQLite writes.
        for tool in ("lbzip2", "pbzip2", "bzip2"):
            exe = shutil.which(tool)
            if exe:
                proc = subprocess.Popen(
                    [exe, "-dc", str(path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    bufsize=1024 * 1024,
                )
                assert proc.stdout is not None
                try:
                    yield proc.stdout
                finally:
                    proc.stdout.close()
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait()
                    if proc.stderr is not None:
                        proc.stderr.close()
                return
        with bz2.open(path, mode="rt", encoding="utf-8") as fh:
            yield fh
        return

    if suffix == ".gz":
        with gzip.open(path, mode="rt", encoding="utf-8") as fh:
            yield fh
        return

    with path.open(mode="rt", encoding="utf-8") as fh:
        yield fh


def _pick_lang_value(mapping: dict[str, Any], language: str) -> tuple[str, str]:
    """Pick text in preferred language, falling back to 'en' or first available."""
    if not mapping:
        return "", language
    if language in mapping:
        return str(mapping[language].get("value", "")), language
    if "en" in mapping:
        return str(mapping["en"].get("value", "")), "en"
    first_lang, first_entry = next(iter(mapping.items()))
    return str(first_entry.get("value", "")), first_lang


def _pick_aliases(mapping: dict[str, Any], language: str) -> list[str]:
    if not mapping:
        return []
    entries = mapping.get(language) or mapping.get("en") or []
    return [str(item["value"]) for item in entries if "value" in item]


def _format_wikidata_time(value: dict[str, Any]) -> str:
    raw_time = str(value.get("time", ""))
    precision = int(value.get("precision", 11))
    # Wikidata time format: "+1952-03-11T00:00:00Z" or "-0400-00-00T00:00:00Z"
    sign = "-" if raw_time.startswith("-") else ""
    body = raw_time.lstrip("+-")
    date_part = body.split("T", 1)[0]
    parts = date_part.split("-")
    if len(parts) == 3:
        year, month, day = parts
        year = year.lstrip("0") or "0"
        if precision <= 9:
            return f"{sign}{year}"
        if precision == 10:
            return f"{sign}{year}-{month}"
        return f"{sign}{year}-{month}-{day}"
    return raw_time


def _extract_datavalue(
    mainsnak: dict[str, Any],
    source_name: str,
) -> tuple[str | None, str, str] | None:
    """Extract (object_id, object_value, datatype) from a Wikidata mainsnak."""
    if mainsnak.get("snaktype") != "value":
        return None
    datavalue = mainsnak.get("datavalue")
    if not isinstance(datavalue, dict):
        return None

    dv_type = datavalue.get("type", "")
    val = datavalue.get("value")

    if dv_type == "wikibase-entityid" and isinstance(val, dict):
        target_id = val.get("id")
        if not target_id:
            return None
        return make_entity_id(source_name, str(target_id)), str(target_id), "entity"

    if dv_type == "time" and isinstance(val, dict):
        return None, _format_wikidata_time(val), "time"

    if dv_type == "quantity" and isinstance(val, dict):
        amount = str(val.get("amount", "")).lstrip("+")
        return None, amount, "quantity"

    if dv_type == "monolingualtext" and isinstance(val, dict):
        return None, str(val.get("text", "")), "string"

    if dv_type == "globecoordinate" and isinstance(val, dict):
        lat = val.get("latitude")
        lon = val.get("longitude")
        return None, f"{lat},{lon}", "coordinate"

    if dv_type == "string":
        return None, str(val), "string"

    return None, str(val), str(dv_type or "other")


def _select_best_rank_statements(statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Mirror Wikidata truthy selection: skip deprecated, prefer 'preferred' over 'normal'."""
    preferred = [s for s in statements if s.get("rank") == "preferred"]
    if preferred:
        return preferred
    return [s for s in statements if s.get("rank", "normal") != "deprecated"]


def _parse_wikidata_line(
    raw_line: str,
    source_name: str,
    language: str,
    allowed_props: frozenset[str] | None,
    require_label: bool = False,
    include_meta: bool = False,
) -> tuple[Entity, list[Claim]] | None:
    line = raw_line.strip()
    if not line or line in ("[", "]"):
        return None
    if line.endswith(","):
        line = line[:-1]

    item = _json_loads(line)
    if not isinstance(item, dict) or "id" not in item:
        return None

    labels = item.get("labels") or {}
    if require_label and language not in labels:
        return None

    raw_claims = item.get("claims")
    if not include_meta and _is_wikimedia_meta_item(raw_claims):
        return None

    ext_id = str(item["id"])
    entity_id = make_entity_id(source_name, ext_id)
    label, lang = _pick_lang_value(labels, language)
    if not label:
        label = ext_id
    description, _ = _pick_lang_value(item.get("descriptions") or {}, language)
    aliases = _pick_aliases(item.get("aliases") or {}, language)

    sitelinks = item.get("sitelinks")
    popularity = len(sitelinks) if isinstance(sitelinks, dict) else 0

    entity = Entity(
        id=entity_id,
        source=source_name,
        external_id=ext_id,
        label=label,
        description=description,
        aliases=aliases,
        language=lang,
        url=f"http://www.wikidata.org/entity/{ext_id}",
        popularity=popularity,
        metadata={"wikidata_type": item.get("type", "item")},
    )

    claims: list[Claim] = []
    if isinstance(raw_claims, dict) and raw_claims:
        if allowed_props is not None:
            prop_items = (
                (prop_id, raw_claims[prop_id])
                for prop_id in allowed_props
                if prop_id in raw_claims
            )
        else:
            prop_items = ((str(k).upper(), v) for k, v in raw_claims.items())

        for prop_upper, statements in prop_items:
            if not isinstance(statements, list):
                continue
            for stmt in _select_best_rank_statements(statements):
                mainsnak = stmt.get("mainsnak")
                if not isinstance(mainsnak, dict):
                    continue
                extracted = _extract_datavalue(mainsnak, source_name)
                if extracted is None:
                    continue
                obj_id, obj_value, datatype = extracted
                claims.append(
                    Claim(
                        subject_id=entity_id,
                        predicate=prop_upper,
                        predicate_label=COMMON_PID_TO_LABEL.get(prop_upper),
                        object_id=obj_id,
                        object_value=obj_value,
                        datatype=datatype,
                        source=source_name,
                    )
                )

    return entity, claims


def _parse_wikidata_chunk(
    lines: list[str],
    source_name: str,
    language: str,
    allowed_props: frozenset[str] | None,
    require_label: bool,
    include_meta: bool,
) -> list[tuple[Entity, list[Claim]]]:
    out: list[tuple[Entity, list[Claim]]] = []
    for raw_line in lines:
        parsed = _parse_wikidata_line(
            raw_line, source_name, language, allowed_props, require_label, include_meta
        )
        if parsed is not None:
            out.append(parsed)
    return out


class WikidataSource(DataSource):
    """Wikidata JSON dump source supporting .json, .json.gz, and .json.bz2."""

    name = "wikidata"
    description = "Wikidata JSON entity dump (streaming .json / .json.gz / .json.bz2)"
    default_dump_url = (
        "https://dumps.wikimedia.org/wikidatawiki/entities/latest-all.json.bz2"
    )

    def resolve_predicate_aliases(self, predicate: str) -> list[str]:
        raw = predicate.strip()
        lower = raw.lower()
        candidates = [raw]
        if lower in COMMON_WIKIDATA_PREDICATES:
            pid = COMMON_WIKIDATA_PREDICATES[lower]
            candidates.append(pid)
        elif raw.upper() in COMMON_PID_TO_LABEL:
            candidates.append(raw.upper())
            candidates.append(COMMON_PID_TO_LABEL[raw.upper()])
        return list(dict.fromkeys(candidates))

    def stream_entities(
        self,
        dump_path: Path,
        options: IngestOptions | None = None,
    ) -> Iterator[tuple[Entity, list[Claim]]]:
        opts = options or IngestOptions()
        allowed_props = (
            frozenset(p.upper() for p in opts.properties) if opts.properties else None
        )
        yielded = 0

        if opts.workers <= 1:
            with _open_dump(dump_path) as fh:
                for raw_line in fh:
                    parsed = _parse_wikidata_line(
                        raw_line,
                        self.name,
                        opts.language,
                        allowed_props,
                        opts.require_label,
                        opts.include_meta,
                    )
                    if parsed is None:
                        continue
                    yield parsed
                    yielded += 1
                    if opts.max_entities is not None and yielded >= opts.max_entities:
                        break
            return

        chunk_size = 4000
        max_in_flight = max(opts.workers * 3, 4)

        with _open_dump(dump_path) as fh, ProcessPoolExecutor(
            max_workers=opts.workers
        ) as executor:
            pending: deque[Future[list[tuple[Entity, list[Claim]]]]] = deque()
            chunk: list[str] = []

            def _submit(lines_batch: list[str]) -> None:
                pending.append(
                    executor.submit(
                        _parse_wikidata_chunk,
                        lines_batch,
                        self.name,
                        opts.language,
                        allowed_props,
                        opts.require_label,
                        opts.include_meta,
                    )
                )

            stop_reading = False
            for raw_line in fh:
                chunk.append(raw_line)
                if len(chunk) >= chunk_size:
                    _submit(chunk)
                    chunk = []

                while len(pending) >= max_in_flight:
                    for item in pending.popleft().result():
                        yield item
                        yielded += 1
                        if opts.max_entities is not None and yielded >= opts.max_entities:
                            stop_reading = True
                            break
                    if stop_reading:
                        break
                if stop_reading:
                    break

            if not stop_reading and chunk:
                _submit(chunk)

            while not stop_reading and pending:
                for item in pending.popleft().result():
                    yield item
                    yielded += 1
                    if opts.max_entities is not None and yielded >= opts.max_entities:
                        stop_reading = True
                        break

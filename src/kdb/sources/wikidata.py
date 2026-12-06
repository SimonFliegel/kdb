"""Streaming Wikidata JSON dump data source (.json, .json.gz, .json.bz2)."""

from __future__ import annotations

import bz2
import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import IO, Any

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


def _open_dump(path: Path) -> IO[str]:
    suffix = path.suffix.lower()
    if suffix == ".bz2":
        return bz2.open(path, mode="rt", encoding="utf-8")
    if suffix == ".gz":
        return gzip.open(path, mode="rt", encoding="utf-8")
    return path.open(mode="rt", encoding="utf-8")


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
            {p.upper() for p in opts.properties} if opts.properties else None
        )
        yielded = 0

        with _open_dump(dump_path) as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line in ("[", "]"):
                    continue
                if line.endswith(","):
                    line = line[:-1]

                item = json.loads(line)
                if not isinstance(item, dict) or "id" not in item:
                    continue

                ext_id = str(item["id"])
                entity_id = make_entity_id(self.name, ext_id)
                label, lang = _pick_lang_value(item.get("labels", {}), opts.language)
                if not label:
                    label = ext_id
                description, _ = _pick_lang_value(
                    item.get("descriptions", {}), opts.language
                )
                aliases = _pick_aliases(item.get("aliases", {}), opts.language)

                entity = Entity(
                    id=entity_id,
                    source=self.name,
                    external_id=ext_id,
                    label=label,
                    description=description,
                    aliases=aliases,
                    language=lang,
                    url=f"http://www.wikidata.org/entity/{ext_id}",
                    metadata={"wikidata_type": item.get("type", "item")},
                )

                claims: list[Claim] = []
                raw_claims = item.get("claims", {})
                if isinstance(raw_claims, dict):
                    for prop_id, statements in raw_claims.items():
                        prop_upper = str(prop_id).upper()
                        if allowed_props and prop_upper not in allowed_props:
                            continue
                        if not isinstance(statements, list):
                            continue
                        for stmt in _select_best_rank_statements(statements):
                            mainsnak = stmt.get("mainsnak")
                            if not isinstance(mainsnak, dict):
                                continue
                            extracted = _extract_datavalue(mainsnak, self.name)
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
                                    source=self.name,
                                )
                            )

                yield entity, claims
                yielded += 1
                if opts.max_entities is not None and yielded >= opts.max_entities:
                    break

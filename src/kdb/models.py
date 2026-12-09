"""Canonical, source-agnostic data models for entities, claims, and fact checks."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


def make_entity_id(source: str, external_id: str) -> str:
    """Build a namespaced canonical entity ID (e.g. 'wikidata:Q42')."""
    if ":" in external_id:
        return external_id
    return f"{source}:{external_id}"


@dataclass(slots=True)
class Entity:
    """A normalized knowledge-graph entity from any data source."""

    id: str
    source: str
    external_id: str
    label: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    language: str = "en"
    url: str | None = None
    popularity: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Claim:
    """A normalized (subject, predicate, object) fact."""

    subject_id: str
    predicate: str
    object_value: str
    source: str
    object_id: str | None = None
    predicate_label: str | None = None
    datatype: str = "string"
    qualifiers: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SourceInfo:
    """Metadata describing an ingested data source and its last update."""

    name: str
    dump_location: str
    version: str
    updated_at: str
    entity_count: int = 0
    claim_count: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class FactQuery:
    """A single fact-checking query, typically extracted from an LLM output."""

    subject: str
    predicate: str
    expected_object: str
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CheckStatus(str, Enum):
    """Outcome of checking a FactQuery against the knowledge database."""

    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    NOT_FOUND = "not_found"
    AMBIGUOUS = "ambiguous"


@dataclass(slots=True)
class CheckResult:
    """Structured result of verifying a FactQuery."""

    query: FactQuery
    status: CheckStatus
    confidence: float
    reason: str
    resolved_subject: Entity | None = None
    matched_claims: list[Claim] = field(default_factory=list)
    evidence: list[Claim] = field(default_factory=list)
    candidate_subjects: list[Entity] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query.to_dict(),
            "status": self.status.value,
            "confidence": self.confidence,
            "reason": self.reason,
            "resolved_subject": self.resolved_subject.to_dict() if self.resolved_subject else None,
            "matched_claims": [c.to_dict() for c in self.matched_claims],
            "evidence": [c.to_dict() for c in self.evidence],
            "candidate_subjects": [e.to_dict() for e in self.candidate_subjects],
        }

"""Fact-checking engine that resolves entities, predicates, and verifies claims."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from kdb.models import CheckResult, CheckStatus, Claim, Entity, FactQuery
from kdb.sources.registry import SourceRegistry, default_registry
from kdb.storage.base import KnowledgeStore


def _norm(text: str) -> str:
    return " ".join(text.strip().lower().split())


def _is_exact_entity_match(entity: Entity, query_text: str) -> bool:
    q_raw = query_text.strip()
    q_norm = _norm(q_raw)
    if entity.id == q_raw or entity.external_id == q_raw:
        return True
    if _norm(entity.label) == q_norm:
        return True
    return any(_norm(alias) == q_norm for alias in entity.aliases)


class KnowledgeChecker:
    """Checks FactQuery statements against a KnowledgeStore."""

    def __init__(
        self,
        store: KnowledgeStore,
        registry: SourceRegistry | None = None,
    ) -> None:
        self.store = store
        self.registry = registry or default_registry

    def _expand_predicates(self, predicate: str, source: str | None) -> list[str]:
        candidates = [predicate.strip()]
        sources = (
            [self.registry.get(source)]
            if source
            else self.registry.list_sources()
        )
        for src in sources:
            candidates.extend(src.resolve_predicate_aliases(predicate))

        # Also check if a property entity (e.g. Wikidata P*) is stored in the DB
        for entity in self.store.find_entities(predicate, source=source, limit=3):
            if _is_exact_entity_match(entity, predicate) and entity.external_id.startswith("P"):
                candidates.append(entity.external_id)
                candidates.append(entity.label)

        return list(dict.fromkeys(c for c in candidates if c))

    def _enrich_claim(self, claim: Claim) -> tuple[Claim, set[str]]:
        """Return (display_claim, normalized_match_values) by resolving entity objects."""
        match_values = {_norm(claim.object_value)}
        display_claim = claim

        if claim.object_id:
            match_values.add(_norm(claim.object_id))
            target = self.store.get_entity(claim.object_id)
            if target is not None:
                match_values.add(_norm(target.external_id))
                match_values.add(_norm(target.label))
                for alias in target.aliases:
                    match_values.add(_norm(alias))
                # Populate human-readable label on the returned evidence claim
                display_claim = replace(claim, object_value=target.label)

        return display_claim, match_values

    def _claim_matches(
        self,
        claim: Claim,
        match_values: set[str],
        expected_object: str,
    ) -> bool:
        exp_norm = _norm(expected_object)
        if exp_norm in match_values:
            return True

        # Allow year-only checks against full ISO dates (e.g. "1952" vs "1952-03-11")
        if claim.datatype == "time" and len(exp_norm) == 4 and exp_norm.isdigit():
            if any(v.startswith(f"{exp_norm}-") or v == exp_norm for v in match_values):
                return True

        return False

    def check(self, query: FactQuery) -> CheckResult:
        """Verify a single (subject, predicate, expected_object) triple."""
        candidates = self.store.find_entities(
            query.subject,
            source=query.source,
            limit=5,
        )
        if not candidates:
            return CheckResult(
                query=query,
                status=CheckStatus.NOT_FOUND,
                confidence=0.0,
                reason=f"Subject '{query.subject}' not found in knowledge base.",
            )

        exact_matches = [c for c in candidates if _is_exact_entity_match(c, query.subject)]
        selected_candidates = exact_matches if exact_matches else candidates[:1]
        is_exact_subject = bool(exact_matches)

        predicates = self._expand_predicates(query.predicate, query.source)

        supported_results: list[tuple[Entity, list[Claim], list[Claim]]] = []
        contradicted_results: list[tuple[Entity, list[Claim]]] = []

        for entity in selected_candidates:
            raw_claims = self.store.get_claims(
                entity.id,
                predicates=predicates,
                source=query.source,
            )
            if not raw_claims:
                continue

            enriched_all: list[Claim] = []
            matched: list[Claim] = []
            for raw_claim in raw_claims:
                disp_claim, match_values = self._enrich_claim(raw_claim)
                enriched_all.append(disp_claim)
                if self._claim_matches(raw_claim, match_values, query.expected_object):
                    matched.append(disp_claim)

            if matched:
                supported_results.append((entity, matched, enriched_all))
            else:
                contradicted_results.append((entity, enriched_all))

        if supported_results and contradicted_results:
            all_evidence = [c for _, _, ev in supported_results for c in ev] + [
                c for _, ev in contradicted_results for c in ev
            ]
            return CheckResult(
                query=query,
                status=CheckStatus.AMBIGUOUS,
                confidence=0.5,
                reason=(
                    f"Multiple entities match '{query.subject}' with conflicting "
                    f"evidence for '{query.predicate}'."
                ),
                evidence=all_evidence,
                candidate_subjects=selected_candidates,
            )

        if supported_results:
            entity, matched, evidence = supported_results[0]
            return CheckResult(
                query=query,
                status=CheckStatus.SUPPORTED,
                confidence=1.0 if is_exact_subject else 0.85,
                reason=(
                    f"Verified '{entity.label}' ({entity.id}) -> "
                    f"{query.predicate} = '{query.expected_object}'."
                ),
                resolved_subject=entity,
                matched_claims=matched,
                evidence=evidence,
            )

        if contradicted_results:
            entity, evidence = contradicted_results[0]
            observed = ", ".join(dict.fromkeys(c.object_value for c in evidence))
            return CheckResult(
                query=query,
                status=CheckStatus.CONTRADICTED,
                confidence=0.95 if is_exact_subject else 0.75,
                reason=(
                    f"Contradiction for '{entity.label}' ({entity.id}) on "
                    f"'{query.predicate}': expected '{query.expected_object}', "
                    f"found [{observed}]."
                ),
                resolved_subject=entity,
                evidence=evidence,
            )

        primary = selected_candidates[0]
        return CheckResult(
            query=query,
            status=CheckStatus.NOT_FOUND,
            confidence=0.0,
            reason=(
                f"Subject '{primary.label}' ({primary.id}) found, but no claims "
                f"exist for predicate '{query.predicate}'."
            ),
            resolved_subject=primary,
        )

    def check_batch(self, queries: Iterable[FactQuery]) -> list[CheckResult]:
        """Verify a sequence of FactQuery objects."""
        return [self.check(q) for q in queries]

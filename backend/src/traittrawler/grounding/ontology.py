"""Deterministic ontology term validation against a pinned OntologyGraph."""

from __future__ import annotations

from dataclasses import dataclass

from traittrawler.bootstrap.ontology_loader import OntologyGraph


@dataclass(frozen=True)
class TermValidation:
    curie: str
    valid: bool
    label: str = ""
    reason: str = ""


class OntologyGrounder:
    """Validates CURIEs and branch membership deterministically without LLM recall."""

    def __init__(self, graph: OntologyGraph) -> None:
        self.graph = graph

    def validate_curie(
        self,
        curie: str,
        *,
        expected_root_curie: str | None = None,
    ) -> TermValidation:
        term = self.graph.terms.get(curie)
        if term is None:
            return TermValidation(
                curie=curie,
                valid=False,
                reason=f"CURIE {curie!r} does not exist in pinned ontology {self.graph.ontology_id}.",
            )
        if term.is_obsolete:
            return TermValidation(
                curie=curie,
                valid=False,
                label=term.label,
                reason=f"CURIE {curie!r} ({term.label}) is obsolete.",
            )
        if expected_root_curie:
            allowed = {expected_root_curie} | {
                d.curie for d in self.graph.descendants_of(expected_root_curie)
            }
            if curie not in allowed:
                return TermValidation(
                    curie=curie,
                    valid=False,
                    label=term.label,
                    reason=f"CURIE {curie!r} ({term.label}) is not under expected branch {expected_root_curie}.",
                )
        return TermValidation(curie=curie, valid=True, label=term.label)

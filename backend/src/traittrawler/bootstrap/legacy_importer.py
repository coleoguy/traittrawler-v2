"""Import legacy database spreadsheet rows as strictly segregated legacy_curated records."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from traittrawler.bootstrap.ontology_loader import OntologyGraph
from traittrawler.bootstrap.spreadsheet_profiler import (
    _match_text_to_ontology,
    _try_float,
    read_spreadsheet_rows,
)
from traittrawler.core.types import (
    CandidateClaimInput,
    FieldState,
    SignalType,
    TaxonIdentityInput,
    TraitValue,
)
from traittrawler.core.writer import SingleWriter


@dataclass
class LegacyImportSummary:
    rows_imported: int
    rows_skipped_no_taxon: int
    unique_printed_taxa: int
    rows_missing_citation: int
    mapped_curie_cells: int
    unmapped_categorical_cells: int


def import_legacy_spreadsheet(
    session: Session,
    *,
    project_id: str,
    spreadsheet_path: Path | str,
    taxon_column: str,
    trait_columns: list[str],
    citation_column: str | None = None,
    doi_column: str | None = None,
    ontology: OntologyGraph | None = None,
    writer: SingleWriter | None = None,
    limit: int | None = None,
) -> LegacyImportSummary:
    """Import an existing lab spreadsheet via SingleWriter as legacy_curated / Unverified."""
    w = writer or SingleWriter()
    p = Path(spreadsheet_path).expanduser().resolve()
    _, rows = read_spreadsheet_rows(p, limit=limit)

    imported = 0
    skipped = 0
    missing_cite = 0
    mapped_cells = 0
    unmapped_cells = 0
    taxa_seen: set[str] = set()

    for row in rows:
        printed_name = (row.get(taxon_column) or "").strip()
        if not printed_name:
            skipped += 1
            continue
        taxa_seen.add(printed_name)

        doi = (row.get(doi_column) or "").strip() if doi_column else ""
        citation = (row.get(citation_column) or "").strip() if citation_column else ""
        if not doi and not citation:
            missing_cite += 1

        payload: dict[str, TraitValue] = {}
        for col in trait_columns:
            raw = (row.get(col) or "").strip()
            if not raw or raw.lower() in {"na", "n/a", "nan", "null", "none", "?"}:
                payload[col] = TraitValue(state=FieldState.NOT_REPORTED)
                continue

            num = _try_float(raw)
            curie = None
            curie_label = None
            if num is None and ontology is not None:
                curies, status = _match_text_to_ontology(raw, ontology)
                if curies and status in {"exact", "alias"}:
                    curie = curies[0]
                    curie_label = ontology.terms[curie].label
                    mapped_cells += 1
                else:
                    unmapped_cells += 1

            payload[col] = TraitValue(
                state=FieldState.REPORTED,
                value=raw,
                numeric_value=num,
                ontology_curie=curie,
                ontology_label=curie_label,
            )

        claim = CandidateClaimInput(
            project_id=project_id,
            taxon=TaxonIdentityInput(
                printed_name=printed_name,
                resolution_status="legacy_pending_resolution",
            ),
            trait_payload=payload,
            signal_type=SignalType.LEGACY_CURATED,
            primary_doi=doi or None,
            primary_citation=citation or None,
        )
        w.commit_legacy_record(session, claim, source_spreadsheet=p.name)
        imported += 1

    return LegacyImportSummary(
        rows_imported=imported,
        rows_skipped_no_taxon=skipped,
        unique_printed_taxa=len(taxa_seen),
        rows_missing_citation=missing_cite,
        mapped_curie_cells=mapped_cells,
        unmapped_categorical_cells=unmapped_cells,
    )

"""Profile an existing lab spreadsheet (.csv/.tsv/.xlsx) and map columns/values to a pinned ontology."""

from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path

from openpyxl import load_workbook
from pydantic import BaseModel, Field

from traittrawler.bootstrap.ontology_loader import OntologyGraph, _norm_label

_TAXON_COL_HINTS = {"species", "canonical_species", "taxon", "scientific_name", "binomial", "accepted_name"}
_HIGHER_TAX_HINTS = {
    "kingdom",
    "phylum",
    "class",
    "subclass",
    "order",
    "suborder",
    "infraorder",
    "superfamily",
    "family",
    "subfamily",
    "tribe",
    "subtribe",
    "genus",
    "subgenus",
    "clade",
}
_CITATION_COL_HINTS = {"citation", "doi", "reference", "source", "ref", "paper", "journal", "authors", "year", "title"}
_NOTE_COL_HINTS = {"notes", "note", "comments", "comment", "remarks", "audit_notes", "verbatim_quote"}

# Common biological shorthand aliases to assist mapping onto TOSO / cytogenetic ontologies
_SHORTHAND_ALIASES: dict[str, list[str]] = {
    "x0": ["xo", "male heterogamety"],
    "xo": ["xo", "male heterogamety"],
    "xy": ["xy", "male heterogamety"],
    "xyp": ["xy", "complex xy"],
    "neoxy": ["xy", "complex xy"],
    "zw": ["zw", "female heterogamety"],
    "z0": ["zo", "female heterogamety"],
    "zo": ["zo", "female heterogamety"],
    "tsd": ["temperature dependent sex determination"],
    "esd": ["environmental sex determination"],
    "gsd": ["genotypic sex determination"],
    "pge": ["paternal genome elimination"],
}


class ValueMappingSuggestion(BaseModel):
    raw_value: str
    count: int
    matched_curies: list[str] = Field(default_factory=list)
    matched_labels: list[str] = Field(default_factory=list)
    status: str  # exact, alias, ambiguous, unmapped


class ColumnProfile(BaseModel):
    name: str
    inferred_role: str  # taxon_name, higher_taxonomy, citation_or_doi, numeric_trait, categorical_trait, notes
    non_null_count: int
    null_count: int
    distinct_count: int
    numeric_min: float | None = None
    numeric_max: float | None = None
    numeric_median: float | None = None
    top_values: list[tuple[str, int]] = Field(default_factory=list)
    suggested_ontology_curies: list[str] = Field(default_factory=list)
    value_mappings: list[ValueMappingSuggestion] = Field(default_factory=list)
    unmapped_value_count: int = 0


class SpreadsheetProfile(BaseModel):
    source_path: str
    row_count: int
    column_count: int
    detected_taxon_column: str | None = None
    detected_citation_columns: list[str] = Field(default_factory=list)
    columns: list[ColumnProfile] = Field(default_factory=list)


def read_spreadsheet_rows(path: Path | str, *, limit: int | None = None) -> tuple[list[str], list[dict[str, str]]]:
    """Read .csv, .tsv, or .xlsx into (headers, list_of_row_dicts)."""
    p = Path(path).expanduser().resolve()
    ext = p.suffix.lower()

    if ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        with p.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh, delimiter=delim)
            headers = [h for h in (reader.fieldnames or []) if h is not None]
            rows: list[dict[str, str]] = []
            for idx, r in enumerate(reader):
                if limit is not None and idx >= limit:
                    break
                rows.append({h: (r.get(h) or "").strip() for h in headers})
            return headers, rows

    if ext in {".xlsx", ".xlsm"}:
        wb = load_workbook(p, read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        first = next(it, None)
        if not first:
            wb.close()
            return [], []
        headers = [str(h).strip() if h is not None else f"col_{i}" for i, h in enumerate(first)]
        rows = []
        for idx, raw_row in enumerate(it):
            if limit is not None and idx >= limit:
                break
            rows.append(
                {
                    headers[i]: ("" if i >= len(raw_row) or raw_row[i] is None else str(raw_row[i]).strip())
                    for i in range(len(headers))
                }
            )
        wb.close()
        return headers, rows

    raise ValueError(f"Unsupported spreadsheet format: {p.suffix}")


def _try_float(val: str) -> float | None:
    if not val:
        return None
    s = val.strip()
    if s.lower() in {"na", "n/a", "nan", "null", "none", "?", "-"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _match_text_to_ontology(text: str, graph: OntologyGraph) -> tuple[list[str], str]:
    """Match a column header or cell value against ontology labels/synonyms/aliases."""
    norm = _norm_label(text)
    if not norm:
        return [], "unmapped"

    exact = graph.find_by_label(text)
    if len(exact) == 1:
        return [exact[0].curie], "exact"
    if len(exact) > 1:
        return [t.curie for t in exact], "ambiguous"

    # Try shorthand aliases (e.g., Xyp, X0, TSD, GSD)
    compact = re.sub(r"[^a-z0-9]", "", text.lower())
    for alias_target in _SHORTHAND_ALIASES.get(compact, []):
        alias_hits = graph.find_by_label(alias_target)
        if alias_hits:
            return [t.curie for t in alias_hits], "alias"

    # Fallback: check if normalized text contains a multi-char ontology label cleanly
    token_hits = [
        t.curie
        for t in graph.terms.values()
        if t.label and len(_norm_label(t.label)) >= 4 and _norm_label(t.label) == norm
    ]
    if token_hits:
        return token_hits, "exact" if len(token_hits) == 1 else "ambiguous"

    return [], "unmapped"


def profile_spreadsheet(
    path: Path | str,
    *,
    ontology: OntologyGraph | None = None,
    max_rows: int | None = None,
) -> SpreadsheetProfile:
    """Profile an existing database spreadsheet and propose ontology column/value mappings."""
    headers, rows = read_spreadsheet_rows(path, limit=max_rows)
    profiles: list[ColumnProfile] = []
    detected_taxon: str | None = None
    detected_citations: list[str] = []

    for col in headers:
        col_norm = _norm_label(col).replace(" ", "_")
        vals = [r.get(col, "") for r in rows]
        non_empty = [
            v for v in vals if v and v.lower() not in {"na", "n/a", "nan", "null", "none"}
        ]
        null_cnt = len(vals) - len(non_empty)
        counts = Counter(non_empty)
        nums = [x for x in (_try_float(v) for v in non_empty) if x is not None]
        numeric_ratio = len(nums) / len(non_empty) if non_empty else 0.0

        # Role inference
        if col_norm in _TAXON_COL_HINTS or "species" in col_norm:
            role = "taxon_name"
            if detected_taxon is None or col_norm in {"species", "canonical_species"}:
                detected_taxon = col
        elif col_norm in _HIGHER_TAX_HINTS:
            role = "higher_taxonomy"
        elif col_norm in _CITATION_COL_HINTS or any(k in col_norm for k in ("doi", "citation", "author", "year", "ref")):
            role = "citation_or_doi"
            detected_citations.append(col)
        elif col_norm in _NOTE_COL_HINTS:
            role = "notes"
        elif numeric_ratio >= 0.75 and non_empty:
            role = "numeric_trait"
        else:
            role = "categorical_trait"

        num_min = num_max = num_med = None
        if nums:
            s_nums = sorted(nums)
            num_min = s_nums[0]
            num_max = s_nums[-1]
            num_med = s_nums[len(s_nums) // 2]

        suggested_col_curies: list[str] = []
        value_mappings: list[ValueMappingSuggestion] = []
        unmapped_cnt = 0

        if ontology is not None and role in {"numeric_trait", "categorical_trait"}:
            col_curies, _ = _match_text_to_ontology(col.replace("_", " "), ontology)
            suggested_col_curies = col_curies

            if role == "categorical_trait":
                for raw_val, cnt in counts.most_common(40):
                    curies, status = _match_text_to_ontology(raw_val, ontology)
                    if status == "unmapped":
                        unmapped_cnt += 1
                    value_mappings.append(
                        ValueMappingSuggestion(
                            raw_value=raw_val,
                            count=cnt,
                            matched_curies=curies,
                            matched_labels=[ontology.terms[c].label for c in curies if c in ontology.terms],
                            status=status,
                        )
                    )

        profiles.append(
            ColumnProfile(
                name=col,
                inferred_role=role,
                non_null_count=len(non_empty),
                null_count=null_cnt,
                distinct_count=len(counts),
                numeric_min=num_min,
                numeric_max=num_max,
                numeric_median=num_med,
                top_values=counts.most_common(10),
                suggested_ontology_curies=suggested_col_curies,
                value_mappings=value_mappings,
                unmapped_value_count=unmapped_cnt,
            )
        )

    return SpreadsheetProfile(
        source_path=str(Path(path).expanduser().resolve()),
        row_count=len(rows),
        column_count=len(headers),
        detected_taxon_column=detected_taxon,
        detected_citation_columns=detected_citations,
        columns=profiles,
    )

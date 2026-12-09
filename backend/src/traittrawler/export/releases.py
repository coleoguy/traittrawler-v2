"""Export curated datasets in reproducible, FAIR formats with SHA-256 manifests."""

from __future__ import annotations

import csv
import hashlib
import html
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from traittrawler.core.models import CanonicalRecord, EvidenceAnchor, Project, SchemaVersion


@dataclass
class ReleaseBundle:
    output_dir: Path
    record_count: int
    files: dict[str, Path]
    manifest_path: Path


def _flatten_record(rec: CanonicalRecord, anchors: list[EvidenceAnchor]) -> dict[str, Any]:
    primary_anchor = anchors[0] if anchors else None
    flat: dict[str, Any] = {
        "record_id": rec.id,
        "printed_name": rec.printed_name,
        "canonical_species": rec.canonical_species or "",
        "subspecies": rec.subspecies or "",
        "ncbi_taxid": rec.ncbi_taxid if rec.ncbi_taxid is not None else "",
        "gbif_usage_key": rec.gbif_usage_key if rec.gbif_usage_key is not None else "",
        "taxon_resolution_status": rec.taxon_resolution_status,
        "signal_type": rec.signal_type,
        "curation_status": rec.curation_status,
        "is_compilation": rec.is_compilation,
        "primary_doi": rec.primary_doi or "",
        "primary_citation": rec.primary_citation or "",
        "calibrated_confidence": rec.calibrated_confidence if rec.calibrated_confidence is not None else "",
        "confidence_tier": rec.confidence_tier or "",
        "dwc_basisOfRecord": rec.dwc_basis_of_record,
        "dwc_identificationVerificationStatus": rec.dwc_verification_status,
        "dwc_recordedBy": rec.dwc_recorded_by,
        "pav_curatedBy": rec.pav_curated_by or "",
        "prov_wasDerivedFrom": rec.prov_was_derived_from,
        "document_sha256": primary_anchor.document_sha256 if primary_anchor else "",
        "page_number": primary_anchor.page_number if primary_anchor else "",
        "verbatim_quote": primary_anchor.verbatim_quote if primary_anchor else "",
        "grounding_mode": primary_anchor.grounding_mode if primary_anchor else "",
        "grounding_score": primary_anchor.grounding_score if primary_anchor else "",
    }
    for slot, tv in sorted((rec.trait_payload or {}).items()):
        if isinstance(tv, dict):
            flat[f"{slot}__state"] = tv.get("state", "")
            flat[f"{slot}__value"] = tv.get("numeric_value") if tv.get("numeric_value") is not None else (tv.get("value") or "")
            flat[f"{slot}__curie"] = tv.get("ontology_curie") or ""
        else:
            flat[slot] = tv
    return flat


def build_release_bundle(
    session: Session,
    *,
    project_id: str,
    output_dir: Path | str,
    verified_only: bool = False,
) -> ReleaseBundle:
    """Export TSV, JSONL, GoaT-ready NCBI TSV, LinkML schema snapshot, HTML Evidence Bundle, and MANIFEST.sha256."""
    out = Path(output_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    proj = session.get(Project, project_id)
    stmt = select(CanonicalRecord).where(CanonicalRecord.project_id == project_id)
    if verified_only:
        stmt = stmt.where(CanonicalRecord.dwc_verification_status == "ValidatedByHuman")
    records = session.execute(stmt.order_by(CanonicalRecord.created_at)).scalars().all()

    anchors_by_rec: dict[str, list[EvidenceAnchor]] = {}
    for rec in records:
        anchors_by_rec[rec.id] = list(
            session.execute(select(EvidenceAnchor).where(EvidenceAnchor.record_id == rec.id)).scalars().all()
        )

    flat_rows = [_flatten_record(r, anchors_by_rec[r.id]) for r in records]
    all_headers: list[str] = []
    for fr in flat_rows:
        for k in fr:
            if k not in all_headers:
                all_headers.append(k)

    files: dict[str, Path] = {}

    # 1. TSV
    tsv_path = out / "records.tsv"
    with tsv_path.open("w", encoding="utf-8", newline="") as fh:
        if all_headers:
            writer = csv.DictWriter(fh, fieldnames=all_headers, delimiter="\t", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(flat_rows)
        else:
            fh.write("record_id\tprinted_name\n")
    files["tsv"] = tsv_path

    # 2. JSONL (full nested LinkML-aligned records)
    jsonl_path = out / "records.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(
                json.dumps(
                    {
                        "record_id": rec.id,
                        "printed_name": rec.printed_name,
                        "canonical_species": rec.canonical_species,
                        "ncbi_taxid": rec.ncbi_taxid,
                        "gbif_usage_key": rec.gbif_usage_key,
                        "curation_status": rec.curation_status,
                        "dwc_basisOfRecord": rec.dwc_basis_of_record,
                        "dwc_identificationVerificationStatus": rec.dwc_verification_status,
                        "pav_curatedBy": rec.pav_curated_by,
                        "primary_doi": rec.primary_doi,
                        "trait_payload": rec.trait_payload,
                        "evidence_anchors": [
                            {
                                "document_sha256": a.document_sha256,
                                "page_number": a.page_number,
                                "verbatim_quote": a.verbatim_quote,
                                "grounding_mode": a.grounding_mode,
                                "grounding_score": a.grounding_score,
                            }
                            for a in anchors_by_rec[rec.id]
                        ],
                    }
                )
                + "\n"
            )
    files["jsonl"] = jsonl_path

    # 3. GoaT-ready table (keyed by ncbi_taxid)
    goat_path = out / "goat_ncbi_export.tsv"
    with goat_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["ncbi_taxid", "canonical_species", "printed_name", "curation_status", "primary_doi", "trait_payload_json"])
        for rec in records:
            if rec.ncbi_taxid is not None:
                w.writerow([
                    rec.ncbi_taxid,
                    rec.canonical_species or "",
                    rec.printed_name,
                    rec.curation_status,
                    rec.primary_doi or "",
                    json.dumps(rec.trait_payload, sort_keys=True),
                ])
    files["goat_tsv"] = goat_path

    # 4. Active LinkML Schema snapshot
    schema_row = session.execute(
        select(SchemaVersion)
        .where(SchemaVersion.project_id == project_id, SchemaVersion.is_active.is_(True))
        .limit(1)
    ).scalar_one_or_none()
    if schema_row:
        schema_path = out / "schema.linkml.yaml"
        schema_path.write_text(schema_row.linkml_yaml, encoding="utf-8")
        files["schema"] = schema_path

    # 5. Standalone HTML Evidence Bundle
    html_path = out / "evidence_bundle.html"
    cards = []
    for rec in records[:500]:
        anch = anchors_by_rec[rec.id]
        quote_html = "".join(
            f"<blockquote><mark>{html.escape(a.verbatim_quote)}</mark> "
            f"<small>(p.{a.page_number}, {html.escape(a.grounding_mode)}, sha {a.document_sha256[:10]})</small></blockquote>"
            for a in anch
        ) or "<p><em>Legacy record — awaiting PDF grounding.</em></p>"
        traits_html = "".join(
            f"<li><code>{html.escape(k)}</code>: {html.escape(json.dumps(v))}</li>"
            for k, v in (rec.trait_payload or {}).items()
        )
        cards.append(
            f"<article class='card'>"
            f"<h3><em>{html.escape(rec.printed_name)}</em> "
            f"<span class='badge'>{html.escape(rec.curation_status)}</span> "
            f"<span class='badge'>{html.escape(rec.dwc_verification_status)}</span></h3>"
            f"<p class='meta'>DOI: {html.escape(rec.primary_doi or 'n/a')} | NCBI TaxID: {rec.ncbi_taxid or 'n/a'} | Curator: {html.escape(rec.pav_curated_by or 'AI')}</p>"
            f"<ul>{traits_html}</ul>{quote_html}</article>"
        )
    html_doc = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>TraitTrawler Evidence Bundle — {html.escape(proj.name if proj else project_id)}</title>"
        "<style>body{font-family:system-ui,sans-serif;max-width:980px;margin:2rem auto;padding:0 1rem;background:#f8fafc;color:#0f172a}"
        ".card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:1rem 1.25rem;margin-bottom:1rem}"
        ".badge{font-size:12px;background:#e0f2fe;color:#0369a1;padding:2px 8px;border-radius:999px;margin-left:6px;font-weight:600}"
        ".meta{font-size:13px;color:#475569}blockquote{border-left:4px solid #f59e0b;margin:0.75rem 0;padding:0.4rem 0.75rem;background:#fffbeb}"
        "mark{background:#fef08a;padding:1px 3px}</style></head><body>"
        f"<h1>TraitTrawler 2.0 Evidence Bundle — {html.escape(proj.name if proj else project_id)}</h1>"
        f"<p>Total records: <strong>{len(records)}</strong> (verified_only={verified_only})</p>"
        + "".join(cards)
        + "</body></html>"
    )
    html_path.write_text(html_doc, encoding="utf-8")
    files["evidence_html"] = html_path

    # 6. MANIFEST.sha256
    manifest_path = out / "MANIFEST.sha256"
    manifest_lines = []
    for p in sorted(files.values(), key=lambda x: x.name):
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        manifest_lines.append(f"{digest}  {p.name}")
    manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

    return ReleaseBundle(
        output_dir=out,
        record_count=len(records),
        files=files,
        manifest_path=manifest_path,
    )

"""Dual independent extractors + monograph page-window chunker + adjudicator."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from traittrawler.bootstrap.ontology_loader import OntologyGraph
from traittrawler.core.blobs import BlobStore
from traittrawler.core.models import Document, DocumentPage, ExtractionRun, RulebookVersion, SchemaVersion
from traittrawler.core.types import (
    CandidateClaimInput,
    EvidenceAnchorInput,
    FieldState,
    GroundingMode,
    HookResult,
    HookSeverity,
    SignalType,
    SourceModality,
    TraitValue,
)
from traittrawler.core.writer import CommitOutcome, SingleWriter
from traittrawler.grounding.quote_anchor import verify_quote_against_page
from traittrawler.grounding.taxonomy import TaxonomyResolver
from traittrawler.ingest.pdf_parser import render_region_crop
from traittrawler.providers.base import ModelRequest, PipelineRole
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.calibration import IsotonicCalibrator
from traittrawler.validation.hooks import HookRunner, ValidationContext


@dataclass
class PageWindow:
    start_page: int
    end_page: int
    combined_text: str
    has_tables: bool
    has_figures: bool


@dataclass
class ExtractedCandidate:
    printed_name: str
    page_number: int
    verbatim_quote: str
    trait_payload: dict[str, TraitValue]
    signal_type: SignalType = SignalType.PRIMARY
    is_compilation: bool = False
    primary_doi: str | None = None
    primary_citation: str | None = None
    raw_confidence: float = 0.75
    extractor_role: str = "extractor_a"
    model_id: str = ""
    notes: str | None = None


@dataclass
class AdjudicatedClaim:
    claim: CandidateClaimInput
    agreement_score: float
    extractor_a_present: bool
    extractor_b_present: bool
    disagreement_notes: list[str] = field(default_factory=list)
    raw_claims: list[dict[str, Any]] = field(default_factory=list)


def build_page_windows(
    pages: list[DocumentPage],
    *,
    max_chars_per_window: int = 16000,
    max_pages_per_window: int = 4,
    overlap_pages: int = 1,
) -> list[PageWindow]:
    """Slice large papers and monographs into overlapping page windows to eliminate under-recall."""
    if not pages:
        return []
    ordered = sorted(pages, key=lambda p: p.page_number)
    windows: list[PageWindow] = []
    i = 0
    n = len(ordered)

    while i < n:
        chunk: list[DocumentPage] = []
        char_budget = 0
        j = i
        while j < n and len(chunk) < max_pages_per_window:
            pg = ordered[j]
            pg_block = f"\n--- PAGE {pg.page_number} ---\n{pg.clean_text}\n"
            if chunk and char_budget + len(pg_block) > max_chars_per_window:
                break
            chunk.append(pg)
            char_budget += len(pg_block)
            j += 1

        if not chunk:
            chunk = [ordered[i]]
            j = i + 1

        text = "\n".join(f"--- PAGE {p.page_number} ---\n{p.clean_text}" for p in chunk)
        windows.append(
            PageWindow(
                start_page=chunk[0].page_number,
                end_page=chunk[-1].page_number,
                combined_text=text,
                has_tables=any(bool(p.tables_json) for p in chunk),
                has_figures=any(bool(p.figures_json) for p in chunk),
            )
        )
        if j >= n:
            break
        step = max(1, len(chunk) - overlap_pages)
        i += step

    return windows


def _extract_json_block(raw_text: str) -> Any:
    """Robustly parse JSON output even if wrapped in markdown fences."""
    cleaned = raw_text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", cleaned, flags=re.S | re.I)
    if m:
        cleaned = m.group(1).strip()
    return json.loads(cleaned)


def build_extraction_prompt(
    *,
    window: PageWindow,
    schema_yaml: str,
    rulebook_markdown: str,
    doc_doi: str | None,
    doc_title: str | None,
) -> ModelRequest:
    system_prompt = (
        "You are a precision scientific trait extraction engine for TraitTrawler 2.0.\n"
        "STRICT RULES:\n"
        "1. Preserve the EXACT `printed_name` as written in the paper (never silently replace common names or typos).\n"
        "2. Every record MUST include an exact `page_number` and a literal `verbatim_quote` copied character-for-character from that page.\n"
        "3. Never fabricate ontology CURIEs or numbers. Use the 5 explicit field states: "
        "reported | not_reported | unresolved | conflicting | not_applicable.\n"
        "4. Distinguish primary observations (`primary`) from secondary review tables (`compilation`) and figure-only reads (`figure_extracted`).\n"
        "5. Return ONLY valid JSON: {\"records\": [...]}.\n"
    )
    user_prompt = (
        f"DOCUMENT METADATA:\n- Title: {doc_title or 'unknown'}\n- DOI: {doc_doi or 'unknown'}\n"
        f"- Page Window: {window.start_page}..{window.end_page}\n\n"
        f"COMPILED LINKML SCHEMA:\n{schema_yaml[:4000]}\n\n"
        f"RULEBOOK:\n{rulebook_markdown[:4000]}\n\n"
        f"SOURCE TEXT:\n{window.combined_text}\n\n"
        "Return JSON with key `records`, where each item has:\n"
        "{\n"
        '  "printed_name": "exact taxon string",\n'
        '  "page_number": 1,\n'
        '  "verbatim_quote": "exact literal quote from page",\n'
        '  "signal_type": "primary" | "compilation" | "figure_extracted",\n'
        '  "is_compilation": false,\n'
        '  "primary_doi": "optional DOI",\n'
        '  "primary_citation": "optional citation",\n'
        '  "raw_confidence": 0.9,\n'
        '  "traits": {\n'
        '    "<slot_name>": {"state": "reported", "value": "...", "numeric_value": null, "unit": null, "ontology_curie": "TOSO:...", "ontology_label": "..."}\n'
        "  }\n"
        "}"
    )
    return ModelRequest(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        json_schema={"type": "object", "properties": {"records": {"type": "array"}}, "required": ["records"]},
        temperature=0.0,
        max_tokens=4096,
    )


def _parse_extracted_records(
    raw_obj: Any,
    *,
    role: str,
    model_id: str = "",
    default_doi: str | None,
) -> list[ExtractedCandidate]:
    records_list = raw_obj.get("records", []) if isinstance(raw_obj, dict) else (raw_obj if isinstance(raw_obj, list) else [])
    out: list[ExtractedCandidate] = []
    for item in records_list:
        if not isinstance(item, dict):
            continue
        printed = str(item.get("printed_name") or "").strip()
        quote = str(item.get("verbatim_quote") or "").strip()
        if not printed:
            continue
        try:
            page_num = max(1, int(item.get("page_number") or 1))
        except (TypeError, ValueError):
            page_num = 1
        traits_raw = item.get("traits") or item.get("trait_payload") or {}
        parsed_traits: dict[str, TraitValue] = {}
        if isinstance(traits_raw, dict):
            for k, v in traits_raw.items():
                if isinstance(v, dict):
                    try:
                        parsed_traits[k] = TraitValue(**v)
                    except Exception:
                        parsed_traits[k] = TraitValue(state=FieldState.UNRESOLVED, value=str(v))
                elif v is not None:
                    parsed_traits[k] = TraitValue(state=FieldState.REPORTED, value=v)

        sig_raw = str(item.get("signal_type") or "primary").lower()
        sig = SignalType(sig_raw) if sig_raw in {s.value for s in SignalType} else SignalType.PRIMARY
        out.append(
            ExtractedCandidate(
                printed_name=printed,
                page_number=page_num,
                verbatim_quote=quote,
                trait_payload=parsed_traits,
                signal_type=sig,
                is_compilation=bool(item.get("is_compilation", sig == SignalType.COMPILATION)),
                primary_doi=item.get("primary_doi") or default_doi,
                primary_citation=item.get("primary_citation"),
                raw_confidence=float(item.get("raw_confidence") or 0.75),
                extractor_role=role,
                model_id=model_id,
                notes=item.get("notes"),
            )
        )
    return out


def _norm_key(c: ExtractedCandidate) -> tuple[str, int]:
    return (re.sub(r"\s+", " ", c.printed_name.lower()).strip(), c.page_number)


def _compare_trait_payloads(
    a: dict[str, TraitValue], b: dict[str, TraitValue]
) -> tuple[float, list[str]]:
    keys = sorted(set(a.keys()) | set(b.keys()))
    if not keys:
        return 1.0, []
    matches = 0
    diffs: list[str] = []
    for k in keys:
        va = a.get(k)
        vb = b.get(k)
        if va is None or vb is None:
            diffs.append(f"Slot {k!r} reported by only one extractor.")
            continue
        same_state = va.state == vb.state
        same_curie = (va.ontology_curie or "") == (vb.ontology_curie or "")
        same_num = va.numeric_value == vb.numeric_value
        same_val = str(va.value or "").strip().lower() == str(vb.value or "").strip().lower()
        if same_state and same_curie and same_num and same_val:
            matches += 1
        else:
            diffs.append(
                f"Slot {k!r} disagrees: A=({va.state.value}, {va.value}, {va.numeric_value}, {va.ontology_curie}) "
                f"vs B=({vb.state.value}, {vb.value}, {vb.numeric_value}, {vb.ontology_curie})"
            )
    return round(matches / len(keys), 3), diffs


def adjudicate_dual_extractions(
    *,
    project_id: str,
    document: Document,
    pages_by_num: dict[int, DocumentPage],
    candidates_a: list[ExtractedCandidate],
    candidates_b: list[ExtractedCandidate] | None,
    taxonomy: TaxonomyResolver,
    recorded_by: str = "TraitTrawler/2.0",
) -> list[AdjudicatedClaim]:
    """Reconcile Extractor A and Extractor B outputs, grounding every quote against page text."""
    b_map: dict[tuple[str, int], ExtractedCandidate] = {}
    if candidates_b:
        for cb in candidates_b:
            b_map[_norm_key(cb)] = cb

    adjudicated: list[AdjudicatedClaim] = []
    seen_keys: set[tuple[str, int]] = set()

    def _cand_to_raw(c: ExtractedCandidate) -> dict[str, Any]:
        return {
            "extractor_role": c.extractor_role,
            "model_id": c.model_id,
            "printed_name": c.printed_name,
            "page_number": c.page_number,
            "verbatim_quote": c.verbatim_quote,
            "trait_payload": {k: v.model_dump(mode="json") for k, v in c.trait_payload.items()},
            "raw_confidence": c.raw_confidence,
        }

    def _build_claim(
        primary: ExtractedCandidate,
        *,
        agreement: float,
        has_a: bool,
        has_b: bool,
        diffs: list[str],
        raw_list: list[dict[str, Any]],
    ) -> AdjudicatedClaim:
        pg = pages_by_num.get(primary.page_number)
        if pg is not None:
            g = verify_quote_against_page(
                primary.verbatim_quote,
                pg.clean_text,
                page_blocks=pg.blocks_json,
            )
        else:
            g = verify_quote_against_page(primary.verbatim_quote, "")

        anchor = EvidenceAnchorInput(
            document_sha256=document.sha256,
            page_number=primary.page_number,
            verbatim_quote=primary.verbatim_quote,
            context_before_10w=g.context_before_10w,
            context_after_10w=g.context_after_10w,
            bbox_json=g.matched_bboxes,
            source_modality=SourceModality.IMAGE if primary.signal_type == SignalType.FIGURE_EXTRACTED else SourceModality.TEXT,
            grounding_mode=g.mode,
            grounding_score=g.score,
        )
        taxon = taxonomy.resolve(primary.printed_name)
        combined_conf = round(0.5 * primary.raw_confidence + 0.3 * g.score + 0.2 * agreement, 3)
        tier = "high" if combined_conf >= 0.85 and not diffs else ("medium" if combined_conf >= 0.65 else "low")
        note_text = primary.notes or ""
        if diffs:
            note_text = (note_text + " | " if note_text else "") + "DISAGREEMENT: " + "; ".join(diffs)

        claim = CandidateClaimInput(
            project_id=project_id,
            taxon=taxon,
            trait_payload=primary.trait_payload,
            evidence_anchors=[anchor],
            signal_type=primary.signal_type,
            is_compilation=primary.is_compilation,
            primary_doi=primary.primary_doi or document.doi,
            primary_citation=primary.primary_citation or document.extracted_title,
            recorded_by=recorded_by,
            calibrated_confidence=combined_conf,
            confidence_tier=tier,
            notes=note_text or None,
        )
        return AdjudicatedClaim(
            claim=claim,
            agreement_score=agreement,
            extractor_a_present=has_a,
            extractor_b_present=has_b,
            disagreement_notes=diffs,
            raw_claims=raw_list,
        )

    for ca in candidates_a:
        key = _norm_key(ca)
        seen_keys.add(key)
        cb = b_map.get(key)
        if cb is not None:
            agree, diffs = _compare_trait_payloads(ca.trait_payload, cb.trait_payload)
            adjudicated.append(
                _build_claim(
                    ca,
                    agreement=agree,
                    has_a=True,
                    has_b=True,
                    diffs=diffs,
                    raw_list=[_cand_to_raw(ca), _cand_to_raw(cb)],
                )
            )
        else:
            diffs = ["Captured by Extractor A only (absent from Extractor B)."] if candidates_b is not None else []
            adjudicated.append(
                _build_claim(
                    ca,
                    agreement=0.5 if candidates_b is not None else 0.8,
                    has_a=True,
                    has_b=False,
                    diffs=diffs,
                    raw_list=[_cand_to_raw(ca)],
                )
            )

    if candidates_b:
        for cb in candidates_b:
            key = _norm_key(cb)
            if key not in seen_keys:
                adjudicated.append(
                    _build_claim(
                        cb,
                        agreement=0.5,
                        has_a=False,
                        has_b=True,
                        diffs=["Captured by Extractor B only (absent from Extractor A)."],
                        raw_list=[_cand_to_raw(cb)],
                    )
                )

    return adjudicated


def run_document_extraction_pipeline(
    session: Session,
    *,
    project_id: str,
    document_sha256: str,
    router: UniversalModelRouter,
    ontology: OntologyGraph | None = None,
    taxonomy: TaxonomyResolver | None = None,
    hook_runner: HookRunner | None = None,
    writer: SingleWriter | None = None,
    blob_store: BlobStore | None = None,
    calibrator: IsotonicCalibrator | None = None,
    enable_dual_extraction: bool = True,
    enable_figure_vision: bool = True,
) -> list[CommitOutcome]:
    """Run full page-windowed dual extraction + optional figure-crop vision -> grounding -> hooks -> SingleWriter."""
    doc = session.get(Document, document_sha256)
    if doc is None:
        raise ValueError(f"Document sha256={document_sha256} not found.")

    pages = session.execute(
        select(DocumentPage)
        .where(DocumentPage.document_sha256 == document_sha256)
        .order_by(DocumentPage.page_number)
    ).scalars().all()
    pages_by_num = {p.page_number: p for p in pages}

    schema_row = session.execute(
        select(SchemaVersion)
        .where(SchemaVersion.project_id == project_id, SchemaVersion.is_active.is_(True))
        .limit(1)
    ).scalar_one_or_none()
    rb_row = session.execute(
        select(RulebookVersion)
        .where(RulebookVersion.project_id == project_id)
        .order_by(RulebookVersion.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()

    schema_yaml = schema_row.linkml_yaml if schema_row else ""
    rb_md = rb_row.markdown_body if rb_row else ""
    windows = build_page_windows(list(pages))

    cands_a: list[ExtractedCandidate] = []
    cands_b: list[ExtractedCandidate] | None = [] if (enable_dual_extraction and PipelineRole.EXTRACTOR_B in router.routes) else None

    for win in windows:
        req = build_extraction_prompt(
            window=win,
            schema_yaml=schema_yaml,
            rulebook_markdown=rb_md,
            doc_doi=doc.doi,
            doc_title=doc.extracted_title or doc.expected_title,
        )
        resp_a = router.invoke(PipelineRole.EXTRACTOR_A, req)
        session.add(
            ExtractionRun(
                project_id=project_id,
                document_sha256=doc.sha256,
                role="extractor_a",
                provider_mode=resp_a.provider_mode.value,
                model_id=resp_a.model_id,
                rulebook_version_id=rb_row.id if rb_row else None,
                prompt_tokens=resp_a.prompt_tokens,
                completion_tokens=resp_a.completion_tokens,
                estimated_cost_usd=resp_a.estimated_cost_usd,
            )
        )
        parsed_a = resp_a.parsed_json if resp_a.parsed_json is not None else _extract_json_block(resp_a.raw_text)
        cands_a.extend(
            _parse_extracted_records(parsed_a, role="extractor_a", model_id=resp_a.model_id, default_doi=doc.doi)
        )

        if cands_b is not None:
            resp_b = router.invoke(PipelineRole.EXTRACTOR_B, req)
            session.add(
                ExtractionRun(
                    project_id=project_id,
                    document_sha256=doc.sha256,
                    role="extractor_b",
                    provider_mode=resp_b.provider_mode.value,
                    model_id=resp_b.model_id,
                    rulebook_version_id=rb_row.id if rb_row else None,
                    prompt_tokens=resp_b.prompt_tokens,
                    completion_tokens=resp_b.completion_tokens,
                    estimated_cost_usd=resp_b.estimated_cost_usd,
                )
            )
            parsed_b = resp_b.parsed_json if resp_b.parsed_json is not None else _extract_json_block(resp_b.raw_text)
            cands_b.extend(
                _parse_extracted_records(parsed_b, role="extractor_b", model_id=resp_b.model_id, default_doi=doc.doi)
            )

    tax = taxonomy or TaxonomyResolver(offline=True)
    adjudicated = adjudicate_dual_extractions(
        project_id=project_id,
        document=doc,
        pages_by_num=pages_by_num,
        candidates_a=cands_a,
        candidates_b=cands_b,
        taxonomy=tax,
    )

    runner = hook_runner or HookRunner()
    ctx = ValidationContext(
        ontology=ontology,
        schema_json=schema_row.json_schema if schema_row else None,
    )
    w = writer or SingleWriter()
    outcomes: list[CommitOutcome] = []

    for adj in adjudicated:
        if calibrator is not None and adj.claim.calibrated_confidence is not None:
            cal_val = calibrator.predict(adj.claim.calibrated_confidence)
            adj.claim.calibrated_confidence = cal_val
            adj.claim.confidence_tier = (
                "medium" if adj.disagreement_notes and cal_val >= 0.85 else IsotonicCalibrator.tier(cal_val)
            )
        hooks = runner.run(adj.claim, ctx)
        if adj.disagreement_notes:
            hooks.append(
                HookResult.failed(
                    "hook_dual_extractor_agreement",
                    "; ".join(adj.disagreement_notes),
                    HookSeverity.SOFT,
                )
            )
        outcomes.append(w.commit_machine_claim(session, adj.claim, hooks, raw_claims=adj.raw_claims))

    # Optional Figure-Crop Vision pass when FIGURE_VISION is routed and figures were detected
    if enable_figure_vision and blob_store is not None and PipelineRole.FIGURE_VISION in router.routes:
        pdf_abspath = blob_store.resolve(doc.blob_relpath)
        for pg in pages:
            for fig in (pg.figures_json or [])[:4]:
                bbox = fig.get("bbox")
                if not bbox:
                    continue
                crop_rel = render_region_crop(pdf_abspath, page_number=pg.page_number, bbox=bbox, blob_store=blob_store)
                crop_abs = blob_store.resolve(crop_rel)
                v_req = ModelRequest(
                    system_prompt=(
                        "You are reading a cropped scientific figure or table image for TraitTrawler 2.0. "
                        "Extract only clearly legible species-level values visible in the image. "
                        "Follow the active LinkML schema and Rulebook strictly. "
                        "Return JSON {\"records\": [...]} with signal_type=\"figure_extracted\"."
                    ),
                    user_prompt=(
                        f"Page {pg.page_number} figure crop from {doc.extracted_title or doc.original_filename}.\n\n"
                        f"COMPILED LINKML SCHEMA:\n{schema_yaml[:2500]}\n\n"
                        f"RULEBOOK:\n{rb_md[:2000]}\n\n"
                        f"Page caption context:\n{pg.clean_text[:1500]}"
                    ),
                    json_schema={"type": "object", "properties": {"records": {"type": "array"}}, "required": ["records"]},
                    image_paths=[str(crop_abs)],
                )
                v_resp = router.invoke(PipelineRole.FIGURE_VISION, v_req)
                session.add(
                    ExtractionRun(
                        project_id=project_id,
                        document_sha256=doc.sha256,
                        role="figure_vision",
                        provider_mode=v_resp.provider_mode.value,
                        model_id=v_resp.model_id,
                        rulebook_version_id=rb_row.id if rb_row else None,
                        prompt_tokens=v_resp.prompt_tokens,
                        completion_tokens=v_resp.completion_tokens,
                        estimated_cost_usd=v_resp.estimated_cost_usd,
                    )
                )
                v_parsed = v_resp.parsed_json if v_resp.parsed_json is not None else _extract_json_block(v_resp.raw_text)
                for fc in _parse_extracted_records(
                    v_parsed, role="figure_vision", model_id=v_resp.model_id, default_doi=doc.doi
                ):
                    anchor = EvidenceAnchorInput(
                        document_sha256=doc.sha256,
                        page_number=pg.page_number,
                        verbatim_quote=fc.verbatim_quote or f"Figure panel on page {pg.page_number}",
                        bbox_json=[bbox],
                        crop_blob_path=crop_rel,
                        source_modality=SourceModality.IMAGE,
                        grounding_mode=GroundingMode.FIGURE_CROP,
                        grounding_score=0.85,
                    )
                    f_claim = CandidateClaimInput(
                        project_id=project_id,
                        taxon=tax.resolve(fc.printed_name),
                        trait_payload=fc.trait_payload,
                        evidence_anchors=[anchor],
                        signal_type=SignalType.FIGURE_EXTRACTED,
                        is_compilation=fc.is_compilation,
                        primary_doi=fc.primary_doi or doc.doi,
                        primary_citation=fc.primary_citation or doc.extracted_title,
                        calibrated_confidence=min(0.75, fc.raw_confidence),
                        confidence_tier="medium",
                        notes=fc.notes,
                    )
                    f_hooks = runner.run(f_claim, ctx)
                    outcomes.append(
                        w.commit_machine_claim(
                            session,
                            f_claim,
                            f_hooks,
                            raw_claims=[
                                {
                                    "extractor_role": "figure_vision",
                                    "model_id": v_resp.model_id,
                                    "printed_name": fc.printed_name,
                                    "page_number": pg.page_number,
                                    "verbatim_quote": anchor.verbatim_quote,
                                    "trait_payload": {k: v.model_dump(mode="json") for k, v in fc.trait_payload.items()},
                                    "raw_confidence": fc.raw_confidence,
                                }
                            ],
                        )
                    )

    return outcomes

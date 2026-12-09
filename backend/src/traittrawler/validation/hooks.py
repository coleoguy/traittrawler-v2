"""Deterministic validation hooks (universal + schema-driven Pass/Fail gates)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from traittrawler.bootstrap.ontology_loader import OntologyGraph
from traittrawler.core.types import (
    CandidateClaimInput,
    FieldState,
    GroundingMode,
    HookResult,
    HookSeverity,
    SignalType,
)
from traittrawler.grounding.ontology import OntologyGrounder

_GARBAGE_SPECIES_PATTERNS = re.compile(
    r"(open\s*access|creative\s*commons|table\s+\d+|figure\s+\d+)",
    re.I,
)


@dataclass
class ValidationContext:
    ontology: OntologyGraph | None = None
    slot_root_curies: dict[str, str] | None = None
    schema_json: dict[str, Any] | None = None


HookFn = Callable[[CandidateClaimInput, ValidationContext], HookResult]


def hook_quote_grounded(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: Every non-legacy claim must have >=1 deterministically grounded anchor."""
    if claim.signal_type == SignalType.LEGACY_CURATED:
        return HookResult.passed("hook_quote_grounded")
    if not claim.evidence_anchors:
        return HookResult.failed("hook_quote_grounded", "Claim has zero evidence anchors.", HookSeverity.HARD)
    valid_modes = {
        GroundingMode.STRICT_SUBSTRING,
        GroundingMode.NORMALIZED_SUBSTRING,
        GroundingMode.TOKEN_OVERLAP,
        GroundingMode.BBOX_OCR,
        GroundingMode.FIGURE_CROP,
    }
    if any(a.grounding_mode in valid_modes for a in claim.evidence_anchors):
        return HookResult.passed("hook_quote_grounded")
    return HookResult.failed(
        "hook_quote_grounded",
        "No evidence anchor passed deterministic grounding against the source PDF.",
        HookSeverity.HARD,
    )


def hook_citation_required(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: Prevents unattributed records (eliminates unlinked no-citation rows)."""
    if (claim.primary_doi or "").strip() or (claim.primary_citation or "").strip():
        return HookResult.passed("hook_citation_required")
    return HookResult.failed(
        "hook_citation_required",
        "Neither primary_doi nor primary_citation is populated.",
        HookSeverity.HARD,
    )


def hook_verbatim_name_preserved(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: printed_name must be non-empty and free of OCR/boilerplate sentence fragments."""
    name = (claim.taxon.printed_name or "").strip()
    if len(name) < 3:
        return HookResult.failed("hook_verbatim_name_preserved", "printed_name is empty or <3 chars.", HookSeverity.HARD)
    if len(name) > 120 or _GARBAGE_SPECIES_PATTERNS.search(name):
        return HookResult.failed(
            "hook_verbatim_name_preserved",
            f"printed_name looks like non-taxon text fragment: {name!r}",
            HookSeverity.HARD,
        )
    return HookResult.passed("hook_verbatim_name_preserved")


def hook_five_state_integrity(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: Reported slots must carry a value/CURIE; not_reported/not_applicable must not carry values."""
    for slot_name, tv in claim.trait_payload.items():
        has_content = tv.value is not None or tv.numeric_value is not None or tv.ontology_curie is not None
        if tv.state == FieldState.REPORTED and not has_content:
            return HookResult.failed(
                "hook_five_state_integrity",
                f"Slot {slot_name!r} has state=reported but no value, numeric_value, or ontology_curie.",
                HookSeverity.HARD,
            )
        if tv.state in {FieldState.NOT_REPORTED, FieldState.NOT_APPLICABLE} and has_content:
            return HookResult.failed(
                "hook_five_state_integrity",
                f"Slot {slot_name!r} has state={tv.state.value} but still carries a populated value.",
                HookSeverity.HARD,
            )
    return HookResult.passed("hook_five_state_integrity")


def hook_ontology_terms_valid(claim: CandidateClaimInput, ctx: ValidationContext) -> HookResult:
    """HARD: Every ontology_curie in trait_payload must exist & be non-obsolete in the pinned snapshot."""
    if ctx.ontology is None:
        return HookResult.passed("hook_ontology_terms_valid")
    grounder = OntologyGrounder(ctx.ontology)
    slot_roots = ctx.slot_root_curies or {}
    for slot_name, tv in claim.trait_payload.items():
        if not tv.ontology_curie:
            continue
        res = grounder.validate_curie(
            tv.ontology_curie,
            expected_root_curie=slot_roots.get(slot_name),
        )
        if not res.valid:
            return HookResult.failed("hook_ontology_terms_valid", res.reason, HookSeverity.HARD)
    return HookResult.passed("hook_ontology_terms_valid")


def hook_schema_constraints(claim: CandidateClaimInput, ctx: ValidationContext) -> HookResult:
    """GENERIC: Enforce slot-level numeric bounds and allowed CURIE enums defined by the project's own schema."""
    if not ctx.schema_json:
        return HookResult.passed("hook_schema_constraints")
    props = ctx.schema_json.get("properties") or {}
    for slot_name, tv in claim.trait_payload.items():
        if tv.state != FieldState.REPORTED:
            continue
        slot_schema = props.get(slot_name)
        if not isinstance(slot_schema, dict):
            continue
        slot_props = slot_schema.get("properties") or {}

        # Check permissible ontology CURIE enum if defined by this project's compiled ontology branch
        curie_spec = slot_props.get("ontology_curie") or {}
        allowed_curies = curie_spec.get("enum")
        if tv.ontology_curie and isinstance(allowed_curies, list) and allowed_curies:
            if tv.ontology_curie not in allowed_curies:
                return HookResult.failed(
                    "hook_schema_constraints",
                    f"Slot {slot_name!r} CURIE {tv.ontology_curie!r} is outside the schema's allowed ontology branch.",
                    HookSeverity.HARD,
                )

        # Check numeric bounds if defined by this project's schema (e.g., LinkML range or spreadsheet profile)
        num_spec = slot_props.get("numeric_value") or {}
        if tv.numeric_value is not None and isinstance(num_spec, dict):
            min_v = num_spec.get("minimum")
            max_v = num_spec.get("maximum")
            if min_v is not None and tv.numeric_value < float(min_v):
                return HookResult.failed(
                    "hook_schema_constraints",
                    f"Slot {slot_name!r} value {tv.numeric_value} is below schema minimum {min_v}.",
                    HookSeverity.SOFT,
                )
            if max_v is not None and tv.numeric_value > float(max_v):
                return HookResult.failed(
                    "hook_schema_constraints",
                    f"Slot {slot_name!r} value {tv.numeric_value} exceeds schema maximum {max_v}.",
                    HookSeverity.SOFT,
                )
    return HookResult.passed("hook_schema_constraints")


def hook_compilation_flag_consistency(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """SOFT: Flag secondary compilation rows so curators verify primary provenance before merging."""
    if claim.is_compilation or claim.signal_type == SignalType.COMPILATION:
        return HookResult.failed(
            "hook_compilation_flag_consistency",
            "Secondary compilation/review record — verify primary citation to prevent double-counting.",
            HookSeverity.SOFT,
        )
    return HookResult.passed("hook_compilation_flag_consistency")


def hook_karyotype_2n_hac_arithmetic(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """OPT-IN example plugin hook: verify 2n == 2 * HAC + n_sex_chr when a karyotype project enables it."""
    hac_tv = claim.trait_payload.get("haploid_autosome_count")
    dip_tv = claim.trait_payload.get("diploid_number_2n")
    scs_tv = claim.trait_payload.get("sex_chromosome_system") or claim.trait_payload.get("sex_chromosome_karyotype")

    if not (hac_tv and dip_tv and hac_tv.state == FieldState.REPORTED and dip_tv.state == FieldState.REPORTED):
        return HookResult.passed("hook_karyotype_2n_hac_arithmetic")
    if hac_tv.numeric_value is None or dip_tv.numeric_value is None:
        return HookResult.passed("hook_karyotype_2n_hac_arithmetic")

    hac = int(round(hac_tv.numeric_value))
    dip = int(round(dip_tv.numeric_value))
    scs_raw = str((scs_tv.value if scs_tv else "") or (scs_tv.ontology_label if scs_tv else "")).strip().upper()

    if scs_raw in {"XY", "ZW", "XYP", "NEOXY", "NEO-XY"}:
        expected = 2 * hac + 2
        if dip != expected:
            return HookResult.failed(
                "hook_karyotype_2n_hac_arithmetic",
                f"Arithmetic mismatch: 2n={dip} != 2*HAC({hac})+2={expected} for SCS={scs_raw}.",
                HookSeverity.SOFT,
            )
    elif scs_raw in {"X0", "XO", "Z0", "ZO", "WO"}:
        expected = 2 * hac + 1
        if dip != expected:
            return HookResult.failed(
                "hook_karyotype_2n_hac_arithmetic",
                f"Arithmetic mismatch: 2n={dip} != 2*HAC({hac})+1={expected} for SCS={scs_raw}.",
                HookSeverity.SOFT,
            )
    return HookResult.passed("hook_karyotype_2n_hac_arithmetic")


UNIVERSAL_HOOKS: list[HookFn] = [
    hook_quote_grounded,
    hook_citation_required,
    hook_verbatim_name_preserved,
    hook_five_state_integrity,
    hook_ontology_terms_valid,
    hook_schema_constraints,
    hook_compilation_flag_consistency,
]


class HookRunner:
    """Executes universal + schema-driven hooks (plus any opt-in project plugin hooks)."""

    def __init__(self, extra_hooks: list[HookFn] | None = None) -> None:
        self.hooks: list[HookFn] = list(UNIVERSAL_HOOKS) + list(extra_hooks or [])

    def run(self, claim: CandidateClaimInput, ctx: ValidationContext) -> list[HookResult]:
        results: list[HookResult] = []
        for fn in self.hooks:
            try:
                results.append(fn(claim, ctx))
            except Exception as exc:
                results.append(
                    HookResult.failed(
                        getattr(fn, "__name__", "unknown_hook"),
                        f"Hook crashed: {exc}",
                        HookSeverity.HARD,
                    )
                )
        return results

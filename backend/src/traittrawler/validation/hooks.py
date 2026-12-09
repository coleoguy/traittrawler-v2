"""Deterministic validation hooks (universal + trait-specific Pass/Fail gates)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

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
    r"(open\s*access|creative\s*commons|chromosome\s*number|karyotype\s*analysis|table\s+\d+|figure\s+\d+)",
    re.I,
)


@dataclass
class ValidationContext:
    ontology: OntologyGraph | None = None
    slot_root_curies: dict[str, str] | None = None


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
    """HARD: Prevents unattributed records (eliminates the v6 609-row no-citation leak)."""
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


def hook_karyotype_2n_hac_arithmetic(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """SOFT/HARD: Verify 2n == 2 * HAC + n_sex_chr when all three are reported (catches off-by-1 errors)."""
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

    # Standard expected sex chromosome count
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


def hook_chromosome_bounds(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD/SOFT: Ensure reported chromosome counts are biologically plausible positive integers."""
    dip_tv = claim.trait_payload.get("diploid_number_2n")
    if dip_tv and dip_tv.state == FieldState.REPORTED and dip_tv.numeric_value is not None:
        v = dip_tv.numeric_value
        if v < 2 or v > 1440:
            return HookResult.failed(
                "hook_chromosome_bounds",
                f"Implausible diploid number 2n={v} (expected 2..1440).",
                HookSeverity.HARD,
            )
        if abs(v - round(v)) > 1e-6:
            return HookResult.failed(
                "hook_chromosome_bounds",
                f"Non-integer diploid number 2n={v}.",
                HookSeverity.SOFT,
            )
    hac_tv = claim.trait_payload.get("haploid_autosome_count")
    if hac_tv and hac_tv.state == FieldState.REPORTED and hac_tv.numeric_value is not None:
        v = hac_tv.numeric_value
        if v < 1 or v > 720:
            return HookResult.failed(
                "hook_chromosome_bounds",
                f"Implausible haploid autosome count HAC={v} (expected 1..720).",
                HookSeverity.HARD,
            )
    return HookResult.passed("hook_chromosome_bounds")


def hook_sleep_duration_bounds(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: Sleep duration traits (h/day) must lie in [0, 24], and REM + NREM <= Total + 0.5."""
    sleep_slots = {
        k: tv
        for k, tv in claim.trait_payload.items()
        if tv.state == FieldState.REPORTED
        and tv.numeric_value is not None
        and "sleep" in k.lower()
        and ("hour" in k.lower() or (tv.unit or "").lower() in {"h", "h/day", "hours", "hr", "hrs"})
    }
    for k, tv in sleep_slots.items():
        val = float(tv.numeric_value or 0.0)
        if val < 0.0 or val > 24.0:
            return HookResult.failed(
                "hook_sleep_duration_bounds",
                f"Sleep slot {k!r}={val} h/day is outside physical bounds [0, 24].",
                HookSeverity.HARD,
            )
    tot = claim.trait_payload.get("total_sleep_hours_per_day")
    rem = claim.trait_payload.get("rem_sleep_hours_per_day")
    nrem = claim.trait_payload.get("nrem_sleep_hours_per_day")
    if (
        tot
        and rem
        and nrem
        and all(t.state == FieldState.REPORTED and t.numeric_value is not None for t in (tot, rem, nrem))
    ):
        if float(rem.numeric_value or 0.0) + float(nrem.numeric_value or 0.0) > float(tot.numeric_value or 0.0) + 0.5:
            return HookResult.failed(
                "hook_sleep_duration_bounds",
                f"REM ({rem.numeric_value}) + NREM ({nrem.numeric_value}) exceeds Total sleep ({tot.numeric_value}).",
                HookSeverity.SOFT,
            )
    return HookResult.passed("hook_sleep_duration_bounds")


def hook_selfing_rate_bounds(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """HARD: Selfing/outcrossing rates must be probabilities in [0, 1] and sum to ~1 if both reported."""
    self_tv = claim.trait_payload.get("selfing_rate")
    out_tv = claim.trait_payload.get("outcrossing_rate")
    for name, tv in (("selfing_rate", self_tv), ("outcrossing_rate", out_tv)):
        if tv and tv.state == FieldState.REPORTED and tv.numeric_value is not None:
            v = float(tv.numeric_value)
            if v < 0.0 or v > 1.0:
                return HookResult.failed(
                    "hook_selfing_rate_bounds",
                    f"{name}={v} is outside probability bounds [0.0, 1.0].",
                    HookSeverity.HARD,
                )
    if (
        self_tv
        and out_tv
        and self_tv.state == FieldState.REPORTED
        and out_tv.state == FieldState.REPORTED
        and self_tv.numeric_value is not None
        and out_tv.numeric_value is not None
    ):
        total = float(self_tv.numeric_value) + float(out_tv.numeric_value)
        if not (0.95 <= total <= 1.05):
            return HookResult.failed(
                "hook_selfing_rate_bounds",
                f"selfing_rate ({self_tv.numeric_value}) + outcrossing_rate ({out_tv.numeric_value}) = {total:.3f} != 1.0.",
                HookSeverity.SOFT,
            )
    return HookResult.passed("hook_selfing_rate_bounds")


def hook_compilation_flag_consistency(claim: CandidateClaimInput, _ctx: ValidationContext) -> HookResult:
    """SOFT: Flag secondary compilation rows so curators verify primary provenance before merging."""
    if claim.is_compilation or claim.signal_type == SignalType.COMPILATION:
        return HookResult.failed(
            "hook_compilation_flag_consistency",
            "Secondary compilation/review record — verify primary citation to prevent double-counting.",
            HookSeverity.SOFT,
        )
    return HookResult.passed("hook_compilation_flag_consistency")


UNIVERSAL_HOOKS: list[HookFn] = [
    hook_quote_grounded,
    hook_citation_required,
    hook_verbatim_name_preserved,
    hook_five_state_integrity,
    hook_ontology_terms_valid,
]

DEFAULT_DOMAIN_HOOKS: list[HookFn] = [
    hook_karyotype_2n_hac_arithmetic,
    hook_chromosome_bounds,
    hook_sleep_duration_bounds,
    hook_selfing_rate_bounds,
    hook_compilation_flag_consistency,
]


class HookRunner:
    """Executes universal + project-specific deterministic hooks on a candidate claim."""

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

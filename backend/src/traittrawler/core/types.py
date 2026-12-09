"""Core domain types, enums, and Pydantic schemas mirroring core_provenance.linkml.yaml."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class FieldState(str, Enum):
    REPORTED = "reported"
    NOT_REPORTED = "not_reported"
    UNRESOLVED = "unresolved"
    CONFLICTING = "conflicting"
    NOT_APPLICABLE = "not_applicable"


class SignalType(str, Enum):
    PRIMARY = "primary"
    COMPILATION = "compilation"
    FIGURE_EXTRACTED = "figure_extracted"
    LEGACY_CURATED = "legacy_curated"


class CurationStatus(str, Enum):
    MACHINE_DRAFT = "machine_draft"
    NEEDS_REVIEW = "needs_review"
    HUMAN_VERIFIED = "human_verified"
    HUMAN_EDITED = "human_edited"
    REJECTED = "rejected"
    CONFLICTING_LIT = "conflicting_lit"
    LEGACY_CURATED = "legacy_curated"


class DwCBasisOfRecord(str, Enum):
    MACHINE_OBSERVATION = "MachineObservation"
    HUMAN_OBSERVATION = "HumanObservation"
    PRESERVED_SPECIMEN = "PreservedSpecimen"
    LIVING_SPECIMEN = "LivingSpecimen"
    FOSSIL_SPECIMEN = "FossilSpecimen"
    MATERIAL_SAMPLE = "MaterialSample"


class DwCVerificationStatus(str, Enum):
    PREDICTED_BY_MACHINE = "PredictedByMachine"
    VALIDATED_BY_HUMAN = "ValidatedByHuman"
    UNVERIFIED = "Unverified"


class GroundingMode(str, Enum):
    STRICT_SUBSTRING = "strict_substring"
    NORMALIZED_SUBSTRING = "normalized_substring"
    TOKEN_OVERLAP = "token_overlap"
    BBOX_OCR = "bbox_ocr"
    FIGURE_CROP = "figure_crop"
    FAILED = "failed"
    LEGACY_UNVERIFIED = "legacy_unverified"


class SourceModality(str, Enum):
    TEXT = "text"
    TABLE = "table"
    IMAGE = "image"
    BOTH = "both"


class HookSeverity(str, Enum):
    HARD = "hard"
    SOFT = "soft"


class HookVerdict(str, Enum):
    PASS = "pass"
    FAIL = "fail"


class TraitValue(BaseModel):
    """Five-state wrapper for any extracted trait slot."""

    state: FieldState = FieldState.REPORTED
    value: Any | None = None
    numeric_value: float | None = None
    unit: str | None = None
    ontology_curie: str | None = None
    ontology_label: str | None = None
    qualifier: str | None = None


class EvidenceAnchorInput(BaseModel):
    """Hard evidence link to a content-addressed PDF page and quote/crop."""

    document_sha256: str
    page_number: int = Field(ge=1)
    verbatim_quote: str
    context_before_10w: str | None = None
    context_after_10w: str | None = None
    bbox_json: dict[str, Any] | list[Any] | None = None
    crop_blob_path: str | None = None
    source_modality: SourceModality = SourceModality.TEXT
    grounding_mode: GroundingMode = GroundingMode.FAILED
    grounding_score: float = Field(default=0.0, ge=0.0, le=1.0)


class TaxonIdentityInput(BaseModel):
    """Verbatim printed taxon string paired with pinned resolved IDs."""

    printed_name: str = Field(min_length=1)
    canonical_species: str | None = None
    subspecies: str | None = None
    taxon_rank: str | None = None
    ncbi_taxid: int | None = None
    gbif_usage_key: int | None = None
    otl_ott_id: int | None = None
    resolution_status: str = "unresolved"
    taxonomy_snapshot_id: str | None = None


class HookResult(BaseModel):
    hook: str
    verdict: HookVerdict
    severity: HookSeverity = HookSeverity.HARD
    reason: str = ""

    @classmethod
    def passed(cls, hook: str) -> HookResult:
        return cls(hook=hook, verdict=HookVerdict.PASS, severity=HookSeverity.HARD, reason="")

    @classmethod
    def failed(
        cls,
        hook: str,
        reason: str,
        severity: HookSeverity = HookSeverity.HARD,
    ) -> HookResult:
        return cls(hook=hook, verdict=HookVerdict.FAIL, severity=severity, reason=reason)


class CandidateClaimInput(BaseModel):
    """Validated input bundle submitted to SingleWriter for commit."""

    project_id: str
    taxon: TaxonIdentityInput
    trait_payload: dict[str, TraitValue]
    evidence_anchors: list[EvidenceAnchorInput] = Field(default_factory=list)
    signal_type: SignalType = SignalType.PRIMARY
    is_compilation: bool = False
    primary_doi: str | None = None
    primary_citation: str | None = None
    recorded_by: str = "TraitTrawler/2.0"
    calibrated_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_tier: str | None = None
    notes: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

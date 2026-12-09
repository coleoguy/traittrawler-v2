"""Single Schema-Enforced Writer — the only transactional writer to canonical records."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from traittrawler.core.models import (
    AuditEvent,
    CanonicalRecord,
    CurationReview,
    Document,
    EvidenceAnchor,
    RawClaim,
    ValidationResult,
)
from traittrawler.core.types import (
    CandidateClaimInput,
    CurationStatus,
    DwCBasisOfRecord,
    DwCVerificationStatus,
    HookResult,
    HookSeverity,
    HookVerdict,
    SignalType,
    TraitValue,
)


class WritePolicyError(ValueError):
    """Raised when a write violates TraitTrawler's zero-trust evidence or epistemic invariants."""


@dataclass(frozen=True)
class CommitOutcome:
    record_id: str
    curation_status: CurationStatus
    hard_failures: list[HookResult]
    soft_warnings: list[HookResult]
    audit_seq: int


class SingleWriter:
    """Enforces epistemic separation, evidence invariants, and append-only audit logging."""

    @staticmethod
    def _append_audit(
        session: Session,
        *,
        project_id: str,
        event_type: str,
        actor: str,
        entity_type: str,
        entity_id: str,
        payload: dict[str, Any],
    ) -> AuditEvent:
        last_event = session.execute(
            select(AuditEvent).order_by(desc(AuditEvent.seq)).limit(1)
        ).scalar_one_or_none()
        prev_hash = last_event.event_hash if last_event else "0" * 64

        canonical_body = json.dumps(
            {
                "project_id": project_id,
                "event_type": event_type,
                "actor": actor,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "payload": payload,
                "prev_hash": prev_hash,
            },
            sort_keys=True,
            default=str,
        )
        event_hash = hashlib.sha256(canonical_body.encode("utf-8")).hexdigest()

        ev = AuditEvent(
            project_id=project_id,
            event_type=event_type,
            actor=actor,
            entity_type=entity_type,
            entity_id=entity_id,
            payload_json=payload,
            prev_hash=prev_hash,
            event_hash=event_hash,
        )
        session.add(ev)
        session.flush()
        return ev

    def commit_machine_claim(
        self,
        session: Session,
        claim: CandidateClaimInput,
        hook_results: list[HookResult],
        *,
        force_review_on_soft_fail: bool = True,
        raw_claims: list[dict[str, Any]] | None = None,
    ) -> CommitOutcome:
        """Commit an AI-extracted claim under the strict MachineObservation / PredictedByMachine wall."""
        if claim.signal_type == SignalType.LEGACY_CURATED:
            raise WritePolicyError("Use commit_legacy_record() for legacy spreadsheet rows.")

        if not claim.evidence_anchors:
            raise WritePolicyError(
                "Zero-Trust Evidence Invariant violated: machine claims require >=1 EvidenceAnchor."
            )

        # Verify every referenced document exists in the database
        for anchor in claim.evidence_anchors:
            doc = session.get(Document, anchor.document_sha256)
            if doc is None:
                raise WritePolicyError(
                    f"Referenced document sha256={anchor.document_sha256} does not exist in documents."
                )

        hard_fails = [
            r for r in hook_results if r.verdict == HookVerdict.FAIL and r.severity == HookSeverity.HARD
        ]
        soft_fails = [
            r for r in hook_results if r.verdict == HookVerdict.FAIL and r.severity == HookSeverity.SOFT
        ]

        if hard_fails:
            status = CurationStatus.REJECTED
        elif soft_fails and force_review_on_soft_fail:
            status = CurationStatus.NEEDS_REVIEW
        elif claim.signal_type == SignalType.FIGURE_EXTRACTED:
            status = CurationStatus.NEEDS_REVIEW
        else:
            status = CurationStatus.MACHINE_DRAFT

        payload_dict = {k: v.model_dump(mode="json") for k, v in claim.trait_payload.items()}
        derived_from = claim.primary_doi or claim.evidence_anchors[0].document_sha256

        record = CanonicalRecord(
            project_id=claim.project_id,
            printed_name=claim.taxon.printed_name,
            canonical_species=claim.taxon.canonical_species,
            subspecies=claim.taxon.subspecies,
            taxon_rank=claim.taxon.taxon_rank,
            ncbi_taxid=claim.taxon.ncbi_taxid,
            gbif_usage_key=claim.taxon.gbif_usage_key,
            otl_ott_id=claim.taxon.otl_ott_id,
            taxon_resolution_status=claim.taxon.resolution_status,
            taxonomy_snapshot_id=claim.taxon.taxonomy_snapshot_id,
            trait_payload=payload_dict,
            signal_type=claim.signal_type.value,
            curation_status=status.value,
            is_compilation=claim.is_compilation,
            primary_doi=claim.primary_doi,
            primary_citation=claim.primary_citation,
            calibrated_confidence=claim.calibrated_confidence,
            confidence_tier=claim.confidence_tier,
            dwc_basis_of_record=DwCBasisOfRecord.MACHINE_OBSERVATION.value,
            dwc_verification_status=DwCVerificationStatus.PREDICTED_BY_MACHINE.value,
            dwc_recorded_by=claim.recorded_by,
            pav_curated_by=None,
            prov_was_derived_from=derived_from,
            notes=claim.notes,
        )
        session.add(record)
        session.flush()

        for anchor in claim.evidence_anchors:
            session.add(
                EvidenceAnchor(
                    record_id=record.id,
                    document_sha256=anchor.document_sha256,
                    page_number=anchor.page_number,
                    verbatim_quote=anchor.verbatim_quote,
                    context_before_10w=anchor.context_before_10w,
                    context_after_10w=anchor.context_after_10w,
                    bbox_json=anchor.bbox_json,
                    crop_blob_path=anchor.crop_blob_path,
                    source_modality=anchor.source_modality.value,
                    grounding_mode=anchor.grounding_mode.value,
                    grounding_score=anchor.grounding_score,
                )
            )

        for hr in hook_results:
            session.add(
                ValidationResult(
                    record_id=record.id,
                    hook_name=hr.hook,
                    severity=hr.severity.value,
                    verdict=hr.verdict.value,
                    reason=hr.reason,
                )
            )

        for rc in raw_claims or []:
            session.add(
                RawClaim(
                    record_id=record.id,
                    extractor_role=str(rc.get("extractor_role", "extractor_a")),
                    model_id=str(rc.get("model_id", "")),
                    printed_name=str(rc.get("printed_name", claim.taxon.printed_name)),
                    page_number=int(rc.get("page_number", 1)),
                    verbatim_quote=str(rc.get("verbatim_quote", "")),
                    trait_payload=dict(rc.get("trait_payload") or {}),
                    raw_confidence=rc.get("raw_confidence"),
                )
            )

        ev = self._append_audit(
            session,
            project_id=claim.project_id,
            event_type="commit_machine_claim",
            actor=claim.recorded_by,
            entity_type="canonical_record",
            entity_id=record.id,
            payload={
                "printed_name": claim.taxon.printed_name,
                "curation_status": status.value,
                "hard_failures": [h.hook for h in hard_fails],
                "soft_warnings": [s.hook for s in soft_fails],
                "anchors": [a.document_sha256 for a in claim.evidence_anchors],
            },
        )
        return CommitOutcome(
            record_id=record.id,
            curation_status=status,
            hard_failures=hard_fails,
            soft_warnings=soft_fails,
            audit_seq=ev.seq,
        )

    def commit_legacy_record(
        self,
        session: Session,
        claim: CandidateClaimInput,
        *,
        source_spreadsheet: str,
    ) -> CommitOutcome:
        """Import a row from an existing lab spreadsheet strictly segregated as legacy_curated."""
        payload_dict = {k: v.model_dump(mode="json") for k, v in claim.trait_payload.items()}
        record = CanonicalRecord(
            project_id=claim.project_id,
            printed_name=claim.taxon.printed_name,
            canonical_species=claim.taxon.canonical_species,
            subspecies=claim.taxon.subspecies,
            taxon_rank=claim.taxon.taxon_rank,
            ncbi_taxid=claim.taxon.ncbi_taxid,
            gbif_usage_key=claim.taxon.gbif_usage_key,
            otl_ott_id=claim.taxon.otl_ott_id,
            taxon_resolution_status=claim.taxon.resolution_status,
            taxonomy_snapshot_id=claim.taxon.taxonomy_snapshot_id,
            trait_payload=payload_dict,
            signal_type=SignalType.LEGACY_CURATED.value,
            curation_status=CurationStatus.LEGACY_CURATED.value,
            is_compilation=claim.is_compilation,
            primary_doi=claim.primary_doi,
            primary_citation=claim.primary_citation,
            dwc_basis_of_record=DwCBasisOfRecord.HUMAN_OBSERVATION.value,
            dwc_verification_status=DwCVerificationStatus.UNVERIFIED.value,
            dwc_recorded_by=f"legacy_import:{source_spreadsheet}",
            pav_curated_by=None,
            prov_was_derived_from=claim.primary_doi or f"spreadsheet:{source_spreadsheet}",
            notes=claim.notes,
        )
        session.add(record)
        session.flush()

        ev = self._append_audit(
            session,
            project_id=claim.project_id,
            event_type="commit_legacy_record",
            actor=f"legacy_import:{source_spreadsheet}",
            entity_type="canonical_record",
            entity_id=record.id,
            payload={"printed_name": claim.taxon.printed_name, "source": source_spreadsheet},
        )
        return CommitOutcome(
            record_id=record.id,
            curation_status=CurationStatus.LEGACY_CURATED,
            hard_failures=[],
            soft_warnings=[],
            audit_seq=ev.seq,
        )

    def apply_human_review(
        self,
        session: Session,
        *,
        record_id: str,
        reviewer_orcid: str,
        action: str,
        updated_payload: dict[str, TraitValue] | None = None,
        rationale: str = "",
        rulebook_feedback: str | None = None,
    ) -> CanonicalRecord:
        """Promote, edit, mark conflicting, or reject a record with ORCID attribution."""
        if not reviewer_orcid.strip():
            raise WritePolicyError("Human curation requires a non-empty reviewer_orcid.")

        record = session.get(CanonicalRecord, record_id)
        if record is None:
            raise WritePolicyError(f"CanonicalRecord {record_id} not found.")

        action_map = {
            "confirm": CurationStatus.HUMAN_VERIFIED,
            "edit": CurationStatus.HUMAN_EDITED,
            "reject": CurationStatus.REJECTED,
            "conflict": CurationStatus.CONFLICTING_LIT,
        }
        if action not in action_map:
            raise WritePolicyError(f"Unsupported review action: {action!r}")

        prev_payload = dict(record.trait_payload)
        new_payload = (
            {k: v.model_dump(mode="json") for k, v in updated_payload.items()}
            if updated_payload is not None
            else prev_payload
        )

        record.trait_payload = new_payload
        record.curation_status = action_map[action].value
        record.dwc_basis_of_record = DwCBasisOfRecord.HUMAN_OBSERVATION.value
        record.dwc_verification_status = DwCVerificationStatus.VALIDATED_BY_HUMAN.value
        record.pav_curated_by = reviewer_orcid.strip()

        session.add(
            CurationReview(
                record_id=record.id,
                reviewer_orcid=reviewer_orcid.strip(),
                action=action,
                previous_payload=prev_payload,
                new_payload=new_payload,
                rationale=rationale,
                rulebook_feedback=rulebook_feedback,
            )
        )
        self._append_audit(
            session,
            project_id=record.project_id,
            event_type=f"human_review:{action}",
            actor=reviewer_orcid.strip(),
            entity_type="canonical_record",
            entity_id=record.id,
            payload={"rationale": rationale, "rulebook_feedback": rulebook_feedback},
        )
        session.flush()
        return record

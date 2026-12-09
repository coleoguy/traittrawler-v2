"""Normalized SQLAlchemy 2.0 ORM models for TraitTrawler 2.0."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from traittrawler.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _uuid() -> str:
    return str(uuid.uuid4())


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    trait_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    clade_scope: Mapped[str] = mapped_column(String(255), default="Eukaryota", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    ontology_snapshots: Mapped[list[OntologySnapshot]] = relationship(back_populates="project")
    schema_versions: Mapped[list[SchemaVersion]] = relationship(back_populates="project")
    rulebook_versions: Mapped[list[RulebookVersion]] = relationship(back_populates="project")
    records: Mapped[list[CanonicalRecord]] = relationship(back_populates="project")


class OntologySnapshot(Base):
    __tablename__ = "ontology_snapshots"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    ontology_id: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_uri: Mapped[str] = mapped_column(Text, nullable=False)
    source_format: Mapped[str] = mapped_column(String(40), nullable=False)  # ols4, obo, owl, tsv, json
    version_label: Mapped[str] = mapped_column(String(120), default="unversioned", nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    class_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    property_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    classes_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    hygiene_audit_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    pinned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    project: Mapped[Project] = relationship(back_populates="ontology_snapshots")


class SchemaVersion(Base):
    __tablename__ = "schema_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    ontology_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("ontology_snapshots.id"), nullable=True
    )
    linkml_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    json_schema: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    project: Mapped[Project] = relationship(back_populates="schema_versions")


class RulebookVersion(Base):
    __tablename__ = "rulebook_versions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(40), nullable=False)
    markdown_body: Mapped[str] = mapped_column(Text, nullable=False)
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    gate_status: Mapped[str] = mapped_column(String(40), default="draft", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    project: Mapped[Project] = relationship(back_populates="rulebook_versions")


class Document(Base):
    __tablename__ = "documents"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    blob_relpath: Mapped[str] = mapped_column(String(512), nullable=False)
    page_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    doi: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    expected_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    extracted_title: Mapped[str | None] = mapped_column(Text, nullable=True)
    mismatch_status: Mapped[str] = mapped_column(String(40), default="unchecked", nullable=False)
    mismatch_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    ocr_required: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    pages: Mapped[list[DocumentPage]] = relationship(
        back_populates="document", cascade="all, delete-orphan"
    )


class DocumentPage(Base):
    __tablename__ = "document_pages"
    __table_args__ = (UniqueConstraint("document_sha256", "page_number", name="uq_doc_page"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    document_sha256: Mapped[str] = mapped_column(
        ForeignKey("documents.sha256"), nullable=False, index=True
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    clean_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ocr_applied: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    blocks_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    tables_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    figures_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)

    document: Mapped[Document] = relationship(back_populates="pages")


class ExtractionRun(Base):
    __tablename__ = "extraction_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    document_sha256: Mapped[str] = mapped_column(
        ForeignKey("documents.sha256"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(40), nullable=False)  # extractor_a, extractor_b, adjudicator
    provider_mode: Mapped[str] = mapped_column(String(40), nullable=False)  # local_mlx, cli_bridge, cloud_api
    model_id: Mapped[str] = mapped_column(String(120), nullable=False)
    rulebook_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("rulebook_versions.id"), nullable=True
    )
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="completed", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class CanonicalRecord(Base):
    __tablename__ = "canonical_records"
    __table_args__ = (
        Index("ix_records_project_status", "project_id", "curation_status"),
        Index("ix_records_ncbi_taxid", "ncbi_taxid"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)

    # Taxon identity — verbatim printed string ALWAYS preserved
    printed_name: Mapped[str] = mapped_column(String(255), nullable=False)
    canonical_species: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    subspecies: Mapped[str | None] = mapped_column(String(120), nullable=True)
    taxon_rank: Mapped[str | None] = mapped_column(String(60), nullable=True)
    ncbi_taxid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gbif_usage_key: Mapped[int | None] = mapped_column(Integer, nullable=True)
    otl_ott_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    taxon_resolution_status: Mapped[str] = mapped_column(
        String(40), default="unresolved", nullable=False
    )
    taxonomy_snapshot_id: Mapped[str | None] = mapped_column(String(80), nullable=True)

    # LinkML-validated 5-state trait payload
    trait_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    # Provenance & Epistemic Wall
    signal_type: Mapped[str] = mapped_column(String(40), nullable=False)
    curation_status: Mapped[str] = mapped_column(String(40), nullable=False)
    is_compilation: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    primary_doi: Mapped[str | None] = mapped_column(String(255), nullable=True)
    primary_citation: Mapped[str | None] = mapped_column(Text, nullable=True)

    calibrated_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    confidence_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Darwin Core / PAV / PROV-O
    dwc_basis_of_record: Mapped[str] = mapped_column(String(60), nullable=False)
    dwc_verification_status: Mapped[str] = mapped_column(String(60), nullable=False)
    dwc_recorded_by: Mapped[str] = mapped_column(String(120), nullable=False)
    pav_curated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prov_was_derived_from: Mapped[str] = mapped_column(String(255), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    project: Mapped[Project] = relationship(back_populates="records")
    evidence_anchors: Mapped[list[EvidenceAnchor]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )
    validation_results: Mapped[list[ValidationResult]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )
    reviews: Mapped[list[CurationReview]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )
    raw_claims: Mapped[list[RawClaim]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )


class RawClaim(Base):
    """Preserves independent Extractor A and Extractor B raw captures for side-by-side human diffing."""

    __tablename__ = "raw_claims"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    record_id: Mapped[str] = mapped_column(
        ForeignKey("canonical_records.id"), nullable=False, index=True
    )
    extractor_role: Mapped[str] = mapped_column(String(40), nullable=False)  # extractor_a, extractor_b, figure_vision
    model_id: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    printed_name: Mapped[str] = mapped_column(String(255), nullable=False)
    page_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    verbatim_quote: Mapped[str] = mapped_column(Text, default="", nullable=False)
    trait_payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    raw_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    record: Mapped[CanonicalRecord] = relationship(back_populates="raw_claims")


class PipelineJob(Base):
    """Persistent SQLite-backed background job queue supporting Pause, Resume, Retry, and SSE progress."""

    __tablename__ = "pipeline_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(
        String(40), nullable=False
    )  # batch_extract, batch_ocr, resolve_taxonomy
    status: Mapped[str] = mapped_column(
        String(32), default="queued", nullable=False
    )  # queued, running, paused, completed, failed, cancelled
    document_shas: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    options_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    total_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completed_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    records_committed: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    current_item: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    log_lines: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )


class EvidenceAnchor(Base):
    __tablename__ = "evidence_anchors"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    record_id: Mapped[str] = mapped_column(
        ForeignKey("canonical_records.id"), nullable=False, index=True
    )
    document_sha256: Mapped[str] = mapped_column(
        ForeignKey("documents.sha256"), nullable=False, index=True
    )
    page_number: Mapped[int] = mapped_column(Integer, nullable=False)
    verbatim_quote: Mapped[str] = mapped_column(Text, nullable=False)
    context_before_10w: Mapped[str | None] = mapped_column(Text, nullable=True)
    context_after_10w: Mapped[str | None] = mapped_column(Text, nullable=True)
    bbox_json: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSON, nullable=True)
    crop_blob_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source_modality: Mapped[str] = mapped_column(String(32), default="text", nullable=False)
    grounding_mode: Mapped[str] = mapped_column(String(40), nullable=False)
    grounding_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)

    record: Mapped[CanonicalRecord] = relationship(back_populates="evidence_anchors")


class ValidationResult(Base):
    __tablename__ = "validation_results"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    record_id: Mapped[str] = mapped_column(
        ForeignKey("canonical_records.id"), nullable=False, index=True
    )
    hook_name: Mapped[str] = mapped_column(String(120), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)  # hard, soft
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)  # pass, fail
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    record: Mapped[CanonicalRecord] = relationship(back_populates="validation_results")


class CurationReview(Base):
    __tablename__ = "curation_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    record_id: Mapped[str] = mapped_column(
        ForeignKey("canonical_records.id"), nullable=False, index=True
    )
    reviewer_orcid: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)  # confirm, edit, reject, conflict
    previous_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    new_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, default="", nullable=False)
    rulebook_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    record: Mapped[CanonicalRecord] = relationship(back_populates="reviews")


class OntologyProposal(Base):
    __tablename__ = "ontology_proposals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), nullable=False, index=True)
    ontology_snapshot_id: Mapped[str | None] = mapped_column(
        ForeignKey("ontology_snapshots.id"), nullable=True
    )
    proposal_type: Mapped[str] = mapped_column(
        String(40), nullable=False
    )  # missing_term, synonym, polysemy, hygiene_fix
    target_curie: Mapped[str | None] = mapped_column(String(80), nullable=True)
    proposed_label: Mapped[str] = mapped_column(String(255), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    supporting_doi: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proposed_by: Mapped[str] = mapped_column(String(120), default="system", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="open", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)


class AuditEvent(Base):
    """Append-only hash-chained audit ledger inside the database."""

    __tablename__ = "audit_events"

    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    event_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

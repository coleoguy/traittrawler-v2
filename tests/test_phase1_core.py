"""Phase 1 end-to-end verification tests for TraitTrawler 2.0 core engine."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
import yaml
from sqlalchemy import select
from traittrawler.bootstrap.legacy_importer import import_legacy_spreadsheet
from traittrawler.bootstrap.ontology_compiler import compile_linkml_from_ontology
from traittrawler.bootstrap.ontology_loader import (
    audit_ontology_hygiene,
    load_obo_file,
    load_ontology,
    resolve_ols4_api_base,
)
from traittrawler.bootstrap.spreadsheet_profiler import profile_spreadsheet
from traittrawler.core.blobs import BlobStore
from traittrawler.core.db import Database
from traittrawler.core.models import (
    AuditEvent,
    CanonicalRecord,
    CurationReview,
    DocumentPage,
    Project,
)
from traittrawler.core.types import (
    CandidateClaimInput,
    CurationStatus,
    DwCBasisOfRecord,
    DwCVerificationStatus,
    EvidenceAnchorInput,
    FieldState,
    GroundingMode,
    HookVerdict,
    SignalType,
    SourceModality,
    TraitValue,
)
from traittrawler.core.writer import SingleWriter, WritePolicyError
from traittrawler.grounding.quote_anchor import verify_quote_against_page
from traittrawler.grounding.taxonomy import TaxonomyResolver
from traittrawler.ingest.pdf_parser import ingest_pdf_into_db, sanitize_pdf_text
from traittrawler.providers.base import (
    BudgetExceededError,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    PipelineRole,
    ProviderMode,
    ProviderStatus,
    QuotaExceededError,
)
from traittrawler.providers.local_mlx import detect_local_hardware
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.hooks import (
    HookRunner,
    ValidationContext,
    hook_karyotype_2n_hac_arithmetic,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOSO_SNAPSHOT_DIR = REPO_ROOT / "snapshots" / "toso-2026-05-18"


def _make_pdf(path: Path, pages: list[str], *, title: str = "") -> Path:
    doc = pymupdf.open()
    if title:
        doc.set_metadata({"title": title})
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()
    return path


def test_toso_snapshot_load_hygiene_and_linkml_compile() -> None:
    graph = load_ontology(TOSO_SNAPSHOT_DIR)
    assert graph.ontology_id == "toso"
    assert len(graph.terms) == 121

    api_base, oid = resolve_ols4_api_base("https://toso.tol.sanger.ac.uk/ontologies/toso")
    assert api_base == "https://toso-api.tol.sanger.ac.uk/api/v2"
    assert oid == "toso"

    hygiene = audit_ontology_hygiene(graph)
    assert hygiene.total_classes == 121
    assert hygiene.with_definitions == 23
    assert hygiene.duplicate_label_count == 2  # Karyotype + ploidy
    codes = {i.code for i in hygiene.issues}
    assert {"duplicate_label", "missing_label", "label_punctuation", "namespace_mismatch"} <= codes

    compiled = compile_linkml_from_ontology(graph, project_slug="tree_of_sex_pilot")
    parsed_yaml = yaml.safe_load(compiled.linkml_yaml)
    assert "core_provenance" in parsed_yaml["imports"]
    assert "TreeOfSexPilotRecord" in parsed_yaml["classes"]

    # Ensure Karyotype slot chose TOSO:0000099 (24 descendants) over empty TOSO:0000082
    karyo_slot = next(s for s in compiled.slots if s.slot_name == "karyotype")
    assert karyo_slot.root_curie == "TOSO:0000099"
    assert "TOSO:0000103" in karyo_slot.permissible_curies  # XY
    assert "TOSO:0000104" in karyo_slot.permissible_curies  # XO
    assert "Rulebook v1.0" in compiled.rulebook_markdown


def test_obo_loader_parses_standard_obo(tmp_path: Path) -> None:
    obo = tmp_path / "mini.obo"
    obo.write_text(
        "format-version: 1.2\nontology: mini\n\n"
        "[Term]\nid: MINI:0001\nname: Sex system\ndef: \"Top term\" []\n\n"
        "[Term]\nid: MINI:0002\nname: Dioecy\nis_a: MINI:0001 ! Sex system\n"
        "synonym: \"gonochorism\" EXACT []\n",
        encoding="utf-8",
    )
    g = load_obo_file(obo)
    assert len(g.terms) == 2
    assert g.children_of("MINI:0001")[0].curie == "MINI:0002"
    assert g.terms["MINI:0002"].synonyms == ["gonochorism"]


def test_spreadsheet_profiler_and_legacy_import(tmp_path: Path) -> None:
    graph = load_ontology(TOSO_SNAPSHOT_DIR)
    csv_path = tmp_path / "beetle_legacy.csv"
    csv_path.write_text(
        "family,species,haploid_autosome_count,diploid_number_2n,sex_chromosome_system,citation,doi\n"
        "Tenebrionidae,Tribolium castaneum,9,20,XY,Smith 1952,10.1000/test1\n"
        "Carabidae,Bembidion lampros,11,24,X0,Serrano 1975,\n"
        "Scarabaeidae,Goliathus goliathus,9,20,Xyp,Dutrillaux 2016,10.3897/compcytogen.v10i2.8003\n"
        "Curculionidae,Otiorhynchus morio,10,22,weird_unmapped,,\n",
        encoding="utf-8",
    )

    prof = profile_spreadsheet(csv_path, ontology=graph)
    assert prof.detected_taxon_column == "species"
    assert prof.row_count == 4

    scs_col = next(c for c in prof.columns if c.name == "sex_chromosome_system")
    mapping_by_val = {m.raw_value: m for m in scs_col.value_mappings}
    assert "TOSO:0000103" in mapping_by_val["XY"].matched_curies
    assert "TOSO:0000104" in mapping_by_val["X0"].matched_curies
    assert mapping_by_val["weird_unmapped"].status == "unmapped"

    db = Database.from_sqlite_path(tmp_path / "tt.sqlite")
    db.init_schema()
    with db.session() as sess:
        proj = Project(slug="coleo", name="Coleoptera Pilot")
        sess.add(proj)
        sess.flush()

        summary = import_legacy_spreadsheet(
            sess,
            project_id=proj.id,
            spreadsheet_path=csv_path,
            taxon_column="species",
            trait_columns=["haploid_autosome_count", "diploid_number_2n", "sex_chromosome_system"],
            citation_column="citation",
            doi_column="doi",
            ontology=graph,
        )
        assert summary.rows_imported == 4
        assert summary.rows_missing_citation == 1
        assert summary.mapped_curie_cells >= 3

        rows = sess.execute(select(CanonicalRecord)).scalars().all()
        assert len(rows) == 4
        assert all(r.curation_status == CurationStatus.LEGACY_CURATED.value for r in rows)
        assert all(r.dwc_verification_status == DwCVerificationStatus.UNVERIFIED.value for r in rows)


def test_pdf_ingest_mismatch_quote_grounding_hooks_and_single_writer(tmp_path: Path) -> None:
    graph = load_ontology(TOSO_SNAPSHOT_DIR)
    blobs = BlobStore(tmp_path / "blobs")
    db = Database.from_sqlite_path(tmp_path / "tt.sqlite")
    db.init_schema()

    good_pdf = _make_pdf(
        tmp_path / "bracewell_2024.pdf",
        [
            "Sex and neo-sex chromosome evolution in beetles\nDOI: 10.1371/journal.pgen.1011477\n"
            "Here we report chromosome counts for Tribolium castaneum with 2n = 20 and XYp sex determination "
            "(9 haploid autosomes plus Xyp) in males."
        ],
        title="Sex and neo-sex chromosome evolution in beetles",
    )
    wrong_pdf = _make_pdf(
        tmp_path / "mislabeled.pdf",
        ["Quantum thermodynamics of superconducting circuits at millikelvin temperatures."],
    )
    blank_pdf = _make_pdf(tmp_path / "scanned.pdf", [""])

    assert sanitize_pdf_text("chromo-\nsome \ufb01gure\x00 \u201ctest\u201d") == 'chromosome figure "test"'

    with db.session() as sess:
        proj = Project(slug="tos_pilot", name="Tree of Sex Pilot")
        sess.add(proj)
        sess.flush()

        doc_ok = ingest_pdf_into_db(
            sess,
            blob_store=blobs,
            project_id=proj.id,
            pdf_path=good_pdf,
            expected_doi="10.1371/journal.pgen.1011477",
            expected_title="Sex and neo-sex chromosome evolution in beetles",
        )
        assert doc_ok.mismatch_status == "matched"
        assert doc_ok.ocr_required is False

        doc_bad = ingest_pdf_into_db(
            sess,
            blob_store=blobs,
            project_id=proj.id,
            pdf_path=wrong_pdf,
            expected_title="Sleep architecture in wild Arabian oryx",
        )
        assert doc_bad.mismatch_status == "mismatch"

        doc_ocr = ingest_pdf_into_db(
            sess,
            blob_store=blobs,
            project_id=proj.id,
            pdf_path=blank_pdf,
        )
        assert doc_ocr.ocr_required is True

        # Ground a verbatim quote against page 1
        page1 = sess.execute(
            select(DocumentPage).where(
                DocumentPage.document_sha256 == doc_ok.sha256, DocumentPage.page_number == 1
            )
        ).scalar_one()

        quote = "Tribolium castaneum with 2n = 20 and XYp sex determination"
        g_ok = verify_quote_against_page(quote, page1.clean_text, page_blocks=page1.blocks_json)
        assert g_ok.mode == GroundingMode.STRICT_SUBSTRING
        assert g_ok.score == 1.0
        assert g_ok.matched_bboxes is not None

        g_fake = verify_quote_against_page("Drosophila melanogaster sleeps 18 hours daily", page1.clean_text)
        assert g_fake.mode == GroundingMode.FAILED

        # Pinned taxonomy preserves verbatim printed_name and subspecies
        tax = TaxonomyResolver(offline=True)
        tax.register_pinned_entry(
            "Tribolium castaneum",
            canonical_species="Tribolium castaneum",
            ncbi_taxid=7070,
            gbif_usage_key=1046981,
        )
        taxon_id = tax.resolve("Tribolium castaneum")
        assert taxon_id.printed_name == "Tribolium castaneum"
        assert taxon_id.ncbi_taxid == 7070

        subsp_id = tax.resolve("Miniopterus orianae oceanensis")
        assert subsp_id.printed_name == "Miniopterus orianae oceanensis"
        assert subsp_id.subspecies == "oceanensis"

        # SingleWriter + HookRunner verification
        runner = HookRunner(extra_hooks=[hook_karyotype_2n_hac_arithmetic])
        ctx = ValidationContext(ontology=graph)
        writer = SingleWriter()

        # 1. Zero-Trust invariant: missing EvidenceAnchor raises WritePolicyError
        no_anchor_claim = CandidateClaimInput(
            project_id=proj.id,
            taxon=taxon_id,
            trait_payload={"haploid_autosome_count": TraitValue(state=FieldState.REPORTED, numeric_value=9)},
            primary_doi="10.1371/journal.pgen.1011477",
        )
        with pytest.raises(WritePolicyError):
            writer.commit_machine_claim(sess, no_anchor_claim, [])

        # 2. Valid grounded claim -> MACHINE_DRAFT + PredictedByMachine
        good_claim = CandidateClaimInput(
            project_id=proj.id,
            taxon=taxon_id,
            trait_payload={
                "haploid_autosome_count": TraitValue(state=FieldState.REPORTED, numeric_value=9),
                "diploid_number_2n": TraitValue(state=FieldState.REPORTED, numeric_value=20),
                "sex_chromosome_system": TraitValue(
                    state=FieldState.REPORTED,
                    value="Xyp",
                    ontology_curie="TOSO:0000103",
                    ontology_label="XY",
                ),
                "b_chromosomes": TraitValue(state=FieldState.NOT_REPORTED),
            },
            evidence_anchors=[
                EvidenceAnchorInput(
                    document_sha256=doc_ok.sha256,
                    page_number=1,
                    verbatim_quote=quote,
                    context_before_10w=g_ok.context_before_10w,
                    context_after_10w=g_ok.context_after_10w,
                    bbox_json=g_ok.matched_bboxes,
                    source_modality=SourceModality.TEXT,
                    grounding_mode=g_ok.mode,
                    grounding_score=g_ok.score,
                )
            ],
            signal_type=SignalType.PRIMARY,
            primary_doi="10.1371/journal.pgen.1011477",
        )
        hr_good = runner.run(good_claim, ctx)
        assert all(r.verdict == HookVerdict.PASS for r in hr_good)
        out_good = writer.commit_machine_claim(sess, good_claim, hr_good)
        assert out_good.curation_status == CurationStatus.MACHINE_DRAFT

        # 3. Off-by-1 karyotype arithmetic -> SOFT fail -> NEEDS_REVIEW
        off_by_one = good_claim.model_copy(
            update={
                "trait_payload": {
                    **good_claim.trait_payload,
                    "haploid_autosome_count": TraitValue(state=FieldState.REPORTED, numeric_value=10),
                }
            }
        )
        hr_soft = runner.run(off_by_one, ctx)
        out_soft = writer.commit_machine_claim(sess, off_by_one, hr_soft)
        assert out_soft.curation_status == CurationStatus.NEEDS_REVIEW
        assert any(w.hook == "hook_karyotype_2n_hac_arithmetic" for w in out_soft.soft_warnings)

        # 4. Hallucinated CURIE -> HARD fail -> REJECTED
        bad_curie = good_claim.model_copy(
            update={
                "trait_payload": {
                    **good_claim.trait_payload,
                    "sex_chromosome_system": TraitValue(
                        state=FieldState.REPORTED,
                        value="XY",
                        ontology_curie="TOSO:9999999",
                    ),
                }
            }
        )
        hr_hard = runner.run(bad_curie, ctx)
        out_hard = writer.commit_machine_claim(sess, bad_curie, hr_hard)
        assert out_hard.curation_status == CurationStatus.REJECTED

        # 5. Human review upgrades record across epistemic wall to ValidatedByHuman
        reviewed = writer.apply_human_review(
            sess,
            record_id=out_good.record_id,
            reviewer_orcid="0000-0002-1234-5678",
            action="confirm",
            rationale="Verified against Bracewell et al. 2024 page 1.",
        )
        assert reviewed.curation_status == CurationStatus.HUMAN_VERIFIED.value
        assert reviewed.dwc_basis_of_record == DwCBasisOfRecord.HUMAN_OBSERVATION.value
        assert reviewed.dwc_verification_status == DwCVerificationStatus.VALIDATED_BY_HUMAN.value
        assert reviewed.pav_curated_by == "0000-0002-1234-5678"

        # Verify hash-chained append-only audit ledger
        events = sess.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars().all()
        assert len(events) == 4
        assert events[1].prev_hash == events[0].event_hash
        assert events[3].prev_hash == events[2].event_hash
        assert len(sess.execute(select(CurationReview)).scalars().all()) == 1


class _QuotaProvider(ModelProvider):
    provider_id = "cli_claude"
    provider_mode = ProviderMode.CLI_SUBSCRIPTION
    model_id = "claude-opus-4"

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(provider_id=self.provider_id, provider_mode=self.provider_mode, status="available")

    def complete(self, request: ModelRequest) -> ModelResponse:
        raise QuotaExceededError("5-hour rolling quota reached")


class _StubProvider(ModelProvider):
    def __init__(self, pid: str, mode: ProviderMode, cost: float) -> None:
        self.provider_id = pid
        self.provider_mode = mode
        self.model_id = "stub-model"
        self._cost = cost

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(provider_id=self.provider_id, provider_mode=self.provider_mode, status="available")

    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text='{"ok": true}',
            parsed_json={"ok": True},
            estimated_cost_usd=self._cost,
        )


def test_universal_model_router_failover_and_budget_guardrails() -> None:
    router = UniversalModelRouter(budget_limit_usd=0.05)
    local_fallback = _StubProvider("local_mlx", ProviderMode.LOCAL_OPENAI_HTTP, cost=0.0)
    paid_api = _StubProvider("api_anthropic", ProviderMode.CLOUD_API, cost=0.06)

    router.assign(PipelineRole.EXTRACTOR_A, _QuotaProvider(), fallbacks=[local_fallback])
    router.assign(PipelineRole.ADJUDICATOR, paid_api)

    req = ModelRequest(system_prompt="Extract traits", user_prompt="Test paper")

    # QuotaExceededError on CLI fails over cleanly to local MLX fallback
    resp = router.invoke(PipelineRole.EXTRACTOR_A, req)
    assert resp.provider_id == "local_mlx"
    assert router.total_spent_usd == 0.0

    # Paid call succeeds once ($0.06), then hits budget cap on next call
    resp2 = router.invoke(PipelineRole.ADJUDICATOR, req)
    assert resp2.provider_id == "api_anthropic"
    with pytest.raises(BudgetExceededError):
        router.invoke(PipelineRole.ADJUDICATOR, req)

    hw = detect_local_hardware()
    assert hw.os_name != ""

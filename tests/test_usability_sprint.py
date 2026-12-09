"""End-to-end tests for the Real-World Usability Sprint:
- Apple Vision OCR on rasterized image-only PDFs (macOS)
- Dual-extractor RawClaim persistence + Figure-Crop Vision extraction & /api/blobs serving
- Ontology Branch Preview + custom selected_roots_json + Editable Versioned Rulebook
- Multi-PDF batch upload + Persistent Background Job Queue (batch_extract & resolve_taxonomy)
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient
from traittrawler.api.app import create_app
from traittrawler.core.blobs import BlobStore
from traittrawler.core.db import Database
from traittrawler.core.models import CanonicalRecord, Project, RawClaim
from traittrawler.core.types import (
    CandidateClaimInput,
    FieldState,
    SignalType,
    TaxonIdentityInput,
    TraitValue,
)
from traittrawler.core.writer import SingleWriter
from traittrawler.grounding.taxonomy import TaxonomyResolver
from traittrawler.ingest.ocr import AppleVisionOCR
from traittrawler.ingest.pdf_parser import ingest_pdf_into_db
from traittrawler.pipeline.extractors import run_document_extraction_pipeline
from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    PipelineRole,
    ProviderMode,
    ProviderStatus,
)
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.hooks import (
    HookRunner,
    ValidationContext,
    hook_karyotype_2n_hac_arithmetic,
    hook_schema_constraints,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TOSO_SNAPSHOT = REPO_ROOT / "snapshots" / "toso-2026-05-18"


def _make_text_pdf(path: Path, body: str) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 90), body, fontsize=12)
    doc.save(path)
    doc.close()
    return path


def _make_scanned_image_pdf(path: Path, text: str) -> Path:
    """Create a text PDF, rasterize it to PNG, and embed ONLY the image in a new PDF (0 text layer)."""
    src = pymupdf.open()
    p = src.new_page(width=612, height=792)
    p.insert_text((72, 120), text, fontsize=16)
    pix = p.get_pixmap(dpi=200)
    png_bytes = pix.tobytes("png")
    src.close()

    img_pdf = pymupdf.open()
    p2 = img_pdf.new_page(width=612, height=792)
    p2.insert_image(p2.rect, stream=png_bytes)
    img_pdf.save(path)
    img_pdf.close()
    return path


def _make_pdf_with_figure(path: Path) -> Path:
    """Create a PDF with both text and an embedded PNG figure so has_figures=True."""
    src = pymupdf.open()
    p = src.new_page(width=200, height=100)
    p.draw_rect(pymupdf.Rect(10, 10, 190, 90), color=(0, 0, 0), fill=(0.9, 0.95, 1.0))
    p.insert_text((20, 55), "Fig 1: Tenebrio molitor 2n=20", fontsize=12)
    png_bytes = p.get_pixmap(dpi=150).tobytes("png")
    src.close()

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(
        (72, 90),
        "Cytogenetic analysis of Tribolium castaneum revealed 2n = 20 chromosomes with XYp system.\n"
        "Figure 1 shows the karyotype of Tenebrio molitor.",
        fontsize=11,
    )
    page.insert_image(pymupdf.Rect(72, 160, 400, 320), stream=png_bytes)
    doc.save(path)
    doc.close()
    return path


class _StaticProvider(ModelProvider):
    provider_mode = ProviderMode.LOCAL_OPENAI_HTTP

    def __init__(self, pid: str, mid: str, payload: dict) -> None:
        self.provider_id = pid
        self.model_id = mid
        self._payload = payload
        self.seen_image_counts: list[int] = []

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            status="available",
            models=[self.model_id],
        )

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.seen_image_counts.append(len(request.image_paths))
        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text=json.dumps(self._payload),
            parsed_json=self._payload,
            estimated_cost_usd=0.0,
        )


def test_branch_preview_custom_roots_and_versioned_rulebook(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "app_data", snapshots_dir=TOSO_SNAPSHOT.parent)
    client = TestClient(app)

    # 1. Compute status reports apple_vision_ocr & figure_vision routing
    st = client.get("/api/compute/status").json()
    assert "apple_vision_ocr" in st
    assert st["routing"]["figure_vision"] == "none"

    rt = client.post(
        "/api/compute/routing",
        json={"extractor_a": "demo_heuristic", "extractor_b": "none", "figure_vision": "local_mlx"},
    ).json()
    assert rt["routing"]["figure_vision"] == "local_mlx"

    # 2. Preview ontology branches
    prev = client.post("/api/projects/preview-ontology", data={"builtin_snapshot": "toso-2026-05-18"})
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["class_count"] == 121
    curies = {b["curie"] for b in pdata["branches"]}
    assert "TOSO:0000099" in curies

    # 3. Bootstrap with only the Karyotype branch selected
    boot = client.post(
        "/api/projects/bootstrap",
        data={
            "name": "Karyotype Narrow Scope",
            "clade_scope": "Coleoptera",
            "builtin_snapshot": "toso-2026-05-18",
            "selected_roots_json": json.dumps(["TOSO:0000099"]),
            "import_legacy_rows": "false",
        },
    )
    assert boot.status_code == 200
    proj_id = boot.json()["project_id"]

    # 4. Save edited Rulebook v1.1.0
    rb_resp = client.post(
        f"/api/projects/{proj_id}/rulebook",
        json={
            "markdown_body": "# Custom Rulebook v1.1\nAlways distinguish XYp from neo-XY.",
            "actor": "0000-0002-1111-2222",
        },
    )
    assert rb_resp.status_code == 200
    assert rb_resp.json()["version"] == "1.1.0"

    ov = client.get(f"/api/projects/{proj_id}/overview").json()
    assert ov["rulebook"]["version"] == "1.1.0"
    assert ov["rulebook"]["version_count"] == 2
    assert "Always distinguish XYp" in ov["rulebook"]["markdown_body"]
    assert any(ev["event_type"] == "rulebook_version_saved" for ev in ov["audit_events"])


def test_batch_upload_and_background_job_queue(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "app_data", snapshots_dir=TOSO_SNAPSHOT.parent)
    client = TestClient(app)

    boot = client.post(
        "/api/projects/bootstrap",
        data={"name": "Batch Pilot", "builtin_snapshot": "toso-2026-05-18", "import_legacy_rows": "false"},
    ).json()
    proj_id = boot["project_id"]

    p1 = _make_text_pdf(tmp_path / "paper1.pdf", "Tribolium castaneum exhibits 2n = 20 chromosomes with XYp system.")
    p2 = _make_text_pdf(tmp_path / "paper2.pdf", "Tenebrio molitor displays 2n = 20 chromosomes and XY sex chromosomes.")

    # Multi-PDF batch upload
    up = client.post(
        f"/api/projects/{proj_id}/documents/upload-batch",
        files=[
            ("files", ("paper1.pdf", p1.read_bytes(), "application/pdf")),
            ("files", ("paper2.pdf", p2.read_bytes(), "application/pdf")),
        ],
    )
    assert up.status_code == 200
    assert up.json()["ingested_count"] == 2

    # Enqueue background batch_extract job (demo extractor)
    job = client.post(
        f"/api/projects/{proj_id}/jobs",
        json={"job_type": "batch_extract", "options": {"use_demo_extractor": True, "enable_dual_extraction": False}},
    ).json()
    assert job["total_items"] == 2

    # Poll briefly until background thread completes
    deadline = time.time() + 10.0
    final_job = job
    while time.time() < deadline:
        jobs_list = client.get(f"/api/projects/{proj_id}/jobs").json()
        final_job = next(j for j in jobs_list if j["id"] == job["id"])
        if final_job["status"] in {"completed", "failed", "cancelled"}:
            break
        time.sleep(0.1)

    assert final_job["status"] == "completed"
    assert final_job["completed_items"] == 2
    assert final_job["records_committed"] >= 2

    # Verify raw_claims are returned in /records
    recs = client.get(f"/api/projects/{proj_id}/records").json()
    assert len(recs) >= 2
    assert len(recs[0]["raw_claims"]) >= 1

    # Enqueue offline taxonomy resolution job
    tax_job = client.post(
        f"/api/projects/{proj_id}/jobs",
        json={"job_type": "resolve_taxonomy", "options": {"offline": True, "limit": 10}},
    ).json()
    deadline = time.time() + 10.0
    while time.time() < deadline:
        jobs_list = client.get(f"/api/projects/{proj_id}/jobs").json()
        cur = next(j for j in jobs_list if j["id"] == tax_job["id"])
        if cur["status"] in {"completed", "failed"}:
            assert cur["status"] == "completed"
            break
        time.sleep(0.1)


def test_dual_extractor_raw_claims_and_figure_crop_vision(tmp_path: Path) -> None:
    db = Database.from_sqlite_path(tmp_path / "dual.sqlite")
    db.init_schema()
    blobs = BlobStore(tmp_path / "blobs")
    pdf_path = _make_pdf_with_figure(tmp_path / "fig_paper.pdf")

    prov_a = _StaticProvider(
        "mock_a",
        "claude-sonnet-4",
        {
            "records": [
                {
                    "printed_name": "Tribolium castaneum",
                    "page_number": 1,
                    "verbatim_quote": "Cytogenetic analysis of Tribolium castaneum revealed 2n = 20 chromosomes with XYp system.",
                    "signal_type": "primary",
                    "raw_confidence": 0.90,
                    "traits": {
                        "diploid_number_2n": {"state": "reported", "value": "20", "numeric_value": 20.0},
                        "sex_chromosome_system": {"state": "reported", "value": "XYp"},
                    },
                }
            ]
        },
    )
    prov_b = _StaticProvider(
        "mock_b",
        "qwen2.5-32b-mlx",
        {
            "records": [
                {
                    "printed_name": "Tribolium castaneum",
                    "page_number": 1,
                    "verbatim_quote": "Cytogenetic analysis of Tribolium castaneum revealed 2n = 20 chromosomes with XYp system.",
                    "signal_type": "primary",
                    "raw_confidence": 0.85,
                    "traits": {
                        "diploid_number_2n": {"state": "reported", "value": "22", "numeric_value": 22.0},
                        "sex_chromosome_system": {"state": "reported", "value": "XYp"},
                    },
                }
            ]
        },
    )
    prov_vis = _StaticProvider(
        "mock_vis",
        "qwen2.5-vl-7b",
        {
            "records": [
                {
                    "printed_name": "Tenebrio molitor",
                    "page_number": 1,
                    "verbatim_quote": "Fig 1: Tenebrio molitor 2n=20",
                    "signal_type": "primary",
                    "raw_confidence": 0.82,
                    "traits": {
                        "diploid_number_2n": {"state": "reported", "value": "20", "numeric_value": 20.0},
                    },
                }
            ]
        },
    )

    router = UniversalModelRouter()
    router.assign(PipelineRole.EXTRACTOR_A, prov_a)
    router.assign(PipelineRole.EXTRACTOR_B, prov_b)
    router.assign(PipelineRole.FIGURE_VISION, prov_vis)

    with db.session() as sess:
        proj = Project(slug="dual-vis", name="Dual Vis Test")
        sess.add(proj)
        sess.flush()
        doc = ingest_pdf_into_db(sess, blob_store=blobs, project_id=proj.id, pdf_path=pdf_path)
        outcomes = run_document_extraction_pipeline(
            sess,
            project_id=proj.id,
            document_sha256=doc.sha256,
            router=router,
            ontology=None,
            taxonomy=TaxonomyResolver(offline=True),
            hook_runner=HookRunner(extra_hooks=[hook_karyotype_2n_hac_arithmetic]),
            writer=SingleWriter(),
            blob_store=blobs,
            enable_dual_extraction=True,
            enable_figure_vision=True,
        )

        # Expect both the text record (with A/B disagreement) and the figure-crop vision record
        assert len(outcomes) == 2
        assert prov_vis.seen_image_counts == [1]

        recs = sess.query(CanonicalRecord).filter(CanonicalRecord.project_id == proj.id).all()
        by_sp = {r.printed_name: r for r in recs}
        assert "Tribolium castaneum" in by_sp
        assert "Tenebrio molitor" in by_sp

        # Tribolium record should have 2 RawClaims (extractor_a & extractor_b) and needs_review from conflict
        tc_raws = sess.query(RawClaim).filter(RawClaim.record_id == by_sp["Tribolium castaneum"].id).all()
        assert {rc.extractor_role for rc in tc_raws} == {"extractor_a", "extractor_b"}
        assert by_sp["Tribolium castaneum"].curation_status == "needs_review"

        # Tenebrio record should have a figure_crop anchor with a real PNG blob
        tm_anchors = by_sp["Tenebrio molitor"].evidence_anchors
        assert len(tm_anchors) == 1
        assert tm_anchors[0].grounding_mode == "figure_crop"
        assert tm_anchors[0].crop_blob_path is not None
        crop_path = blobs.resolve(tm_anchors[0].crop_blob_path)
        assert crop_path.exists()
        assert crop_path.read_bytes().startswith(b"\x89PNG")


@pytest.mark.skipif(not AppleVisionOCR.is_available(), reason="Apple Vision OCR requires macOS with swiftc")
def test_apple_vision_ocr_on_scanned_pdf(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "ocr_data", snapshots_dir=TOSO_SNAPSHOT.parent)
    client = TestClient(app)

    boot = client.post(
        "/api/projects/bootstrap",
        data={"name": "OCR Test", "builtin_snapshot": "toso-2026-05-18", "import_legacy_rows": "false"},
    ).json()
    proj_id = boot["project_id"]

    scanned_pdf = _make_scanned_image_pdf(
        tmp_path / "scanned_1954.pdf",
        "Tribolium castaneum has 2n = 20 chromosomes with XYp system.",
    )
    up = client.post(
        f"/api/projects/{proj_id}/documents/upload",
        files={"file": ("scanned_1954.pdf", scanned_pdf.read_bytes(), "application/pdf")},
    ).json()
    assert up["ocr_required"] is True
    sha = up["sha256"]

    # Run native macOS Apple Vision OCR
    ocr_res = client.post(f"/api/projects/{proj_id}/documents/{sha}/ocr")
    assert ocr_res.status_code == 200, ocr_res.text
    odata = ocr_res.json()
    assert odata["pages_ocr_processed"] == 1
    assert odata["total_chars"] >= 25

    # Document should now be marked ocr_required=False and extractable!
    docs = client.get(f"/api/projects/{proj_id}/documents").json()
    assert docs[0]["ocr_required"] is False

    ext = client.post(
        f"/api/projects/{proj_id}/documents/{sha}/extract",
        json={"use_demo_extractor": True, "enable_dual_extraction": False},
    ).json()
    assert ext["records_committed"] >= 1
    recs = client.get(f"/api/projects/{proj_id}/records").json()
    assert recs[0]["evidence_anchors"][0]["bbox_json"] is not None


def test_persistent_routing_calibration_domain_hooks_and_ontology_pr_export(tmp_path: Path) -> None:
    data_dir = tmp_path / "persist_app"

    # 1. Routing persists across fresh app restarts
    app1 = create_app(data_dir=data_dir, snapshots_dir=TOSO_SNAPSHOT.parent)
    c1 = TestClient(app1)
    c1.post(
        "/api/compute/routing",
        json={
            "extractor_a": "local_mlx",
            "extractor_b": "cli_claude",
            "figure_vision": "api_gemini",
            "local_base_url": "http://192.168.1.42:8080/v1",
            "local_model_id": "mlx-community/Qwen2.5-32B-Instruct-4bit",
            "budget_limit_usd": 42.5,
        },
    )
    app2 = create_app(data_dir=data_dir, snapshots_dir=TOSO_SNAPSHOT.parent)
    c2 = TestClient(app2)
    st = c2.get("/api/compute/status").json()
    assert st["routing"]["extractor_a"] == "local_mlx"
    assert st["routing"]["extractor_b"] == "cli_claude"
    assert st["routing"]["figure_vision"] == "api_gemini"
    assert st["routing"]["local_base_url"] == "http://192.168.1.42:8080/v1"
    assert st["routing"]["budget_limit_usd"] == 42.5

    # 2. Generic schema-driven constraint hook enforces ANY project's own compiled bounds & CURIE enums
    schema_ctx = ValidationContext(
        schema_json={
            "properties": {
                "arbitrary_trait_ratio": {
                    "properties": {"numeric_value": {"type": ["number", "null"], "minimum": 0.0, "maximum": 1.0}}
                },
                "arbitrary_ontology_slot": {
                    "properties": {"ontology_curie": {"type": ["string", "null"], "enum": ["ONT:0001", "ONT:0002"]}}
                },
            }
        }
    )
    out_of_range = CandidateClaimInput(
        project_id="p",
        taxon=TaxonIdentityInput(printed_name="Example species"),
        trait_payload={"arbitrary_trait_ratio": TraitValue(state=FieldState.REPORTED, value="1.5", numeric_value=1.5)},
        primary_doi="10.1000/test",
    )
    assert hook_schema_constraints(out_of_range, schema_ctx).verdict == "fail"

    bad_branch_curie = CandidateClaimInput(
        project_id="p",
        taxon=TaxonIdentityInput(printed_name="Example species"),
        trait_payload={
            "arbitrary_ontology_slot": TraitValue(state=FieldState.REPORTED, value="Other", ontology_curie="ONT:9999")
        },
        primary_doi="10.1000/test",
    )
    assert hook_schema_constraints(bad_branch_curie, schema_ctx).verdict == "fail"

    valid_claim = CandidateClaimInput(
        project_id="p",
        taxon=TaxonIdentityInput(printed_name="Example species"),
        trait_payload={
            "arbitrary_trait_ratio": TraitValue(state=FieldState.REPORTED, value="0.4", numeric_value=0.4),
            "arbitrary_ontology_slot": TraitValue(state=FieldState.REPORTED, value="Valid", ontology_curie="ONT:0001"),
        },
        primary_doi="10.1000/test",
    )
    assert hook_schema_constraints(valid_claim, schema_ctx).verdict == "pass"

    # 3. Ontology maintainer bundle export (GitHub Issue MD + ROBOT TSV) + Live Calibration after 3 reviews
    boot = c2.post(
        "/api/projects/bootstrap",
        data={"name": "Calibration & PR Test", "builtin_snapshot": "toso-2026-05-18", "import_legacy_rows": "false"},
    ).json()
    pid = boot["project_id"]

    c2.post(
        f"/api/projects/{pid}/ontology-proposals",
        json={
            "proposal_type": "synonym",
            "target_curie": "TOSO:0000103",
            "proposed_label": "XYp parachute system",
            "rationale": "Standard Coleoptera cytogenetics terminology.",
            "proposed_by": "0000-0002-0000-0001",
        },
    )

    bundle = c2.get(f"/api/projects/{pid}/ontology-maintainer-bundle").json()
    assert bundle["hygiene_count"] > 0
    assert bundle["proposal_count"] == 1
    assert "XYp parachute system" in bundle["github_issue_markdown"]
    assert "oboInOwl:hasExactSynonym" in bundle["robot_template_tsv"]

    md_dl = c2.get(f"/api/projects/{pid}/ontology-maintainer-bundle?download=markdown")
    assert md_dl.status_code == 200
    assert "text/markdown" in md_dl.headers["content-type"]

    robot_dl = c2.get(f"/api/projects/{pid}/ontology-maintainer-bundle?download=robot")
    assert robot_dl.status_code == 200
    assert "tab-separated-values" in robot_dl.headers["content-type"]

    # Ingest a PDF with 3 species, extract with demo, review all 3, and verify live calibration fits!
    pdf3 = _make_text_pdf(
        tmp_path / "three_species.pdf",
        "Tribolium castaneum has 2n = 20 chromosomes with XYp system.\n"
        "Tenebrio molitor has 2n = 20 chromosomes with XY system.\n"
        "Leptinotarsa decemlineata has 2n = 35 chromosomes with X0 system.\n",
    )
    up = c2.post(
        f"/api/projects/{pid}/documents/upload",
        files={"file": ("three_species.pdf", pdf3.read_bytes(), "application/pdf")},
    ).json()
    c2.post(
        f"/api/projects/{pid}/documents/{up['sha256']}/extract",
        json={"use_demo_extractor": True, "enable_dual_extraction": False},
    )
    recs = c2.get(f"/api/projects/{pid}/records").json()
    assert len(recs) >= 3

    actions = ["confirm", "confirm", "reject"]
    for rec, act in zip(recs[:3], actions):
        r = c2.post(
            f"/api/records/{rec['id']}/review",
            json={"reviewer_orcid": "0000-0002-0000-0001", "action": act, "rationale": "pilot review"},
        )
        assert r.status_code == 200

    comp = c2.get(f"/api/projects/{pid}/compliance").json()
    assert comp["calibration"] is not None
    assert comp["calibration"]["sample_size"] == 3
    assert comp["telemetry"]["run_count"] >= 1
    assert SignalType.PRIMARY.value in comp["by_signal_type"]


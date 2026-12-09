"""Phase 2 & 3 end-to-end tests: dual extraction, monograph chunking, calibration, exports, and FastAPI GUI."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient
from traittrawler.api.app import create_app
from traittrawler.bootstrap.ontology_loader import load_ontology
from traittrawler.core.blobs import BlobStore
from traittrawler.core.db import Database
from traittrawler.core.models import DocumentPage, Project
from traittrawler.core.types import CurationStatus
from traittrawler.export.releases import build_release_bundle
from traittrawler.ingest.acquisition import extract_dois_from_text, import_deep_research_report
from traittrawler.ingest.pdf_parser import ingest_pdf_into_db
from traittrawler.pipeline.extractors import build_page_windows, run_document_extraction_pipeline
from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    PipelineRole,
    ProviderMode,
    ProviderStatus,
)
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.calibration import IsotonicCalibrator
from traittrawler.validation.hooks import HookRunner, hook_karyotype_2n_hac_arithmetic

REPO_ROOT = Path(__file__).resolve().parent.parent
TOSO_SNAPSHOT_DIR = REPO_ROOT / "snapshots" / "toso-2026-05-18"


def _make_pdf(path: Path, pages: list[str], *, title: str = "") -> Path:
    doc = pymupdf.open()
    if title:
        doc.set_metadata({"title": title})
    for text in pages:
        pg = doc.new_page()
        pg.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()
    return path


class _MockExtractor(ModelProvider):
    def __init__(self, pid: str, records: list[dict]) -> None:
        self.provider_id = pid
        self.provider_mode = ProviderMode.CLOUD_API
        self.model_id = f"{pid}-model"
        self._records = records

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(provider_id=self.provider_id, provider_mode=self.provider_mode, status="available")

    def complete(self, request: ModelRequest) -> ModelResponse:
        payload = {"records": self._records}
        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text=json.dumps(payload),
            parsed_json=payload,
            estimated_cost_usd=0.002,
        )


def test_monograph_chunking_and_deep_research_doi_parser() -> None:
    fake_pages = [
        DocumentPage(document_sha256="a" * 64, page_number=i, clean_text=f"Page {i} beetle table data.")
        for i in range(1, 11)
    ]
    windows = build_page_windows(fake_pages, max_pages_per_window=4, overlap_pages=1)
    assert [(w.start_page, w.end_page) for w in windows] == [(1, 4), (4, 7), (7, 10)]

    report = (
        "Key sources: Bracewell et al. (10.1371/journal.pgen.1011477) and "
        "Dutrillaux 2016 (https://doi.org/10.3897/compcytogen.v10i2.8003)."
    )
    dois = extract_dois_from_text(report)
    assert dois == ["10.1371/journal.pgen.1011477", "10.3897/compcytogen.v10i2.8003"]
    leads = import_deep_research_report(report)
    assert len(leads) == 2


def test_dual_extraction_agreement_disagreement_and_calibration(tmp_path: Path) -> None:
    graph = load_ontology(TOSO_SNAPSHOT_DIR)
    blobs = BlobStore(tmp_path / "blobs")
    db = Database.from_sqlite_path(tmp_path / "dual.sqlite")
    db.init_schema()

    pdf = _make_pdf(
        tmp_path / "beetles.pdf",
        [
            "DOI: 10.1371/journal.pgen.1011477\n"
            "Tribolium castaneum displays 2n = 20 (9 haploid autosomes + XYp).\n"
            "Goliathus goliathus shows 2n = 20 and XY sex chromosomes."
        ],
        title="Beetle Karyotypes",
    )

    rec_a = [
        {
            "printed_name": "Tribolium castaneum",
            "page_number": 1,
            "verbatim_quote": "Tribolium castaneum displays 2n = 20 (9 haploid autosomes + XYp).",
            "primary_doi": "10.1371/journal.pgen.1011477",
            "traits": {
                "diploid_number_2n": {"state": "reported", "numeric_value": 20},
                "haploid_autosome_count": {"state": "reported", "numeric_value": 9},
                "sex_chromosome_system": {"state": "reported", "value": "XYp", "ontology_curie": "TOSO:0000103"},
            },
        },
        {
            "printed_name": "Goliathus goliathus",
            "page_number": 1,
            "verbatim_quote": "Goliathus goliathus shows 2n = 20 and XY sex chromosomes.",
            "primary_doi": "10.1371/journal.pgen.1011477",
            "traits": {
                "diploid_number_2n": {"state": "reported", "numeric_value": 20},
                "haploid_autosome_count": {"state": "reported", "numeric_value": 9},
                "sex_chromosome_system": {"state": "reported", "value": "XY", "ontology_curie": "TOSO:0000103"},
            },
        },
    ]
    rec_b = [
        rec_a[0],  # Exact agreement on Tribolium castaneum
        {
            **rec_a[1],
            "traits": {
                **rec_a[1]["traits"],
                "haploid_autosome_count": {"state": "reported", "numeric_value": 10},  # Disagreement!
            },
        },
    ]

    router = UniversalModelRouter(budget_limit_usd=5.0)
    router.assign(PipelineRole.EXTRACTOR_A, _MockExtractor("claude_a", rec_a))
    router.assign(PipelineRole.EXTRACTOR_B, _MockExtractor("mlx_b", rec_b))

    with db.session() as sess:
        proj = Project(slug="dual-test", name="Dual Test")
        sess.add(proj)
        sess.flush()
        doc = ingest_pdf_into_db(
            sess,
            blob_store=blobs,
            project_id=proj.id,
            pdf_path=pdf,
            expected_doi="10.1371/journal.pgen.1011477",
        )
        outcomes = run_document_extraction_pipeline(
            sess,
            project_id=proj.id,
            document_sha256=doc.sha256,
            router=router,
            ontology=graph,
            hook_runner=HookRunner(extra_hooks=[hook_karyotype_2n_hac_arithmetic]),
        )
        assert len(outcomes) == 2
        assert outcomes[0].curation_status == CurationStatus.MACHINE_DRAFT
        assert outcomes[1].curation_status == CurationStatus.NEEDS_REVIEW
        assert any(w.hook == "hook_dual_extractor_agreement" for w in outcomes[1].soft_warnings)

        # Export bundle & verify MANIFEST.sha256
        bundle = build_release_bundle(sess, project_id=proj.id, output_dir=tmp_path / "rel")
        assert bundle.record_count == 2
        for line in bundle.manifest_path.read_text(encoding="utf-8").splitlines():
            digest, fname = line.split("  ", 1)
            actual = hashlib.sha256((bundle.output_dir / fname).read_bytes()).hexdigest()
            assert actual == digest

    # Isotonic calibration check
    cal = IsotonicCalibrator()
    metrics = cal.fit(
        [0.40, 0.50, 0.55, 0.70, 0.80, 0.90, 0.92, 0.95],
        [False, False, True, True, True, True, True, True],
    )
    assert metrics.brier_after <= metrics.brier_before
    assert cal.predict(0.95) >= cal.predict(0.40)


def test_fastapi_gui_and_end_to_end_workbench_flow(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "appdata")
    client = TestClient(app)

    # 1. GUI HTML served cleanly
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "TraitTrawler" in r_home.text

    # 2. Compute Hub detects hardware + pinned TOSO snapshot
    r_comp = client.get("/api/compute/status")
    assert r_comp.status_code == 200
    assert "toso-2026-05-18" in r_comp.json()["builtin_snapshots"]

    # 3. Bootstrap project from TOSO snapshot + uploaded Coleoptera spreadsheet
    legacy_csv = (
        "species,haploid_autosome_count,sex_chromosome_system,citation\n"
        "Carabus nemoralis,13,XY,Serrano 1981\n"
    ).encode("utf-8")
    r_boot = client.post(
        "/api/projects/bootstrap",
        data={
            "name": "Tree of Sex Coleoptera",
            "clade_scope": "Coleoptera",
            "builtin_snapshot": "toso-2026-05-18",
            "import_legacy_rows": "true",
            "legacy_row_limit": "50",
        },
        files={"spreadsheet_file": ("legacy.csv", legacy_csv, "text/csv")},
    )
    assert r_boot.status_code == 200, r_boot.text
    boot = r_boot.json()
    pid = boot["project_id"]
    assert boot["class_count"] == 121
    assert boot["legacy_import"]["rows_imported"] == 1

    # 4. Upload a real PDF and run demo extraction
    pdf_path = _make_pdf(
        tmp_path / "pilot_paper.pdf",
        [
            "Beetle cytogenetics update\nDOI: 10.1371/journal.pgen.1011477\n"
            "Tribolium castaneum exhibits 2n = 20 with an XYp sex chromosome system."
        ],
        title="Beetle cytogenetics update",
    )
    r_up = client.post(
        f"/api/projects/{pid}/documents/upload",
        data={"expected_doi": "10.1371/journal.pgen.1011477", "expected_title": "Beetle cytogenetics update"},
        files={"file": ("pilot_paper.pdf", pdf_path.read_bytes(), "application/pdf")},
    )
    assert r_up.status_code == 200
    sha = r_up.json()["sha256"]
    assert r_up.json()["mismatch_status"] == "matched"

    r_ext = client.post(
        f"/api/projects/{pid}/documents/{sha}/extract",
        json={"use_demo_extractor": True, "enable_dual_extraction": False},
    )
    assert r_ext.status_code == 200
    ext = r_ext.json()
    assert ext["records_committed"] == 1
    rec_id = ext["outcomes"][0]["record_id"]

    # 5. Fetch queue & render yellow-highlighted PDF page PNG
    r_recs = client.get(f"/api/projects/{pid}/records")
    assert r_recs.status_code == 200
    rec = next(r for r in r_recs.json() if r["id"] == rec_id)
    bboxes = rec["evidence_anchors"][0]["bbox_json"]
    r_png = client.get(
        f"/api/documents/{sha}/page/1/render",
        params={"bboxes": json.dumps(bboxes)},
    )
    assert r_png.status_code == 200
    assert r_png.headers["content-type"] == "image/png"
    assert r_png.content[:4] == b"\x89PNG"

    # 6. Human review promotes record to ValidatedByHuman
    r_rev = client.post(
        f"/api/records/{rec_id}/review",
        json={
            "reviewer_orcid": "0000-0002-1234-5678",
            "action": "confirm",
            "rationale": "Checked PDF page 1.",
        },
    )
    assert r_rev.status_code == 200
    assert r_rev.json()["dwc_verification_status"] == "ValidatedByHuman"

    # 7. Compliance dashboard & Verified-only export
    r_comp_dash = client.get(f"/api/projects/{pid}/compliance")
    assert r_comp_dash.status_code == 200
    assert r_comp_dash.json()["by_verification_status"]["ValidatedByHuman"] == 1

    r_exp = client.post(f"/api/projects/{pid}/export", json={"verified_only": True})
    assert r_exp.status_code == 200
    exp = r_exp.json()
    assert exp["record_count"] == 1
    r_bundle = client.get(exp["files"]["evidence_html"])
    assert r_bundle.status_code == 200
    assert "Tribolium castaneum" in r_bundle.text

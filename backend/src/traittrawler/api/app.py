"""TraitTrawler 2.0 FastAPI application — REST API, SSE job stream, PDF/crop renderer, and 6-workspace GUI."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pymupdf
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select

from traittrawler.bootstrap.legacy_importer import import_legacy_spreadsheet
from traittrawler.bootstrap.ontology_compiler import (
    compile_linkml_from_ontology,
    select_default_trait_roots,
)
from traittrawler.bootstrap.ontology_loader import (
    OntologyGraph,
    audit_ontology_hygiene,
    fetch_and_pin_ols4,
    load_ontology,
)
from traittrawler.bootstrap.spreadsheet_profiler import profile_spreadsheet
from traittrawler.core.blobs import BlobStore
from traittrawler.core.db import Database
from traittrawler.core.models import (
    AuditEvent,
    CanonicalRecord,
    CurationReview,
    Document,
    EvidenceAnchor,
    ExtractionRun,
    OntologyProposal,
    OntologySnapshot,
    PipelineJob,
    Project,
    RawClaim,
    RulebookVersion,
    SchemaVersion,
    ValidationResult,
)
from traittrawler.core.types import TraitValue
from traittrawler.core.writer import SingleWriter, WritePolicyError
from traittrawler.export.ontology_pr import build_ontology_maintainer_bundle
from traittrawler.export.releases import build_release_bundle
from traittrawler.grounding.taxonomy import TaxonomyResolver, resolve_project_records_taxonomy
from traittrawler.ingest.acquisition import (
    LiteratureCandidate,
    fetch_oa_pdf_cascade,
    import_deep_research_report,
    search_openalex,
)
from traittrawler.ingest.ocr import AppleVisionOCR, run_ocr_on_document
from traittrawler.ingest.pdf_parser import ingest_pdf_into_db
from traittrawler.pipeline.extractors import run_document_extraction_pipeline
from traittrawler.pipeline.queue import BackgroundJobManager
from traittrawler.providers.base import (
    ModelProvider,
    ModelRequest,
    ModelResponse,
    PipelineRole,
    ProviderMode,
    ProviderStatus,
)
from traittrawler.providers.cli_bridge import OfficialCLIBridgeProvider, detect_installed_clis
from traittrawler.providers.cloud_api import CloudAPIProvider, KeychainVault
from traittrawler.providers.local_mlx import LocalOpenAIProvider, detect_local_hardware
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.calibration import fit_project_calibrator
from traittrawler.validation.hooks import DEFAULT_DOMAIN_HOOKS, HookRunner


class _HeuristicDemoProvider(ModelProvider):
    """Zero-cost deterministic extractor for immediate offline GUI testing before connecting LLMs."""

    provider_id = "demo_heuristic"
    provider_mode = ProviderMode.LOCAL_OPENAI_HTTP
    model_id = "heuristic-cytogenetics-demo"

    def health_check(self) -> ProviderStatus:
        return ProviderStatus(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            status="available",
            detail="Built-in deterministic demo extractor (regex karyotype/trait matcher).",
            models=[self.model_id],
        )

    def complete(self, request: ModelRequest) -> ModelResponse:
        records: list[dict[str, Any]] = []
        current_page = 1
        for block in re.split(r"--- PAGE (\d+) ---", request.user_prompt):
            if block.isdigit():
                current_page = int(block)
                continue
            for sent in re.split(r"(?<=[.!?])\s+|\n", block):
                s = sent.strip()
                if len(s) < 15:
                    continue
                sp_m = re.search(r"\b([A-Z][a-z]{2,}\s+[a-z]{3,})\b", s)
                dip_m = re.search(r"2n\s*=\s*(\d+)", s, re.I)
                scs_m = re.search(r"\b(XYp|neo-?XY|XY|ZW|X0|XO|Z0|ZO|TSD|GSD|ESD)\b", s)
                sleep_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:h/day|h d-1|hours? per day|hours? of sleep)", s, re.I)
                if sp_m and (dip_m or scs_m or sleep_m):
                    traits: dict[str, Any] = {}
                    if dip_m:
                        dip = int(dip_m.group(1))
                        traits["diploid_number_2n"] = {
                            "state": "reported",
                            "value": str(dip),
                            "numeric_value": float(dip),
                        }
                        if scs_m:
                            scs_u = scs_m.group(1).upper()
                            n_sex = 1 if scs_u in {"X0", "XO", "Z0", "ZO"} else 2
                            hac = max(1, (dip - n_sex) // 2)
                            traits["haploid_autosome_count"] = {
                                "state": "reported",
                                "value": str(hac),
                                "numeric_value": float(hac),
                            }
                    if scs_m:
                        scs_val = scs_m.group(1)
                        curie_map = {
                            "XY": "TOSO:0000103",
                            "XYP": "TOSO:0000103",
                            "NEOXY": "TOSO:0000103",
                            "NEO-XY": "TOSO:0000103",
                            "XO": "TOSO:0000104",
                            "X0": "TOSO:0000104",
                            "ZW": "TOSO:0000102",
                            "ZO": "TOSO:0000101",
                            "Z0": "TOSO:0000101",
                            "TSD": "TOSO:0000045",
                            "GSD": "TOSO:0000037",
                            "ESD": "TOSO:0000044",
                        }
                        traits["sex_chromosome_system"] = {
                            "state": "reported",
                            "value": scs_val,
                            "ontology_curie": curie_map.get(scs_val.upper()),
                        }
                    if sleep_m:
                        hrs = float(sleep_m.group(1))
                        traits["total_sleep_hours_per_day"] = {
                            "state": "reported",
                            "value": str(hrs),
                            "numeric_value": hrs,
                            "unit": "h/day",
                        }
                    records.append(
                        {
                            "printed_name": sp_m.group(1),
                            "page_number": current_page,
                            "verbatim_quote": s[:280],
                            "signal_type": "primary",
                            "is_compilation": False,
                            "raw_confidence": 0.86,
                            "traits": traits,
                        }
                    )
        payload = {"records": records[:25]}
        return ModelResponse(
            provider_id=self.provider_id,
            provider_mode=self.provider_mode,
            model_id=self.model_id,
            raw_text=json.dumps(payload),
            parsed_json=payload,
            estimated_cost_usd=0.0,
        )


class KeychainSaveRequest(BaseModel):
    vendor: str
    api_key: str


class RoutingConfigRequest(BaseModel):
    budget_limit_usd: float | None = 25.0
    local_base_url: str = "http://127.0.0.1:8080/v1"
    local_model_id: str = "mlx-community/Qwen2.5-32B-Instruct-4bit"
    extractor_a: str = "demo_heuristic"
    extractor_b: str = "none"
    figure_vision: str = "none"
    cloud_models: dict[str, str] = Field(
        default_factory=lambda: {
            "anthropic": "claude-sonnet-4-20250514",
            "openai": "gpt-4.1",
            "gemini": "gemini-2.5-pro",
        }
    )


class ReviewRequest(BaseModel):
    reviewer_orcid: str
    action: str  # confirm | edit | reject | conflict
    updated_payload: dict[str, TraitValue] | None = None
    rationale: str = ""
    rulebook_feedback: str | None = None


class ProposalRequest(BaseModel):
    proposal_type: str  # missing_term | synonym | polysemy | hygiene_fix
    target_curie: str | None = None
    proposed_label: str
    rationale: str
    supporting_quote: str | None = None
    supporting_doi: str | None = None
    proposed_by: str = "curator"


class RulebookUpdateRequest(BaseModel):
    markdown_body: str
    actor: str = "curator"


class OpenAlexSearchRequest(BaseModel):
    query: str
    max_results: int = 15


class DeepResearchImportRequest(BaseModel):
    text: str
    source_label: str = "deep_research"


class FetchOARequest(BaseModel):
    doi: str
    title: str = ""
    oa_pdf_url: str | None = None


class ExtractDocumentRequest(BaseModel):
    use_demo_extractor: bool = False
    enable_dual_extraction: bool = True
    enable_figure_vision: bool = True


class EnqueueJobRequest(BaseModel):
    job_type: str  # batch_extract | batch_ocr | resolve_taxonomy
    document_shas: list[str] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)


class ResolveTaxonomyRequest(BaseModel):
    offline: bool = False
    kingdom: str | None = None
    limit: int = 200


class ExportReleaseRequest(BaseModel):
    verified_only: bool = False


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s or "project"


def create_app(
    *,
    data_dir: Path | str,
    snapshots_dir: Path | str | None = None,
    static_dir: Path | str | None = None,
) -> FastAPI:
    root = Path(data_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    db = Database.from_sqlite_path(root / "traittrawler.sqlite")
    db.init_schema()
    blobs = BlobStore(root / "blobs")
    releases_root = root / "releases"
    releases_root.mkdir(parents=True, exist_ok=True)
    vault = KeychainVault()
    writer = SingleWriter()

    repo_root = Path(__file__).resolve().parents[4]
    snap_dir = Path(snapshots_dir).expanduser().resolve() if snapshots_dir else (repo_root / "snapshots")
    ui_dir = Path(static_dir).expanduser().resolve() if static_dir else (repo_root / "frontend" / "public")

    routing_config_path = root / "routing_config.json"
    if routing_config_path.exists():
        try:
            routing_state = RoutingConfigRequest.model_validate_json(
                routing_config_path.read_text(encoding="utf-8")
            )
        except Exception:
            routing_state = RoutingConfigRequest()
    else:
        routing_state = RoutingConfigRequest()

    def _build_provider(kind: str) -> ModelProvider | None:
        if kind in {"none", ""}:
            return None
        if kind == "demo_heuristic":
            return _HeuristicDemoProvider()
        if kind == "local_mlx":
            return LocalOpenAIProvider(
                base_url=routing_state.local_base_url,
                model_id=routing_state.local_model_id,
            )
        if kind.startswith("cli_"):
            return OfficialCLIBridgeProvider(cli_kind=kind.removeprefix("cli_"))
        if kind.startswith("api_"):
            vendor = kind.removeprefix("api_")
            model_id = routing_state.cloud_models.get(vendor, "gpt-4.1")
            return CloudAPIProvider(vendor=vendor, model_id=model_id, vault=vault)
        raise HTTPException(status_code=400, detail=f"Unknown provider kind: {kind}")

    def _build_router(force_demo: bool = False) -> UniversalModelRouter:
        router = UniversalModelRouter(budget_limit_usd=routing_state.budget_limit_usd)
        if force_demo:
            router.assign(PipelineRole.EXTRACTOR_A, _HeuristicDemoProvider())
            return router
        prov_a = _build_provider(routing_state.extractor_a) or _HeuristicDemoProvider()
        router.assign(PipelineRole.EXTRACTOR_A, prov_a)
        prov_b = _build_provider(routing_state.extractor_b)
        if prov_b is not None:
            router.assign(PipelineRole.EXTRACTOR_B, prov_b)
        prov_v = _build_provider(routing_state.figure_vision)
        if prov_v is not None:
            router.assign(PipelineRole.FIGURE_VISION, prov_v)
        return router

    jobs = BackgroundJobManager(
        db=db,
        blob_store=blobs,
        data_dir=root,
        router_factory=_build_router,
    )

    def _load_project_ontology(snap: OntologySnapshot | None) -> OntologyGraph | None:
        if snap is None:
            return None
        return OntologyGraph.model_validate(snap.classes_json)

    app = FastAPI(title="TraitTrawler 2.0", version="2.0.0a2")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if ui_dir.exists():
        app.mount("/static", StaticFiles(directory=str(ui_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        idx = ui_dir / "index.html"
        if not idx.exists():
            return HTMLResponse("<h1>TraitTrawler 2.0 API Running</h1><p>UI assets not found.</p>")
        return HTMLResponse(idx.read_text(encoding="utf-8"))

    # -------------------- Compute & Model Hub --------------------
    @app.get("/api/compute/status")
    def compute_status() -> dict[str, Any]:
        hw = detect_local_hardware()
        clis = detect_installed_clis()
        local_probe = LocalOpenAIProvider(
            base_url=routing_state.local_base_url,
            model_id=routing_state.local_model_id,
        ).health_check()
        api_keys = {v: vault.has_key(v) for v in ("anthropic", "openai", "gemini", "openrouter")}
        builtin_snapshots = (
            sorted(p.name for p in snap_dir.iterdir() if p.is_dir()) if snap_dir.exists() else []
        )
        return {
            "hardware": hw.model_dump(),
            "apple_vision_ocr": AppleVisionOCR.is_available(),
            "local_server": local_probe.model_dump(),
            "subscription_clis": [c.model_dump() for c in clis],
            "keychain_api_keys": api_keys,
            "routing": routing_state.model_dump(),
            "builtin_snapshots": builtin_snapshots,
        }

    @app.post("/api/compute/keychain")
    def save_keychain_key(req: KeychainSaveRequest) -> dict[str, Any]:
        if req.vendor.lower() not in {"anthropic", "openai", "gemini", "openrouter"}:
            raise HTTPException(status_code=400, detail="Unsupported vendor.")
        if not req.api_key.strip():
            vault.delete_key(req.vendor)
            return {"status": "deleted", "vendor": req.vendor.lower()}
        vault.set_key(req.vendor, req.api_key)
        return {"status": "saved", "vendor": req.vendor.lower()}

    @app.post("/api/compute/routing")
    def update_routing(req: RoutingConfigRequest) -> dict[str, Any]:
        nonlocal routing_state
        routing_state = req
        routing_config_path.write_text(routing_state.model_dump_json(indent=2), encoding="utf-8")
        return {"status": "updated", "routing": routing_state.model_dump()}

    # -------------------- Projects & Ontology-First Bootstrap --------------------
    @app.post("/api/projects/preview-ontology")
    async def preview_ontology(
        builtin_snapshot: str = Form("toso-2026-05-18"),
        ols4_url: str = Form(""),
        ontology_file: UploadFile | None = File(None),
    ) -> dict[str, Any]:
        """Inspect an ontology's top-level branches & hygiene before compiling a project."""
        with tempfile.TemporaryDirectory() as tmpd:
            tmp_path = Path(tmpd)
            if ontology_file is not None and ontology_file.filename:
                ont_path = tmp_path / ontology_file.filename
                ont_path.write_bytes(await ontology_file.read())
                graph = load_ontology(ont_path)
            elif ols4_url.strip():
                graph = fetch_and_pin_ols4(ols4_url.strip(), tmp_path / "ols4_preview")
            else:
                cand_dir = snap_dir / builtin_snapshot.strip()
                if not cand_dir.exists():
                    raise HTTPException(status_code=404, detail=f"Snapshot {builtin_snapshot!r} not found.")
                graph = load_ontology(cand_dir)

        defaults = set(select_default_trait_roots(graph))
        hygiene = audit_ontology_hygiene(graph)
        branches = []
        for root_term in graph.root_terms():
            desc_terms = graph.descendants_of(root_term.curie)
            branches.append(
                {
                    "curie": root_term.curie,
                    "label": root_term.label or root_term.curie,
                    "definition": root_term.definition,
                    "descendant_count": len(desc_terms),
                    "default_selected": root_term.curie in defaults,
                }
            )
        return {
            "ontology_id": graph.ontology_id,
            "title": graph.title,
            "version_label": graph.version_label,
            "class_count": len(graph.terms),
            "branches": branches,
            "hygiene_report": hygiene.model_dump(),
        }

    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        with db.session() as sess:
            projects = sess.execute(select(Project).order_by(desc(Project.created_at))).scalars().all()
            out = []
            for p in projects:
                rec_cnt = sess.execute(
                    select(func.count()).select_from(CanonicalRecord).where(CanonicalRecord.project_id == p.id)
                ).scalar_one()
                ver_cnt = sess.execute(
                    select(func.count())
                    .select_from(CanonicalRecord)
                    .where(
                        CanonicalRecord.project_id == p.id,
                        CanonicalRecord.dwc_verification_status == "ValidatedByHuman",
                    )
                ).scalar_one()
                doc_cnt = sess.execute(
                    select(func.count()).select_from(Document).where(Document.project_id == p.id)
                ).scalar_one()
                out.append(
                    {
                        "id": p.id,
                        "slug": p.slug,
                        "name": p.name,
                        "clade_scope": p.clade_scope,
                        "trait_description": p.trait_description,
                        "record_count": rec_cnt,
                        "verified_count": ver_cnt,
                        "document_count": doc_cnt,
                        "created_at": p.created_at.isoformat(),
                    }
                )
            return out

    @app.post("/api/projects/bootstrap")
    async def bootstrap_project(
        name: str = Form(...),
        clade_scope: str = Form("Eukaryota"),
        trait_description: str = Form(""),
        builtin_snapshot: str = Form("toso-2026-05-18"),
        ols4_url: str = Form(""),
        selected_roots_json: str = Form(""),
        import_legacy_rows: bool = Form(True),
        legacy_row_limit: int = Form(250),
        ontology_file: UploadFile | None = File(None),
        spreadsheet_file: UploadFile | None = File(None),
    ) -> dict[str, Any]:
        slug_base = _slugify(name)
        selected_roots: list[str] | None = None
        if selected_roots_json.strip():
            parsed_roots = json.loads(selected_roots_json)
            if isinstance(parsed_roots, list) and parsed_roots:
                selected_roots = [str(x) for x in parsed_roots]

        with tempfile.TemporaryDirectory() as tmpd:
            tmp_path = Path(tmpd)
            if ontology_file is not None and ontology_file.filename:
                ont_path = tmp_path / ontology_file.filename
                ont_path.write_bytes(await ontology_file.read())
                graph = load_ontology(ont_path)
            elif ols4_url.strip():
                dest = root / "pinned_ontologies" / f"{slug_base}_ols4"
                graph = fetch_and_pin_ols4(ols4_url.strip(), dest)
            elif builtin_snapshot.strip():
                cand_dir = snap_dir / builtin_snapshot.strip()
                if not cand_dir.exists():
                    raise HTTPException(status_code=404, detail=f"Snapshot {builtin_snapshot!r} not found.")
                graph = load_ontology(cand_dir)
            else:
                raise HTTPException(status_code=400, detail="Provide a built-in snapshot, OLS4 URL, or ontology file.")

            ss_profile = None
            ss_temp_path: Path | None = None
            extra_slots: list[dict[str, Any]] = []
            if spreadsheet_file is not None and spreadsheet_file.filename:
                ss_temp_path = tmp_path / spreadsheet_file.filename
                ss_temp_path.write_bytes(await spreadsheet_file.read())
                ss_profile = profile_spreadsheet(ss_temp_path, ontology=graph)
                for col in ss_profile.columns:
                    if col.inferred_role in {"numeric_trait", "categorical_trait"}:
                        slot_spec: dict[str, Any] = {
                            "name": col.name,
                            "value_kind": "numeric" if col.inferred_role == "numeric_trait" else "string",
                            "ontology_curie": col.suggested_ontology_curies[0] if col.suggested_ontology_curies else None,
                        }
                        if col.numeric_min is not None and col.numeric_max is not None:
                            slot_spec["min"] = col.numeric_min
                            slot_spec["max"] = col.numeric_max
                        extra_slots.append(slot_spec)

            compiled = compile_linkml_from_ontology(
                graph,
                project_slug=slug_base,
                selected_root_curies=selected_roots,
                extra_slots=extra_slots,
            )

            with db.session() as sess:
                slug = slug_base
                suffix = 2
                while sess.execute(select(Project).where(Project.slug == slug)).scalar_one_or_none() is not None:
                    slug = f"{slug_base}-{suffix}"
                    suffix += 1

                proj = Project(
                    slug=slug,
                    name=name.strip(),
                    clade_scope=clade_scope.strip() or "Eukaryota",
                    trait_description=trait_description.strip() or graph.title,
                )
                sess.add(proj)
                sess.flush()

                snap_row = OntologySnapshot(
                    project_id=proj.id,
                    ontology_id=graph.ontology_id,
                    title=graph.title,
                    source_uri=graph.source_uri,
                    source_format=graph.source_format,
                    version_label=graph.version_label,
                    content_sha256=graph.content_sha256,
                    class_count=len(graph.terms),
                    property_count=len(graph.properties),
                    classes_json=graph.model_dump(mode="json"),
                    hygiene_audit_json=compiled.hygiene_report.model_dump(mode="json"),
                )
                sess.add(snap_row)
                sess.flush()

                sess.add(
                    SchemaVersion(
                        project_id=proj.id,
                        version="1.0.0",
                        ontology_snapshot_id=snap_row.id,
                        linkml_yaml=compiled.linkml_yaml,
                        json_schema=compiled.json_schema,
                        content_sha256=compiled.content_sha256,
                        is_active=True,
                    )
                )
                sess.add(
                    RulebookVersion(
                        project_id=proj.id,
                        version="1.0.0",
                        markdown_body=compiled.rulebook_markdown,
                        rules_json=compiled.rulebook_rules,
                        gate_status="active",
                    )
                )

                legacy_summary = None
                if (
                    ss_temp_path is not None
                    and ss_profile is not None
                    and import_legacy_rows
                    and ss_profile.detected_taxon_column
                ):
                    trait_cols = [
                        c.name for c in ss_profile.columns if c.inferred_role in {"numeric_trait", "categorical_trait"}
                    ]
                    cite_col = next((c for c in ss_profile.detected_citation_columns if "doi" not in c.lower()), None)
                    doi_col = next((c for c in ss_profile.detected_citation_columns if "doi" in c.lower()), None)
                    ls = import_legacy_spreadsheet(
                        sess,
                        project_id=proj.id,
                        spreadsheet_path=ss_temp_path,
                        taxon_column=ss_profile.detected_taxon_column,
                        trait_columns=trait_cols,
                        citation_column=cite_col,
                        doi_column=doi_col,
                        ontology=graph,
                        writer=writer,
                        limit=legacy_row_limit if legacy_row_limit > 0 else None,
                    )
                    legacy_summary = ls.__dict__

                return {
                    "project_id": proj.id,
                    "slug": proj.slug,
                    "name": proj.name,
                    "ontology_id": graph.ontology_id,
                    "class_count": len(graph.terms),
                    "compiled_slot_count": len(compiled.slots),
                    "hygiene_report": compiled.hygiene_report.model_dump(),
                    "spreadsheet_profile": ss_profile.model_dump() if ss_profile else None,
                    "legacy_import": legacy_summary,
                }

    @app.get("/api/projects/{project_id}/overview")
    def project_overview(project_id: str) -> dict[str, Any]:
        with db.session() as sess:
            proj = sess.get(Project, project_id)
            if proj is None:
                raise HTTPException(status_code=404, detail="Project not found.")
            snap = sess.execute(
                select(OntologySnapshot)
                .where(OntologySnapshot.project_id == project_id)
                .order_by(desc(OntologySnapshot.pinned_at))
                .limit(1)
            ).scalar_one_or_none()
            schema = sess.execute(
                select(SchemaVersion)
                .where(SchemaVersion.project_id == project_id, SchemaVersion.is_active.is_(True))
                .limit(1)
            ).scalar_one_or_none()
            rbs = sess.execute(
                select(RulebookVersion)
                .where(RulebookVersion.project_id == project_id)
                .order_by(desc(RulebookVersion.created_at))
            ).scalars().all()
            rb = rbs[0] if rbs else None
            proposals = sess.execute(
                select(OntologyProposal)
                .where(OntologyProposal.project_id == project_id)
                .order_by(desc(OntologyProposal.created_at))
            ).scalars().all()
            audit_tail = sess.execute(
                select(AuditEvent)
                .where(AuditEvent.project_id == project_id)
                .order_by(desc(AuditEvent.seq))
                .limit(25)
            ).scalars().all()

            return {
                "project": {
                    "id": proj.id,
                    "slug": proj.slug,
                    "name": proj.name,
                    "clade_scope": proj.clade_scope,
                    "trait_description": proj.trait_description,
                },
                "ontology_snapshot": (
                    {
                        "id": snap.id,
                        "ontology_id": snap.ontology_id,
                        "title": snap.title,
                        "version_label": snap.version_label,
                        "content_sha256": snap.content_sha256,
                        "class_count": snap.class_count,
                        "property_count": snap.property_count,
                        "hygiene_audit": snap.hygiene_audit_json,
                    }
                    if snap
                    else None
                ),
                "schema": (
                    {
                        "version": schema.version,
                        "content_sha256": schema.content_sha256,
                        "linkml_yaml": schema.linkml_yaml,
                    }
                    if schema
                    else None
                ),
                "rulebook": (
                    {
                        "id": rb.id,
                        "version": rb.version,
                        "version_count": len(rbs),
                        "gate_status": rb.gate_status,
                        "markdown_body": rb.markdown_body,
                        "slots": rb.rules_json.get("slots", []),
                    }
                    if rb
                    else None
                ),
                "proposals": [
                    {
                        "id": pr.id,
                        "proposal_type": pr.proposal_type,
                        "target_curie": pr.target_curie,
                        "proposed_label": pr.proposed_label,
                        "rationale": pr.rationale,
                        "supporting_quote": pr.supporting_quote,
                        "supporting_doi": pr.supporting_doi,
                        "status": pr.status,
                    }
                    for pr in proposals
                ],
                "audit_events": [
                    {
                        "seq": ev.seq,
                        "event_type": ev.event_type,
                        "actor": ev.actor,
                        "entity_type": ev.entity_type,
                        "entity_id": ev.entity_id,
                        "event_hash": ev.event_hash[:12],
                        "created_at": ev.created_at.isoformat(),
                    }
                    for ev in audit_tail
                ],
            }

    @app.post("/api/projects/{project_id}/rulebook")
    def save_new_rulebook_version(project_id: str, req: RulebookUpdateRequest) -> dict[str, Any]:
        with db.session() as sess:
            if sess.get(Project, project_id) is None:
                raise HTTPException(status_code=404, detail="Project not found.")
            existing = sess.execute(
                select(RulebookVersion)
                .where(RulebookVersion.project_id == project_id)
                .order_by(desc(RulebookVersion.created_at))
            ).scalars().all()
            next_minor = len(existing)
            new_ver = f"1.{next_minor}.0"
            prev_rules = existing[0].rules_json if existing else {}
            rb = RulebookVersion(
                project_id=project_id,
                version=new_ver,
                markdown_body=req.markdown_body,
                rules_json=prev_rules,
                gate_status="active",
            )
            sess.add(rb)
            sess.flush()
            writer._append_audit(
                sess,
                project_id=project_id,
                event_type="rulebook_version_saved",
                actor=req.actor,
                entity_type="rulebook_version",
                entity_id=rb.id,
                payload={"version": new_ver, "chars": len(req.markdown_body)},
            )
            return {"id": rb.id, "version": new_ver}

    @app.post("/api/projects/{project_id}/ontology-proposals")
    def create_ontology_proposal(project_id: str, req: ProposalRequest) -> dict[str, Any]:
        with db.session() as sess:
            if sess.get(Project, project_id) is None:
                raise HTTPException(status_code=404, detail="Project not found.")
            p = OntologyProposal(
                project_id=project_id,
                proposal_type=req.proposal_type,
                target_curie=req.target_curie,
                proposed_label=req.proposed_label,
                rationale=req.rationale,
                supporting_quote=req.supporting_quote,
                supporting_doi=req.supporting_doi,
                proposed_by=req.proposed_by,
            )
            sess.add(p)
            sess.flush()
            return {"id": p.id, "status": p.status}

    @app.get("/api/projects/{project_id}/ontology-maintainer-bundle")
    def export_ontology_maintainer_bundle(
        project_id: str,
        download: str | None = Query(None, description="Optional: markdown | robot"),
    ) -> Any:
        with db.session() as sess:
            try:
                bundle = build_ontology_maintainer_bundle(sess, project_id=project_id)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            if download == "markdown":
                return Response(
                    content=bundle["github_issue_markdown"],
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{bundle["ontology_id"] or "ontology"}_maintainer_issue.md"'},
                )
            if download == "robot":
                return Response(
                    content=bundle["robot_template_tsv"],
                    media_type="text/tab-separated-values; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{bundle["ontology_id"] or "ontology"}_robot_template.tsv"'},
                )
            return bundle

    # -------------------- Corpus, Multi-PDF Upload, OCR, Taxonomy & Jobs --------------------
    @app.get("/api/projects/{project_id}/documents")
    def list_documents(project_id: str) -> list[dict[str, Any]]:
        with db.session() as sess:
            docs = sess.execute(
                select(Document)
                .where(Document.project_id == project_id)
                .order_by(desc(Document.ingested_at))
            ).scalars().all()
            out = []
            for d in docs:
                claim_cnt = sess.execute(
                    select(func.count(func.distinct(EvidenceAnchor.record_id))).where(
                        EvidenceAnchor.document_sha256 == d.sha256
                    )
                ).scalar_one()
                out.append(
                    {
                        "sha256": d.sha256,
                        "original_filename": d.original_filename,
                        "page_count": d.page_count,
                        "doi": d.doi,
                        "expected_title": d.expected_title,
                        "extracted_title": d.extracted_title,
                        "mismatch_status": d.mismatch_status,
                        "mismatch_score": d.mismatch_score,
                        "ocr_required": d.ocr_required,
                        "claim_count": claim_cnt,
                        "ingested_at": d.ingested_at.isoformat(),
                    }
                )
            return out

    @app.post("/api/projects/{project_id}/documents/upload")
    async def upload_pdf(
        project_id: str,
        file: UploadFile = File(...),
        expected_doi: str = Form(""),
        expected_title: str = Form(""),
    ) -> dict[str, Any]:
        if not file.filename or not file.filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Please upload a .pdf file.")
        raw = await file.read()
        with tempfile.TemporaryDirectory() as tmpd:
            tmp_pdf = Path(tmpd) / file.filename
            tmp_pdf.write_bytes(raw)
            with db.session() as sess:
                if sess.get(Project, project_id) is None:
                    raise HTTPException(status_code=404, detail="Project not found.")
                doc = ingest_pdf_into_db(
                    sess,
                    blob_store=blobs,
                    project_id=project_id,
                    pdf_path=tmp_pdf,
                    expected_doi=expected_doi.strip() or None,
                    expected_title=expected_title.strip() or None,
                )
                return {
                    "sha256": doc.sha256,
                    "original_filename": doc.original_filename,
                    "page_count": doc.page_count,
                    "extracted_title": doc.extracted_title,
                    "mismatch_status": doc.mismatch_status,
                    "mismatch_score": doc.mismatch_score,
                    "ocr_required": doc.ocr_required,
                }

    @app.post("/api/projects/{project_id}/documents/upload-batch")
    async def upload_pdf_batch(
        project_id: str,
        files: list[UploadFile] = File(...),
    ) -> dict[str, Any]:
        """Drag-and-drop multi-PDF batch uploader with SHA-256 deduplication and OCR flagging."""
        ingested: list[dict[str, Any]] = []
        skipped: list[str] = []
        with tempfile.TemporaryDirectory() as tmpd:
            tmp_dir = Path(tmpd)
            with db.session() as sess:
                if sess.get(Project, project_id) is None:
                    raise HTTPException(status_code=404, detail="Project not found.")
                for f in files:
                    if not f.filename or not f.filename.lower().endswith(".pdf"):
                        skipped.append(f.filename or "unnamed")
                        continue
                    tmp_pdf = tmp_dir / Path(f.filename).name
                    tmp_pdf.write_bytes(await f.read())
                    doc = ingest_pdf_into_db(
                        sess,
                        blob_store=blobs,
                        project_id=project_id,
                        pdf_path=tmp_pdf,
                    )
                    ingested.append(
                        {
                            "sha256": doc.sha256,
                            "original_filename": doc.original_filename,
                            "page_count": doc.page_count,
                            "ocr_required": doc.ocr_required,
                        }
                    )
        return {"ingested_count": len(ingested), "skipped": skipped, "documents": ingested}

    @app.post("/api/projects/{project_id}/documents/{sha256}/ocr")
    def api_run_ocr(project_id: str, sha256: str) -> dict[str, Any]:
        with db.session() as sess:
            try:
                pages = run_ocr_on_document(
                    sess,
                    blob_store=blobs,
                    document_sha256=sha256,
                    cache_dir=root / "bin",
                )
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "document_sha256": sha256,
                "pages_ocr_processed": len(pages),
                "total_chars": sum(len(p.clean_text) for p in pages),
            }

    @app.post("/api/projects/{project_id}/resolve-taxonomy")
    def api_resolve_taxonomy(project_id: str, req: ResolveTaxonomyRequest) -> dict[str, Any]:
        resolver = TaxonomyResolver(cache_path=root / "taxonomy_cache.json", offline=req.offline)
        with db.session() as sess:
            summary = resolve_project_records_taxonomy(
                sess,
                project_id=project_id,
                resolver=resolver,
                kingdom=req.kingdom,
                limit=req.limit,
            )
            return summary.__dict__

    @app.post("/api/projects/{project_id}/jobs")
    def api_enqueue_job(project_id: str, req: EnqueueJobRequest) -> dict[str, Any]:
        if req.job_type not in {"batch_extract", "batch_ocr", "resolve_taxonomy"}:
            raise HTTPException(status_code=400, detail=f"Unsupported job_type: {req.job_type}")
        return jobs.enqueue(
            project_id=project_id,
            job_type=req.job_type,
            document_shas=req.document_shas,
            options=req.options,
        )

    @app.get("/api/projects/{project_id}/jobs")
    def api_list_jobs(project_id: str) -> list[dict[str, Any]]:
        with db.session() as sess:
            rows = sess.execute(
                select(PipelineJob)
                .where(PipelineJob.project_id == project_id)
                .order_by(desc(PipelineJob.created_at))
                .limit(25)
            ).scalars().all()
            return [jobs.serialize_job(j) for j in rows]

    @app.post("/api/jobs/{job_id}/pause")
    def api_pause_job(job_id: str) -> dict[str, Any]:
        try:
            return jobs.pause(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/resume")
    def api_resume_job(job_id: str) -> dict[str, Any]:
        try:
            return jobs.resume(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/jobs/{job_id}/cancel")
    def api_cancel_job(job_id: str) -> dict[str, Any]:
        try:
            return jobs.cancel(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/projects/{project_id}/jobs/stream")
    async def api_stream_jobs(project_id: str) -> StreamingResponse:
        """Live Server-Sent Events stream of background job progress."""

        async def _gen() -> AsyncIterator[str]:
            last_payload = ""
            for _ in range(180):  # ~3 min max stream cycle before clean client reconnect
                with db.session() as sess:
                    rows = sess.execute(
                        select(PipelineJob)
                        .where(PipelineJob.project_id == project_id)
                        .order_by(desc(PipelineJob.created_at))
                        .limit(10)
                    ).scalars().all()
                    payload = json.dumps([jobs.serialize_job(j) for j in rows])
                if payload != last_payload:
                    yield f"data: {payload}\n\n"
                    last_payload = payload
                await asyncio.sleep(1.0)

        return StreamingResponse(_gen(), media_type="text/event-stream")

    @app.post("/api/projects/{project_id}/search/openalex")
    def api_search_openalex(project_id: str, req: OpenAlexSearchRequest) -> dict[str, Any]:
        results = search_openalex(req.query, max_results=req.max_results)
        return {"count": len(results), "candidates": [c.model_dump() for c in results]}

    @app.post("/api/projects/{project_id}/leads/deep-research")
    def api_import_deep_research(project_id: str, req: DeepResearchImportRequest) -> dict[str, Any]:
        leads = import_deep_research_report(req.text, source_label=req.source_label)
        return {"count": len(leads), "candidates": [c.model_dump() for c in leads]}

    @app.post("/api/projects/{project_id}/documents/fetch-oa")
    def api_fetch_oa(project_id: str, req: FetchOARequest) -> dict[str, Any]:
        cand = LiteratureCandidate(doi=req.doi, title=req.title or req.doi, oa_pdf_url=req.oa_pdf_url)
        pdf_bytes, src, errs = fetch_oa_pdf_cascade(cand)
        if not pdf_bytes:
            return {"status": "not_found", "errors": errs}
        with tempfile.TemporaryDirectory() as tmpd:
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", req.doi)[:60]
            tmp_pdf = Path(tmpd) / f"{safe}.pdf"
            tmp_pdf.write_bytes(pdf_bytes)
            with db.session() as sess:
                doc = ingest_pdf_into_db(
                    sess,
                    blob_store=blobs,
                    project_id=project_id,
                    pdf_path=tmp_pdf,
                    expected_doi=req.doi,
                    expected_title=req.title or None,
                )
                return {
                    "status": "ingested",
                    "source": src,
                    "sha256": doc.sha256,
                    "page_count": doc.page_count,
                    "mismatch_status": doc.mismatch_status,
                }

    @app.post("/api/projects/{project_id}/documents/{sha256}/extract")
    def api_extract_document(
        project_id: str,
        sha256: str,
        req: ExtractDocumentRequest,
    ) -> dict[str, Any]:
        with db.session() as sess:
            snap = sess.execute(
                select(OntologySnapshot)
                .where(OntologySnapshot.project_id == project_id)
                .order_by(desc(OntologySnapshot.pinned_at))
                .limit(1)
            ).scalar_one_or_none()
            ont = _load_project_ontology(snap)
            router = _build_router(force_demo=req.use_demo_extractor)
            tax = TaxonomyResolver(cache_path=root / "taxonomy_cache.json", offline=req.use_demo_extractor)
            runner = HookRunner(extra_hooks=DEFAULT_DOMAIN_HOOKS)
            cal, _ = fit_project_calibrator(sess, project_id)
            outcomes = run_document_extraction_pipeline(
                sess,
                project_id=project_id,
                document_sha256=sha256,
                router=router,
                ontology=ont,
                taxonomy=tax,
                hook_runner=runner,
                writer=writer,
                blob_store=blobs,
                calibrator=cal,
                enable_dual_extraction=req.enable_dual_extraction,
                enable_figure_vision=req.enable_figure_vision,
            )
            return {
                "document_sha256": sha256,
                "records_committed": len(outcomes),
                "total_cost_usd": router.total_spent_usd,
                "outcomes": [
                    {
                        "record_id": o.record_id,
                        "curation_status": o.curation_status.value,
                        "hard_failures": [h.reason for h in o.hard_failures],
                        "soft_warnings": [s.reason for s in o.soft_warnings],
                    }
                    for o in outcomes
                ],
            }

    # -------------------- PDF Streaming, Highlight Renderer & Figure Crops --------------------
    @app.get("/api/documents/{sha256}/pdf")
    def stream_pdf(sha256: str) -> FileResponse:
        with db.session() as sess:
            doc = sess.get(Document, sha256)
            if doc is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            path = blobs.resolve(doc.blob_relpath, verify_sha256=doc.sha256)
            return FileResponse(path, media_type="application/pdf", filename=doc.original_filename)

    @app.get("/api/blobs/{relpath:path}")
    def stream_blob(relpath: str) -> FileResponse:
        try:
            path = blobs.resolve(relpath)
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path)

    @app.get("/api/documents/{sha256}/page/{page_num}/render")
    def render_highlighted_page(
        sha256: str,
        page_num: int,
        bboxes: str = Query("", description="JSON list of [x0,y0,x1,y1] highlight boxes"),
        dpi: int = Query(150, ge=72, le=300),
    ) -> Response:
        with db.session() as sess:
            doc_row = sess.get(Document, sha256)
            if doc_row is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            path = blobs.resolve(doc_row.blob_relpath)

        pdf = pymupdf.open(path)
        try:
            if page_num < 1 or page_num > len(pdf):
                raise HTTPException(status_code=400, detail=f"Page {page_num} out of range (1..{len(pdf)}).")
            page = pdf[page_num - 1]
            if bboxes.strip():
                try:
                    box_list = json.loads(bboxes)
                    if isinstance(box_list, list):
                        shape = page.new_shape()
                        for b in box_list:
                            if isinstance(b, list) and len(b) == 4:
                                shape.draw_rect(pymupdf.Rect(*b))
                        shape.finish(color=(0.95, 0.65, 0.0), fill=(1.0, 0.94, 0.35), fill_opacity=0.45, width=1.5)
                        shape.commit()
                except Exception:
                    pass
            pix = page.get_pixmap(dpi=dpi)
            return Response(content=pix.tobytes("png"), media_type="image/png")
        finally:
            pdf.close()

    # -------------------- Verification Workbench & Records --------------------
    @app.get("/api/projects/{project_id}/records")
    def list_records(
        project_id: str,
        status: str | None = None,
        verification: str | None = None,
        search: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        with db.session() as sess:
            stmt = select(CanonicalRecord).where(CanonicalRecord.project_id == project_id)
            if status:
                stmt = stmt.where(CanonicalRecord.curation_status == status)
            if verification:
                stmt = stmt.where(CanonicalRecord.dwc_verification_status == verification)
            if search:
                q = f"%{search.strip()}%"
                stmt = stmt.where(
                    CanonicalRecord.printed_name.ilike(q) | CanonicalRecord.primary_doi.ilike(q)
                )
            rows = sess.execute(stmt.order_by(desc(CanonicalRecord.updated_at)).limit(limit)).scalars().all()
            out = []
            for r in rows:
                anchors = sess.execute(
                    select(EvidenceAnchor).where(EvidenceAnchor.record_id == r.id)
                ).scalars().all()
                hooks = sess.execute(
                    select(ValidationResult).where(ValidationResult.record_id == r.id)
                ).scalars().all()
                reviews = sess.execute(
                    select(CurationReview)
                    .where(CurationReview.record_id == r.id)
                    .order_by(desc(CurationReview.reviewed_at))
                ).scalars().all()
                raws = sess.execute(
                    select(RawClaim).where(RawClaim.record_id == r.id)
                ).scalars().all()
                out.append(
                    {
                        "id": r.id,
                        "printed_name": r.printed_name,
                        "canonical_species": r.canonical_species,
                        "subspecies": r.subspecies,
                        "ncbi_taxid": r.ncbi_taxid,
                        "gbif_usage_key": r.gbif_usage_key,
                        "taxon_resolution_status": r.taxon_resolution_status,
                        "trait_payload": r.trait_payload,
                        "signal_type": r.signal_type,
                        "curation_status": r.curation_status,
                        "is_compilation": r.is_compilation,
                        "primary_doi": r.primary_doi,
                        "primary_citation": r.primary_citation,
                        "calibrated_confidence": r.calibrated_confidence,
                        "confidence_tier": r.confidence_tier,
                        "dwc_basis_of_record": r.dwc_basis_of_record,
                        "dwc_verification_status": r.dwc_verification_status,
                        "pav_curated_by": r.pav_curated_by,
                        "notes": r.notes,
                        "evidence_anchors": [
                            {
                                "id": a.id,
                                "document_sha256": a.document_sha256,
                                "page_number": a.page_number,
                                "verbatim_quote": a.verbatim_quote,
                                "context_before_10w": a.context_before_10w,
                                "context_after_10w": a.context_after_10w,
                                "bbox_json": a.bbox_json,
                                "crop_blob_path": a.crop_blob_path,
                                "grounding_mode": a.grounding_mode,
                                "grounding_score": a.grounding_score,
                            }
                            for a in anchors
                        ],
                        "raw_claims": [
                            {
                                "id": rc.id,
                                "extractor_role": rc.extractor_role,
                                "model_id": rc.model_id,
                                "printed_name": rc.printed_name,
                                "page_number": rc.page_number,
                                "verbatim_quote": rc.verbatim_quote,
                                "trait_payload": rc.trait_payload,
                                "raw_confidence": rc.raw_confidence,
                            }
                            for rc in raws
                        ],
                        "validation_results": [
                            {
                                "hook_name": h.hook_name,
                                "severity": h.severity,
                                "verdict": h.verdict,
                                "reason": h.reason,
                            }
                            for h in hooks
                        ],
                        "reviews": [
                            {
                                "reviewer_orcid": rv.reviewer_orcid,
                                "action": rv.action,
                                "rationale": rv.rationale,
                                "rulebook_feedback": rv.rulebook_feedback,
                                "reviewed_at": rv.reviewed_at.isoformat(),
                            }
                            for rv in reviews
                        ],
                    }
                )
            return out

    @app.post("/api/records/{record_id}/review")
    def submit_human_review(record_id: str, req: ReviewRequest) -> dict[str, Any]:
        with db.session() as sess:
            try:
                rec = writer.apply_human_review(
                    sess,
                    record_id=record_id,
                    reviewer_orcid=req.reviewer_orcid,
                    action=req.action,
                    updated_payload=req.updated_payload,
                    rationale=req.rationale,
                    rulebook_feedback=req.rulebook_feedback,
                )
            except WritePolicyError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return {
                "record_id": rec.id,
                "curation_status": rec.curation_status,
                "dwc_verification_status": rec.dwc_verification_status,
                "pav_curated_by": rec.pav_curated_by,
            }

    # -------------------- Quality / Compliance Lab & Exports --------------------
    @app.get("/api/projects/{project_id}/compliance")
    def compliance_dashboard(project_id: str) -> dict[str, Any]:
        with db.session() as sess:
            recs = sess.execute(
                select(CanonicalRecord).where(CanonicalRecord.project_id == project_id)
            ).scalars().all()
            total = len(recs)
            by_status: dict[str, int] = {}
            by_verif: dict[str, int] = {}
            by_signal: dict[str, int] = {}
            with_citation = 0
            with_grounded_anchor = 0
            with_ncbi = 0

            for r in recs:
                by_status[r.curation_status] = by_status.get(r.curation_status, 0) + 1
                by_verif[r.dwc_verification_status] = by_verif.get(r.dwc_verification_status, 0) + 1
                by_signal[r.signal_type] = by_signal.get(r.signal_type, 0) + 1
                if (r.primary_doi or "").strip() or (r.primary_citation or "").strip():
                    with_citation += 1
                if r.ncbi_taxid is not None:
                    with_ncbi += 1
                anch = sess.execute(
                    select(EvidenceAnchor).where(EvidenceAnchor.record_id == r.id)
                ).scalars().all()
                if any(a.grounding_mode not in {"failed", "legacy_unverified"} for a in anch):
                    with_grounded_anchor += 1

            hooks = sess.execute(
                select(ValidationResult)
                .join(CanonicalRecord, ValidationResult.record_id == CanonicalRecord.id)
                .where(CanonicalRecord.project_id == project_id)
            ).scalars().all()
            hook_summary: dict[str, dict[str, int]] = {}
            for h in hooks:
                bucket = hook_summary.setdefault(h.hook_name, {"pass": 0, "fail": 0})
                bucket[h.verdict] = bucket.get(h.verdict, 0) + 1

            _, cal_metrics = fit_project_calibrator(sess, project_id)
            runs = sess.execute(
                select(ExtractionRun).where(ExtractionRun.project_id == project_id)
            ).scalars().all()
            telemetry = {
                "run_count": len(runs),
                "total_prompt_tokens": sum(r.prompt_tokens for r in runs),
                "total_completion_tokens": sum(r.completion_tokens for r in runs),
                "total_estimated_cost_usd": round(sum(r.estimated_cost_usd for r in runs), 5),
            }

            return {
                "total_records": total,
                "by_curation_status": by_status,
                "by_verification_status": by_verif,
                "by_signal_type": by_signal,
                "citation_compliance_rate": round(with_citation / total, 4) if total else 1.0,
                "quote_grounding_rate": round(with_grounded_anchor / total, 4) if total else 1.0,
                "ncbi_taxid_rate": round(with_ncbi / total, 4) if total else 1.0,
                "hook_summary": hook_summary,
                "calibration": cal_metrics.__dict__ if cal_metrics else None,
                "telemetry": telemetry,
            }

    @app.post("/api/projects/{project_id}/export")
    def export_release(project_id: str, req: ExportReleaseRequest) -> dict[str, Any]:
        with db.session() as sess:
            proj = sess.get(Project, project_id)
            if proj is None:
                raise HTTPException(status_code=404, detail="Project not found.")
            tag = f"{proj.slug}_{'verified' if req.verified_only else 'full'}"
            bundle = build_release_bundle(
                sess,
                project_id=project_id,
                output_dir=releases_root / tag,
                verified_only=req.verified_only,
            )
            return {
                "release_tag": tag,
                "record_count": bundle.record_count,
                "files": {
                    k: f"/api/releases/{tag}/{p.name}"
                    for k, p in bundle.files.items()
                },
                "manifest_url": f"/api/releases/{tag}/{bundle.manifest_path.name}",
            }

    @app.get("/api/releases/{tag}/{filename}")
    def download_release_file(tag: str, filename: str) -> FileResponse:
        target = (releases_root / tag / filename).resolve()
        if not str(target).startswith(str(releases_root.resolve())) or not target.exists():
            raise HTTPException(status_code=404, detail="Release file not found.")
        return FileResponse(target, filename=filename)

    return app

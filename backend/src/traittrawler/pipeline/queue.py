"""Embedded SQLite-backed background job queue with Pause, Resume, Cancel, and Quota-Aware Pacing."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import desc, select

from traittrawler.bootstrap.ontology_loader import OntologyGraph
from traittrawler.core.blobs import BlobStore
from traittrawler.core.db import Database
from traittrawler.core.models import Document, OntologySnapshot, PipelineJob
from traittrawler.core.writer import SingleWriter
from traittrawler.grounding.taxonomy import TaxonomyResolver, resolve_project_records_taxonomy
from traittrawler.ingest.ocr import run_ocr_on_document
from traittrawler.pipeline.extractors import run_document_extraction_pipeline
from traittrawler.providers.base import BudgetExceededError, QuotaExceededError
from traittrawler.providers.router import UniversalModelRouter
from traittrawler.validation.calibration import fit_project_calibrator
from traittrawler.validation.hooks import DEFAULT_DOMAIN_HOOKS, HookRunner


def _ts() -> str:
    return datetime.now(UTC).strftime("%H:%M:%S")


class BackgroundJobManager:
    """Runs persistent batch extraction, Apple Vision OCR, and taxonomy resolution in background threads."""

    def __init__(
        self,
        *,
        db: Database,
        blob_store: BlobStore,
        data_dir: Path,
        router_factory: Callable[[bool], UniversalModelRouter],
    ) -> None:
        self.db = db
        self.blob_store = blob_store
        self.data_dir = data_dir
        self.router_factory = router_factory
        self._lock = threading.Lock()
        self._signals: dict[str, str] = {}  # job_id -> "run" | "pause" | "cancel"
        self._threads: dict[str, threading.Thread] = {}

    def serialize_job(self, job: PipelineJob) -> dict[str, Any]:
        return {
            "id": job.id,
            "project_id": job.project_id,
            "job_type": job.job_type,
            "status": job.status,
            "total_items": job.total_items,
            "completed_items": job.completed_items,
            "failed_items": job.failed_items,
            "records_committed": job.records_committed,
            "estimated_cost_usd": round(job.estimated_cost_usd, 5),
            "current_item": job.current_item,
            "last_error": job.last_error,
            "log_lines": list(job.log_lines or [])[-40:],
            "created_at": job.created_at.isoformat(),
            "updated_at": job.updated_at.isoformat(),
        }

    def enqueue(
        self,
        *,
        project_id: str,
        job_type: str,
        document_shas: list[str] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        opts = dict(options or {})
        with self.db.session() as sess:
            shas = list(document_shas or [])
            if job_type in {"batch_extract", "batch_ocr"} and not shas:
                stmt = select(Document.sha256).where(Document.project_id == project_id)
                if job_type == "batch_ocr":
                    stmt = stmt.where(Document.ocr_required.is_(True))
                shas = list(sess.execute(stmt).scalars().all())

            total = len(shas) if job_type in {"batch_extract", "batch_ocr"} else 1
            job = PipelineJob(
                project_id=project_id,
                job_type=job_type,
                status="queued",
                document_shas=shas,
                options_json=opts,
                total_items=total,
                log_lines=[f"[{_ts()}] Enqueued {job_type} ({total} item(s))."],
            )
            sess.add(job)
            sess.flush()
            job_id = job.id
            snap = self.serialize_job(job)

        self._start_worker(job_id)
        return snap

    def pause(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            self._signals[job_id] = "pause"
        with self.db.session() as sess:
            job = sess.get(PipelineJob, job_id)
            if job is None:
                raise KeyError(f"Job {job_id} not found.")
            if job.status in {"queued", "running"}:
                job.status = "paused"
                job.log_lines = [*list(job.log_lines or []), f"[{_ts()}] Pause requested by user."]
            return self.serialize_job(job)

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            self._signals[job_id] = "cancel"
        with self.db.session() as sess:
            job = sess.get(PipelineJob, job_id)
            if job is None:
                raise KeyError(f"Job {job_id} not found.")
            if job.status in {"queued", "running", "paused"}:
                job.status = "cancelled"
                job.log_lines = [*list(job.log_lines or []), f"[{_ts()}] Cancelled by user."]
            return self.serialize_job(job)

    def resume(self, job_id: str) -> dict[str, Any]:
        with self.db.session() as sess:
            job = sess.get(PipelineJob, job_id)
            if job is None:
                raise KeyError(f"Job {job_id} not found.")
            if job.status in {"paused", "failed"}:
                job.status = "queued"
                job.last_error = None
                job.log_lines = [*list(job.log_lines or []), f"[{_ts()}] Resumed from item {job.completed_items}."]
            snap = self.serialize_job(job)
        self._start_worker(job_id)
        return snap

    def _start_worker(self, job_id: str) -> None:
        with self._lock:
            existing = self._threads.get(job_id)
            if existing is not None and existing.is_alive():
                return
            self._signals[job_id] = "run"
            t = threading.Thread(target=self._run_job, args=(job_id,), daemon=True)
            self._threads[job_id] = t
            t.start()

    def _check_signal(self, job_id: str) -> str:
        with self._lock:
            return self._signals.get(job_id, "run")

    def _run_job(self, job_id: str) -> None:
        with self.db.session() as sess:
            job = sess.get(PipelineJob, job_id)
            if job is None or job.status in {"completed", "cancelled"}:
                return
            job.status = "running"
            project_id = job.project_id
            job_type = job.job_type
            shas = list(job.document_shas or [])
            opts = dict(job.options_json or {})
            start_idx = job.completed_items
            job.log_lines = [*list(job.log_lines or []), f"[{_ts()}] Worker started ({job_type})."]

        if job_type == "resolve_taxonomy":
            self._run_taxonomy_job(job_id, project_id, opts)
            return

        use_demo = bool(opts.get("use_demo_extractor", False))
        enable_dual = bool(opts.get("enable_dual_extraction", not use_demo))
        enable_fig = bool(opts.get("enable_figure_vision", not use_demo))
        offline_tax = bool(opts.get("offline_taxonomy", False))
        router = self.router_factory(use_demo)
        tax_resolver = TaxonomyResolver(
            cache_path=self.data_dir / "taxonomy_cache.json",
            offline=offline_tax,
        )
        writer = SingleWriter()
        runner = HookRunner(extra_hooks=DEFAULT_DOMAIN_HOOKS)

        for idx in range(start_idx, len(shas)):
            sig = self._check_signal(job_id)
            if sig in {"pause", "cancel"}:
                with self.db.session() as sess:
                    j = sess.get(PipelineJob, job_id)
                    if j:
                        j.status = "paused" if sig == "pause" else "cancelled"
                        j.current_item = None
                return

            sha = shas[idx]
            with self.db.session() as sess:
                j = sess.get(PipelineJob, job_id)
                doc = sess.get(Document, sha)
                if j:
                    j.current_item = doc.original_filename if doc else sha[:12]

            try:
                with self.db.session() as sess:
                    if job_type == "batch_ocr":
                        ocr_pages = run_ocr_on_document(
                            sess,
                            blob_store=self.blob_store,
                            document_sha256=sha,
                            cache_dir=self.data_dir / "bin",
                        )
                        msg = f"[{_ts()}] Apple Vision OCR completed on {sha[:10]} ({len(ocr_pages)} page(s))."
                        committed = 0
                    else:
                        snap = sess.execute(
                            select(OntologySnapshot)
                            .where(OntologySnapshot.project_id == project_id)
                            .order_by(desc(OntologySnapshot.pinned_at))
                            .limit(1)
                        ).scalar_one_or_none()
                        ont = OntologyGraph.model_validate(snap.classes_json) if snap else None
                        cal, _ = fit_project_calibrator(sess, project_id)
                        outcomes = run_document_extraction_pipeline(
                            sess,
                            project_id=project_id,
                            document_sha256=sha,
                            router=router,
                            ontology=ont,
                            taxonomy=tax_resolver,
                            hook_runner=runner,
                            writer=writer,
                            blob_store=self.blob_store,
                            calibrator=cal,
                            enable_dual_extraction=enable_dual,
                            enable_figure_vision=enable_fig,
                        )
                        committed = len(outcomes)
                        msg = f"[{_ts()}] Extracted {committed} claim(s) from {sha[:10]} (spend=${router.total_spent_usd:.4f})."

                    j = sess.get(PipelineJob, job_id)
                    if j:
                        j.completed_items = idx + 1
                        j.records_committed += committed
                        j.estimated_cost_usd = router.total_spent_usd
                        j.log_lines = [*list(j.log_lines or []), msg]

            except (QuotaExceededError, BudgetExceededError) as exc:
                with self.db.session() as sess:
                    j = sess.get(PipelineJob, job_id)
                    if j:
                        j.status = "paused"
                        j.last_error = str(exc)
                        j.log_lines = [*list(j.log_lines or []), f"[{_ts()}] Auto-paused: {exc}"]
                return
            except Exception as exc:
                with self.db.session() as sess:
                    j = sess.get(PipelineJob, job_id)
                    if j:
                        j.completed_items = idx + 1
                        j.failed_items += 1
                        j.last_error = f"{sha[:10]}: {exc}"
                        j.log_lines = [*list(j.log_lines or []), f"[{_ts()}] ERROR on {sha[:10]}: {exc}"]

        with self.db.session() as sess:
            j = sess.get(PipelineJob, job_id)
            if j and j.status == "running":
                j.status = "completed"
                j.current_item = None
                j.log_lines = [*list(j.log_lines or []), f"[{_ts()}] Job completed."]

    def _run_taxonomy_job(self, job_id: str, project_id: str, opts: dict[str, Any]) -> None:
        offline = bool(opts.get("offline", False))
        kingdom = opts.get("kingdom") or None
        limit = int(opts.get("limit", 250))
        resolver = TaxonomyResolver(
            cache_path=self.data_dir / "taxonomy_cache.json",
            offline=offline,
        )
        try:
            with self.db.session() as sess:
                summary = resolve_project_records_taxonomy(
                    sess,
                    project_id=project_id,
                    resolver=resolver,
                    kingdom=kingdom,
                    limit=limit,
                )
                j = sess.get(PipelineJob, job_id)
                if j:
                    j.completed_items = 1
                    j.status = "completed"
                    j.log_lines = [
                        *list(j.log_lines or []),
                        (
                            f"[{_ts()}] Taxonomy resolved: {summary.records_updated}/{summary.records_scanned} updated "
                            f"(NCBI TaxID: {summary.resolved_with_ncbi}, GBIF v2: {summary.resolved_with_gbif}, "
                            f"unresolved: {summary.unresolved})."
                        ),
                    ]
        except Exception as exc:
            with self.db.session() as sess:
                j = sess.get(PipelineJob, job_id)
                if j:
                    j.status = "failed"
                    j.failed_items = 1
                    j.last_error = str(exc)
                    j.log_lines = [*list(j.log_lines or []), f"[{_ts()}] Taxonomy job failed: {exc}"]

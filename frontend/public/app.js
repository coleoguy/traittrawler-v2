const state = {
  projects: [],
  activeProjectId: null,
  records: [],
  selectedRecordId: null,
  compute: null,
  stagedPdfFiles: [],
  jobEventSource: null,
  lastJobStatuses: {},
};

const $ = (sel) => document.querySelector(sel);
const esc = (s) => {
  const d = document.createElement("div");
  d.textContent = s == null ? "" : String(s);
  return d.innerHTML;
};

function toast(msg, isError = false) {
  const el = $("#toast");
  el.textContent = msg;
  el.style.borderColor = isError ? "#ef4444" : "#38bdf8";
  el.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 4500);
}

async function api(url, opts = {}) {
  const resp = await fetch(url, opts);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const j = await resp.json();
      detail = j.detail || JSON.stringify(j);
    } catch {}
    throw new Error(detail);
  }
  return resp.json();
}

function statusPill(status) {
  const map = {
    human_verified: "pill-ok",
    human_edited: "pill-ok",
    ValidatedByHuman: "pill-ok",
    matched: "pill-ok",
    available: "pill-ok",
    completed: "pill-ok",
    machine_draft: "pill-accent",
    PredictedByMachine: "pill-accent",
    running: "pill-accent",
    queued: "pill-accent",
    synonym: "pill-accent",
    needs_review: "pill-warn",
    legacy_curated: "pill-warn",
    conflicting_lit: "pill-warn",
    Unverified: "pill-warn",
    paused: "pill-warn",
    rejected: "pill-bad",
    mismatch: "pill-bad",
    failed: "pill-bad",
    cancelled: "pill-muted",
  };
  return `<span class="pill ${map[status] || "pill-muted"}">${esc(status)}</span>`;
}

// ---------------- Tabs ----------------
$("#workspace-tabs").addEventListener("click", (e) => {
  const btn = e.target.closest(".tab");
  if (!btn) return;
  document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".workspace").forEach((w) => w.classList.remove("active"));
  btn.classList.add("active");
  $(`#tab-${btn.dataset.tab}`).classList.add("active");

  if (btn.dataset.tab === "corpus") {
    loadDocuments();
    connectJobStream();
  } else {
    disconnectJobStream();
  }
  if (btn.dataset.tab === "workbench") loadWorkbench();
  if (btn.dataset.tab === "quality") loadCompliance();
  if (btn.dataset.tab === "explorer") loadExplorer();
  if (btn.dataset.tab === "compute") loadCompute();
});

// ---------------- ORCID persistence ----------------
const orcidInput = $("#orcid-input");
orcidInput.value = localStorage.getItem("tt_orcid") || "0000-0002-0000-0001";
orcidInput.addEventListener("change", () => localStorage.setItem("tt_orcid", orcidInput.value.trim()));

// ---------------- Compute Hub ----------------
async function loadCompute() {
  try {
    const data = await api("/api/compute/status");
    state.compute = data;
    const hw = data.hardware;
    $("#compute-pill").textContent = `${hw.cpu_brand} (${hw.memory_gb} GB) | A: ${data.routing.extractor_a}`;
    $("#compute-pill").className = "pill pill-accent";

    const snapSel = $("#builtin-snapshot-select");
    const prevSnap = snapSel.value;
    snapSel.innerHTML =
      data.builtin_snapshots.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("") ||
      `<option value="">(None bundled)</option>`;
    if (prevSnap && data.builtin_snapshots.includes(prevSnap)) snapSel.value = prevSnap;

    $("#hardware-box").innerHTML = `
      <div><strong>CPU / SoC:</strong> ${esc(hw.cpu_brand)} (${esc(hw.arch)})</div>
      <div><strong>Unified Memory:</strong> ${esc(hw.memory_gb)} GB</div>
      <div><strong>Apple Vision OCR (Scanned PDFs):</strong> ${
        data.apple_vision_ocr
          ? `<span class="pill pill-ok">Ready (macOS Vision Neural Engine)</span>`
          : `<span class="pill pill-muted">Unavailable on this OS</span>`
      }</div>
      <div><strong>Local Runtimes:</strong> MLX-LM ${hw.has_mlx_lm ? "✅" : "—"} | Ollama ${hw.has_ollama ? "✅" : "—"}</div>
      <div><strong>Local HTTP Endpoint:</strong> ${statusPill(data.local_server.status)} <span class="muted">${esc(data.local_server.detail)}</span></div>
    `;

    $("#cli-cards").innerHTML = data.subscription_clis
      .map(
        (c) => `
      <div class="result-row row-between">
        <div><strong>${esc(c.provider_id)}</strong><div class="muted">${esc(c.detail)}</div></div>
        ${statusPill(c.status)}
      </div>`
      )
      .join("");

    $("#keychain-status").innerHTML = Object.entries(data.keychain_api_keys)
      .map(([v, ok]) => `<span class="pill ${ok ? "pill-ok" : "pill-muted"}">${esc(v)}: ${ok ? "Key saved" : "Not set"}</span>`)
      .join("");

    $("#route-ext-a").value = data.routing.extractor_a;
    $("#route-ext-b").value = data.routing.extractor_b;
    $("#route-fig-vis").value = data.routing.figure_vision || "none";
    $("#route-local-url").value = data.routing.local_base_url;
    $("#route-local-model").value = data.routing.local_model_id;
    $("#route-budget").value = data.routing.budget_limit_usd ?? 25;
  } catch (err) {
    toast(`Compute status error: ${err.message}`, true);
  }
}

$("#keychain-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  try {
    const res = await api("/api/compute/keychain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ vendor: fd.get("vendor"), api_key: fd.get("api_key") }),
    });
    e.target.reset();
    toast(`Keychain ${res.status} for ${res.vendor}.`);
    loadCompute();
  } catch (err) {
    toast(err.message, true);
  }
});

$("#routing-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  try {
    await api("/api/compute/routing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        extractor_a: fd.get("extractor_a"),
        extractor_b: fd.get("extractor_b"),
        figure_vision: fd.get("figure_vision"),
        local_base_url: fd.get("local_base_url"),
        local_model_id: fd.get("local_model_id"),
        budget_limit_usd: parseFloat(fd.get("budget_limit_usd")) || 25,
      }),
    });
    toast("Compute & Vision routing configuration saved.");
    loadCompute();
  } catch (err) {
    toast(err.message, true);
  }
});

// ---------------- Projects & Ontology Studio ----------------
async function loadProjects(selectId = null) {
  const projects = await api("/api/projects");
  state.projects = projects;
  const sel = $("#project-select");
  if (!projects.length) {
    sel.innerHTML = `<option value="">— No projects yet —</option>`;
    state.activeProjectId = null;
    return;
  }
  sel.innerHTML = projects
    .map((p) => `<option value="${esc(p.id)}">${esc(p.name)} (${p.record_count} recs)</option>`)
    .join("");
  state.activeProjectId = selectId || state.activeProjectId || projects[0].id;
  sel.value = state.activeProjectId;
  await loadProjectOverview();
}

$("#project-select").addEventListener("change", async (e) => {
  state.activeProjectId = e.target.value || null;
  state.lastJobStatuses = {};
  await loadProjectOverview();
  if ($("#tab-corpus").classList.contains("active")) {
    await loadDocuments();
    connectJobStream();
  }
  if ($("#tab-workbench").classList.contains("active")) await loadWorkbench();
  if ($("#tab-quality").classList.contains("active")) await loadCompliance();
  if ($("#tab-explorer").classList.contains("active")) await loadExplorer();
});

async function loadProjectOverview() {
  if (!state.activeProjectId) return;
  const ov = await api(`/api/projects/${state.activeProjectId}/overview`);
  const snap = ov.ontology_snapshot;
  const hyg = snap?.hygiene_audit;
  $("#studio-overview").innerHTML = snap
    ? `
      <div class="info-box">
        <div><strong>Project:</strong> ${esc(ov.project.name)} (<code>${esc(ov.project.slug)}</code>) — Clade: <em>${esc(ov.project.clade_scope)}</em></div>
        <div><strong>Pinned Ontology:</strong> ${esc(snap.title)} (<code>${esc(snap.ontology_id)}</code>, version <code>${esc(snap.version_label)}</code>, sha <code>${esc(snap.content_sha256.slice(0, 12))}</code>)</div>
        <div><strong>Coverage:</strong> ${snap.class_count} classes (${hyg.with_definitions} with definitions, ${hyg.with_synonyms} with synonyms)</div>
      </div>
      <div class="mt-12">
        <h4>Ontology Hygiene Audit (${hyg.issues.length} findings)</h4>
        <div class="results-list mt-8">
          ${hyg.issues
            .map(
              (i) =>
                `<div class="result-row">${statusPill(i.severity === "error" ? "mismatch" : i.severity === "warning" ? "needs_review" : "machine_draft")} <code>${esc(i.code)}</code> — ${esc(i.message)}</div>`
            )
            .join("")}
        </div>
      </div>`
    : `<p class="muted">No ontology pinned.</p>`;

  $("#studio-linkml").textContent = ov.schema?.linkml_yaml || "";
  $("#studio-rulebook-editor").value = ov.rulebook?.markdown_body || "";
  $("#rulebook-version-pill").textContent = ov.rulebook
    ? `v${ov.rulebook.version} (${ov.rulebook.version_count || 1} saved)`
    : "—";

  $("#proposal-list").innerHTML = ov.proposals
    .map(
      (pr) =>
        `<div class="result-row"><strong>${esc(pr.proposal_type)}</strong>: ${esc(pr.proposed_label)} ${pr.target_curie ? `<code>${esc(pr.target_curie)}</code>` : ""} — <span class="muted">${esc(pr.rationale)}</span></div>`
    )
    .join("");
}

// Ontology Branch Preview Picker
$("#preview-ontology-btn").addEventListener("click", async () => {
  const form = $("#bootstrap-form");
  const fd = new FormData();
  fd.set("builtin_snapshot", form.querySelector('[name="builtin_snapshot"]').value || "");
  fd.set("ols4_url", form.querySelector('[name="ols4_url"]').value || "");
  const ontFile = form.querySelector('[name="ontology_file"]').files?.[0];
  if (ontFile) fd.set("ontology_file", ontFile);

  try {
    toast("Inspecting ontology branches & hygiene...");
    const res = await api("/api/projects/preview-ontology", { method: "POST", body: fd });
    const box = $("#branch-picker-box");
    box.innerHTML = `
      <div class="row-between" style="margin-bottom:6px">
        <strong>${esc(res.title)} (${res.class_count} classes, ${res.branches.length} top branches)</strong>
        <div class="row">
          <button type="button" class="btn btn-ghost btn-sm" onclick="toggleBranchChecks('all')">All</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="toggleBranchChecks('defaults')">Defaults</button>
          <button type="button" class="btn btn-ghost btn-sm" onclick="toggleBranchChecks('none')">Clear</button>
        </div>
      </div>
      ${res.branches
        .map(
          (b) => `
        <label class="branch-item">
          <input type="checkbox" class="branch-cb" value="${esc(b.curie)}" data-default="${b.default_selected ? "1" : "0"}" ${b.default_selected ? "checked" : ""} />
          <div>
            <strong>${esc(b.label)}</strong> <code>${esc(b.curie)}</code> <span class="pill">${b.descendant_count} terms</span>
            ${b.definition ? `<div class="muted">${esc(b.definition.slice(0, 160))}</div>` : ""}
          </div>
        </label>`
        )
        .join("")}
    `;
    box.classList.remove("hidden");
    toast(`Loaded ${res.branches.length} selectable ontology branches.`);
  } catch (err) {
    toast(`Preview failed: ${err.message}`, true);
  }
});

window.toggleBranchChecks = function (mode) {
  document.querySelectorAll(".branch-cb").forEach((cb) => {
    if (mode === "all") cb.checked = true;
    else if (mode === "none") cb.checked = false;
    else cb.checked = cb.dataset.default === "1";
  });
};

$("#bootstrap-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const cbs = Array.from(document.querySelectorAll(".branch-cb"));
  if (cbs.length) {
    const selected = cbs.filter((cb) => cb.checked).map((cb) => cb.value);
    if (selected.length) {
      fd.set("selected_roots_json", JSON.stringify(selected));
    }
  }
  try {
    toast("Compiling ontology & bootstrapping project...");
    const res = await api("/api/projects/bootstrap", { method: "POST", body: fd });
    toast(
      `Project "${res.name}" created (${res.class_count} classes, ${res.compiled_slot_count} LinkML slots${
        res.legacy_import ? `, ${res.legacy_import.rows_imported} legacy rows imported` : ""
      }).`
    );
    e.target.reset();
    $("#branch-picker-box").classList.add("hidden");
    $("#branch-picker-box").innerHTML = "";
    await loadProjects(res.project_id);
  } catch (err) {
    toast(`Bootstrap failed: ${err.message}`, true);
  }
});

$("#save-rulebook-btn").addEventListener("click", async () => {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  const body = $("#studio-rulebook-editor").value;
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/rulebook`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        markdown_body: body,
        actor: orcidInput.value.trim() || "curator",
      }),
    });
    toast(`Saved Rulebook v${res.version} to immutable audit log.`);
    await loadProjectOverview();
  } catch (err) {
    toast(`Rulebook save failed: ${err.message}`, true);
  }
});

$("#btn-export-ont-md").addEventListener("click", () => {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  window.open(`/api/projects/${state.activeProjectId}/ontology-maintainer-bundle?download=markdown`, "_blank");
});

$("#btn-export-ont-robot").addEventListener("click", () => {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  window.open(`/api/projects/${state.activeProjectId}/ontology-maintainer-bundle?download=robot`, "_blank");
});

$("#proposal-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeProjectId) return toast("Create or select a project first.", true);
  const fd = new FormData(e.target);
  try {
    await api(`/api/projects/${state.activeProjectId}/ontology-proposals`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        proposal_type: fd.get("proposal_type"),
        target_curie: fd.get("target_curie") || null,
        proposed_label: fd.get("proposed_label"),
        rationale: fd.get("rationale"),
        proposed_by: orcidInput.value.trim() || "curator",
      }),
    });
    e.target.reset();
    toast("Ontology proposal logged.");
    loadProjectOverview();
  } catch (err) {
    toast(err.message, true);
  }
});

// ---------------- Corpus, Multi-PDF Dropzone & Background Jobs ----------------
const dropzone = $("#dropzone");
const pdfFileInput = $("#pdf-file-input");

function updateDropzoneSummary() {
  const files = state.stagedPdfFiles;
  if (!files.length) {
    $("#dropzone-summary").textContent = "No files staged yet.";
    return;
  }
  const names = files.slice(0, 4).map((f) => f.name).join(", ");
  const extra = files.length > 4 ? ` (+${files.length - 4} more)` : "";
  $("#dropzone-summary").textContent = `${files.length} PDF(s) staged: ${names}${extra}`;
}

pdfFileInput.addEventListener("change", () => {
  state.stagedPdfFiles = Array.from(pdfFileInput.files || []);
  updateDropzoneSummary();
});

dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  dropzone.classList.add("dragover");
});
dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  dropzone.classList.remove("dragover");
  const dropped = Array.from(e.dataTransfer?.files || []).filter((f) => f.name.toLowerCase().endsWith(".pdf"));
  if (!dropped.length) return toast("Please drop one or more .pdf files.", true);
  state.stagedPdfFiles = dropped;
  updateDropzoneSummary();
});

$("#pdf-upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeProjectId) return toast("Select or bootstrap a project first.", true);
  const files = state.stagedPdfFiles.length ? state.stagedPdfFiles : Array.from(pdfFileInput.files || []);
  if (!files.length) return toast("Choose or drop at least one PDF file first.", true);

  const expDoi = e.target.querySelector('[name="expected_doi"]').value.trim();
  const expTitle = e.target.querySelector('[name="expected_title"]').value.trim();

  try {
    if (files.length === 1 && (expDoi || expTitle)) {
      const fd = new FormData();
      fd.set("file", files[0]);
      fd.set("expected_doi", expDoi);
      fd.set("expected_title", expTitle);
      const res = await api(`/api/projects/${state.activeProjectId}/documents/upload`, {
        method: "POST",
        body: fd,
      });
      toast(`Ingested ${res.original_filename} (${res.page_count} pp, mismatch=${res.mismatch_status}).`);
    } else {
      const fd = new FormData();
      files.forEach((f) => fd.append("files", f));
      const res = await api(`/api/projects/${state.activeProjectId}/documents/upload-batch`, {
        method: "POST",
        body: fd,
      });
      const ocrNeeded = (res.documents || []).filter((d) => d.ocr_required).length;
      toast(
        `Ingested ${res.ingested_count} PDF(s)${ocrNeeded ? ` (${ocrNeeded} flagged for Apple Vision OCR)` : ""}.`
      );
    }
    e.target.reset();
    state.stagedPdfFiles = [];
    updateDropzoneSummary();
    await loadDocuments();
  } catch (err) {
    toast(`Upload failed: ${err.message}`, true);
  }
});

async function loadDocuments() {
  if (!state.activeProjectId) return;
  const docs = await api(`/api/projects/${state.activeProjectId}/documents`);
  const tb = $("#docs-tbody");
  if (!docs.length) {
    tb.innerHTML = `<tr><td colspan="7" class="muted">No PDFs ingested yet. Drop PDFs above or fetch from OpenAlex/Deep Research.</td></tr>`;
    return;
  }
  tb.innerHTML = docs
    .map(
      (d) => `
    <tr>
      <td><strong>${esc(d.original_filename)}</strong><div class="muted">${esc(d.extracted_title || d.doi || "")}</div></td>
      <td><code>${esc(d.sha256.slice(0, 12))}</code></td>
      <td>${d.page_count}</td>
      <td>${statusPill(d.mismatch_status)}</td>
      <td>${d.ocr_required ? statusPill("needs_review") : statusPill("matched")}</td>
      <td>${d.claim_count}</td>
      <td class="row wrap">
        ${
          d.ocr_required
            ? `<button class="btn btn-warn btn-sm" onclick="runSingleOcr('${d.sha256}')">Run Vision OCR</button>`
            : ""
        }
        <button class="btn btn-primary btn-sm" onclick="runExtract('${d.sha256}', false)">Extract</button>
        <button class="btn btn-secondary btn-sm" onclick="runExtract('${d.sha256}', true)">Demo Extract</button>
      </td>
    </tr>`
    )
    .join("");
}

window.runSingleOcr = async function (sha256) {
  if (!state.activeProjectId) return;
  try {
    toast(`Running Apple Vision OCR on ${sha256.slice(0, 10)}...`);
    const res = await api(`/api/projects/${state.activeProjectId}/documents/${sha256}/ocr`, {
      method: "POST",
    });
    toast(`OCR recovered ${res.total_chars} characters across ${res.pages_ocr_processed} page(s)!`);
    await loadDocuments();
  } catch (err) {
    toast(`OCR failed: ${err.message}`, true);
  }
};

window.runExtract = async function (sha256, useDemo) {
  if (!state.activeProjectId) return;
  try {
    toast(`Running extraction on ${sha256.slice(0, 10)}...`);
    const res = await api(`/api/projects/${state.activeProjectId}/documents/${sha256}/extract`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        use_demo_extractor: useDemo,
        enable_dual_extraction: !useDemo,
        enable_figure_vision: !useDemo,
      }),
    });
    toast(`Committed ${res.records_committed} record(s) ($${res.total_cost_usd.toFixed(4)}). Open Verification Workbench to review!`);
    await loadDocuments();
    await loadProjects(state.activeProjectId);
  } catch (err) {
    toast(`Extraction failed: ${err.message}`, true);
  }
};

// Background Batch Jobs & SSE Stream
function disconnectJobStream() {
  if (state.jobEventSource) {
    state.jobEventSource.close();
    state.jobEventSource = null;
  }
}

async function connectJobStream() {
  disconnectJobStream();
  if (!state.activeProjectId) return;
  try {
    const initial = await api(`/api/projects/${state.activeProjectId}/jobs`);
    renderJobs(initial);
  } catch {}

  const es = new EventSource(`/api/projects/${state.activeProjectId}/jobs/stream`);
  state.jobEventSource = es;
  es.onmessage = (ev) => {
    try {
      const list = JSON.parse(ev.data);
      renderJobs(list);
    } catch {}
  };
}

function renderJobs(jobs) {
  const container = $("#jobs-list");
  if (!jobs || !jobs.length) {
    container.innerHTML = `<p class="muted">No background jobs run yet for this project.</p>`;
    return;
  }

  let newlyCompleted = false;
  jobs.forEach((j) => {
    const prev = state.lastJobStatuses[j.id];
    if (prev && prev !== "completed" && j.status === "completed") {
      newlyCompleted = true;
    }
    state.lastJobStatuses[j.id] = j.status;
  });
  if (newlyCompleted) {
    loadDocuments();
    loadProjects(state.activeProjectId);
  }

  container.innerHTML = jobs
    .map((j) => {
      const pct = j.total_items > 0 ? Math.min(100, Math.round((j.completed_items / j.total_items) * 100)) : 100;
      const canPause = j.status === "running" || j.status === "queued";
      const canResume = j.status === "paused";
      const canCancel = j.status === "running" || j.status === "queued" || j.status === "paused";
      return `
      <div class="job-card">
        <div class="row-between wrap">
          <div class="row wrap">
            <strong><code>${esc(j.job_type)}</code></strong>
            ${statusPill(j.status)}
            <span class="muted">${j.completed_items}/${j.total_items} items | ${j.records_committed} committed | $${Number(j.estimated_cost_usd || 0).toFixed(4)}</span>
          </div>
          <div class="row">
            ${canPause ? `<button class="btn btn-warn btn-sm" onclick="controlJob('${j.id}', 'pause')">Pause</button>` : ""}
            ${canResume ? `<button class="btn btn-ok btn-sm" onclick="controlJob('${j.id}', 'resume')">Resume</button>` : ""}
            ${canCancel ? `<button class="btn btn-bad btn-sm" onclick="controlJob('${j.id}', 'cancel')">Cancel</button>` : ""}
          </div>
        </div>
        <div class="progress-track">
          <div class="progress-fill ${esc(j.status)}" style="width:${pct}%"></div>
        </div>
        ${j.current_item ? `<div class="muted">Current: <code>${esc(j.current_item)}</code></div>` : ""}
        ${j.last_error ? `<div style="color:#f87171;font-size:12px;margin-top:4px">${esc(j.last_error)}</div>` : ""}
        ${j.log_lines?.length ? `<div class="job-log">${esc(j.log_lines.slice(-8).join("\n"))}</div>` : ""}
      </div>`;
    })
    .join("");
}

async function enqueueJob(jobType, options = {}) {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  try {
    const job = await api(`/api/projects/${state.activeProjectId}/jobs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ job_type: jobType, options }),
    });
    toast(`Started ${jobType} job (${job.total_items} item(s)).`);
    connectJobStream();
  } catch (err) {
    toast(`Could not enqueue job: ${err.message}`, true);
  }
}

window.controlJob = async function (jobId, action) {
  try {
    await api(`/api/jobs/${jobId}/${action}`, { method: "POST" });
    toast(`Job ${action} requested.`);
  } catch (err) {
    toast(err.message, true);
  }
};

$("#btn-batch-extract").addEventListener("click", () =>
  enqueueJob("batch_extract", { use_demo_extractor: false, enable_dual_extraction: true, enable_figure_vision: true })
);
$("#btn-batch-demo").addEventListener("click", () =>
  enqueueJob("batch_extract", { use_demo_extractor: true, enable_dual_extraction: false, enable_figure_vision: false })
);
$("#btn-batch-ocr").addEventListener("click", () => enqueueJob("batch_ocr", {}));
$("#btn-batch-taxonomy").addEventListener("click", () => enqueueJob("resolve_taxonomy", { offline: false, limit: 250 }));

$("#refresh-docs-btn").addEventListener("click", loadDocuments);

$("#openalex-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeProjectId) return toast("Select a project first.", true);
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/search/openalex`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: $("#openalex-query").value, max_results: 10 }),
    });
    renderSearchCandidates(res.candidates);
  } catch (err) {
    toast(`OpenAlex search failed: ${err.message}`, true);
  }
});

$("#deep-research-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeProjectId) return toast("Select a project first.", true);
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/leads/deep-research`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: $("#deep-research-text").value }),
    });
    renderSearchCandidates(res.candidates);
    toast(`Extracted ${res.count} DOI lead(s).`);
  } catch (err) {
    toast(err.message, true);
  }
});

function renderSearchCandidates(cands) {
  $("#search-results").innerHTML = cands.length
    ? cands
        .map(
          (c) => `
      <div class="result-row row-between">
        <div><strong>${esc(c.title)}</strong><div class="muted">${esc(c.doi || "no DOI")} ${c.year ? `(${c.year})` : ""}</div></div>
        ${
          c.doi
            ? `<button class="btn btn-ghost" onclick="fetchOA('${esc(c.doi)}', '${esc(c.title).replace(/'/g, "")}', '${esc(c.oa_pdf_url || "")}')">Fetch OA PDF</button>`
            : ""
        }
      </div>`
        )
        .join("")
    : `<p class="muted">No candidates found.</p>`;
}

window.fetchOA = async function (doi, title, oaUrl) {
  if (!state.activeProjectId) return;
  try {
    toast(`Running 5-source OA cascade for ${doi}...`);
    const res = await api(`/api/projects/${state.activeProjectId}/documents/fetch-oa`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ doi, title, oa_pdf_url: oaUrl || null }),
    });
    if (res.status === "ingested") {
      toast(`Fetched via ${res.source} (${res.page_count} pp)!`);
      loadDocuments();
    } else {
      toast(`Paywalled / not found via OA cascade (${(res.errors || []).join(", ")}). Drop PDF manually!`, true);
    }
  } catch (err) {
    toast(err.message, true);
  }
};

// ---------------- Split-Pane Verification Workbench ----------------
async function loadWorkbench() {
  if (!state.activeProjectId) return;
  const status = $("#queue-filter").value;
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const recs = await api(`/api/projects/${state.activeProjectId}/records${qs}`);
  state.records = recs;
  $("#queue-count").textContent = recs.length;

  const list = $("#queue-list");
  if (!recs.length) {
    list.innerHTML = `<p class="muted">Queue empty for this filter.</p>`;
    $("#wb-detail").innerHTML = `<p class="muted">No record selected.</p>`;
    $("#pdf-render-wrap").innerHTML = `<p class="muted">No PDF to display.</p>`;
    $("#quote-banner").classList.add("hidden");
    $("#crop-preview-wrap").classList.add("hidden");
    return;
  }

  list.innerHTML = recs
    .map(
      (r) => `
    <div class="queue-item ${r.id === state.selectedRecordId ? "selected" : ""}" onclick="selectRecord('${r.id}')">
      <div class="sp">${esc(r.printed_name)}</div>
      <div class="row-between mt-8">
        ${statusPill(r.curation_status)}
        <span class="muted">${r.calibrated_confidence != null ? `${Math.round(r.calibrated_confidence * 100)}%` : "legacy"}</span>
      </div>
    </div>`
    )
    .join("");

  const stillThere = recs.some((r) => r.id === state.selectedRecordId);
  selectRecord(stillThere ? state.selectedRecordId : recs[0].id);
}

$("#queue-filter").addEventListener("change", loadWorkbench);

function formatTvShort(tv) {
  if (!tv) return "—";
  if (tv.state !== "reported") return `[${tv.state}]`;
  const val = tv.numeric_value ?? tv.value ?? "";
  return tv.ontology_curie ? `${val} (${tv.ontology_curie})` : String(val);
}

function buildRawClaimsDiffHtml(rec) {
  const raws = rec.raw_claims || [];
  if (!raws.length) return "";

  const allSlots = new Set();
  raws.forEach((rc) => Object.keys(rc.trait_payload || {}).forEach((k) => allSlots.add(k)));

  const headerCols = raws
    .map(
      (rc, idx) =>
        `<th>
          <div><strong>${esc(rc.extractor_role)}</strong></div>
          <div class="muted" style="font-size:10px">${esc(rc.model_id)}</div>
          <button type="button" class="btn btn-ghost btn-sm mt-8" onclick="applyRawClaimToEditor(${idx})">Load</button>
        </th>`
    )
    .join("");

  const rowsHtml = Array.from(allSlots)
    .map((slot) => {
      const vals = raws.map((rc) => formatTvShort(rc.trait_payload?.[slot]));
      const distinct = new Set(vals.filter((v) => v !== "—"));
      const conflict = distinct.size > 1;
      return `<tr class="${conflict ? "diff-conflict" : ""}">
        <td><code>${esc(slot)}</code>${conflict ? ' <span class="pill pill-warn">diff</span>' : ""}</td>
        ${vals.map((v) => `<td>${esc(v)}</td>`).join("")}
      </tr>`;
    })
    .join("");

  return `
    <div class="mt-12 diff-card">
      <div class="row-between">
        <h4>Independent Extractor Diff (${raws.length} pass${raws.length > 1 ? "es" : ""})</h4>
        <span class="muted">Click Load to copy into editor</span>
      </div>
      <table class="diff-table">
        <thead><tr><th>Trait Slot</th>${headerCols}</tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
    </div>`;
}

window.applyRawClaimToEditor = function (rawIdx) {
  const rec = state.records.find((r) => r.id === state.selectedRecordId);
  const rc = rec?.raw_claims?.[rawIdx];
  if (!rc) return;
  document.querySelectorAll(".slot-editor").forEach((el) => {
    const slot = el.dataset.slot;
    const tv = rc.trait_payload?.[slot];
    if (!tv) return;
    el.querySelector(".slot-state").value = tv.state || "reported";
    el.querySelector(".slot-val").value = tv.numeric_value ?? tv.value ?? "";
    el.querySelector(".slot-curie").value = tv.ontology_curie ?? "";
  });
  toast(`Loaded ${rc.extractor_role} (${rc.model_id}) values into editor — click Save Edit (E) to commit.`);
};

window.selectRecord = function (recId) {
  state.selectedRecordId = recId;
  document.querySelectorAll(".queue-item").forEach((el) => el.classList.remove("selected"));
  const rec = state.records.find((r) => r.id === recId);
  if (!rec) return;

  const idx = state.records.findIndex((r) => r.id === recId);
  const items = document.querySelectorAll(".queue-item");
  if (items[idx]) items[idx].classList.add("selected");

  // Center pane: highlighted PDF page + optional figure/table crop
  const anchor = rec.evidence_anchors?.[0];
  const cropWrap = $("#crop-preview-wrap");
  if (anchor) {
    $("#pdf-pane-title").textContent = `Source PDF — Page ${anchor.page_number} (${anchor.grounding_mode})`;
    const rawLink = $("#open-raw-pdf");
    rawLink.href = `/api/documents/${anchor.document_sha256}/pdf#page=${anchor.page_number}`;
    rawLink.classList.remove("hidden");
    $("#quote-banner").innerHTML = `<strong>Verbatim Quote:</strong> &ldquo;${esc(anchor.verbatim_quote)}&rdquo;`;
    $("#quote-banner").classList.remove("hidden");

    if (anchor.crop_blob_path) {
      cropWrap.innerHTML = `
        <div class="row-between">
          <strong>Vision Figure / Table Crop</strong>
          <a class="btn btn-ghost btn-sm" href="/api/blobs/${encodeURI(anchor.crop_blob_path)}" target="_blank">Open Crop</a>
        </div>
        <img src="/api/blobs/${encodeURI(anchor.crop_blob_path)}" alt="Figure or table crop" />`;
      cropWrap.classList.remove("hidden");
    } else {
      cropWrap.classList.add("hidden");
      cropWrap.innerHTML = "";
    }

    const bboxParam = anchor.bbox_json ? `?bboxes=${encodeURIComponent(JSON.stringify(anchor.bbox_json))}` : "";
    const imgUrl = `/api/documents/${anchor.document_sha256}/page/${anchor.page_number}/render${bboxParam}`;
    $("#pdf-render-wrap").innerHTML = `<img src="${imgUrl}" alt="Highlighted PDF page ${anchor.page_number}" />`;
  } else {
    $("#pdf-pane-title").textContent = "No Source PDF Attached (Legacy Row)";
    $("#open-raw-pdf").classList.add("hidden");
    $("#quote-banner").classList.add("hidden");
    cropWrap.classList.add("hidden");
    cropWrap.innerHTML = "";
    $("#pdf-render-wrap").innerHTML = `<p class="muted">This record was imported from a legacy spreadsheet without an attached PDF yet. Upload its PDF in Corpus &amp; Pipeline to ground it.</p>`;
  }

  // Right pane: Verification Card
  const traitEditors = Object.entries(rec.trait_payload || {})
    .map(
      ([slot, tv]) => `
    <div class="slot-editor" data-slot="${esc(slot)}">
      <div class="row-between">
        <strong><code>${esc(slot)}</code></strong>
        <select class="slot-state" style="width:140px">
          ${["reported", "not_reported", "unresolved", "conflicting", "not_applicable"]
            .map((st) => `<option value="${st}" ${tv.state === st ? "selected" : ""}>${st}</option>`)
            .join("")}
        </select>
      </div>
      <div class="grid-2-tight mt-8">
        <input class="slot-val" type="text" placeholder="Value" value="${esc(tv.value ?? "")}" />
        <input class="slot-curie" type="text" placeholder="Ontology CURIE" value="${esc(tv.ontology_curie ?? "")}" />
      </div>
    </div>`
    )
    .join("");

  const hooksHtml = (rec.validation_results || [])
    .map(
      (h) =>
        `<div class="result-row">${statusPill(h.verdict === "pass" ? "matched" : h.severity === "hard" ? "rejected" : "needs_review")} <code>${esc(h.hook_name)}</code> ${esc(h.reason)}</div>`
    )
    .join("");

  const diffHtml = buildRawClaimsDiffHtml(rec);

  $("#wb-detail").innerHTML = `
    <div class="info-box">
      <div><strong>Printed Name:</strong> <em>${esc(rec.printed_name)}</em></div>
      <div><strong>Canonical / NCBI / GBIF:</strong> ${esc(rec.canonical_species || "—")} | NCBI: <code>${esc(rec.ncbi_taxid ?? "—")}</code> | GBIF: <code>${esc(rec.gbif_usage_key ?? "—")}</code> ${statusPill(rec.taxon_resolution_status || "unresolved")}</div>
      <div class="row wrap mt-8">${statusPill(rec.curation_status)} ${statusPill(rec.dwc_verification_status)} <span class="pill">${esc(rec.signal_type)}</span></div>
      <div class="muted mt-8">DOI: ${esc(rec.primary_doi || "—")} | Curator: ${esc(rec.pav_curated_by || "AI")}</div>
      ${rec.notes ? `<div class="muted mt-8"><strong>Notes:</strong> ${esc(rec.notes)}</div>` : ""}
    </div>

    ${diffHtml}

    <div class="mt-12"><h4>5-State Trait Values</h4>${traitEditors}</div>
    ${hooksHtml ? `<div class="mt-12"><h4>Deterministic Hooks</h4><div class="results-list mt-8">${hooksHtml}</div></div>` : ""}

    <div class="stack mt-12">
      <input id="review-rationale" type="text" placeholder="Review rationale (optional)" />
      <input id="review-feedback" type="text" placeholder="Rulebook / ontology feedback (optional)" />
      <div class="grid-2-tight">
        <button class="btn btn-ok" onclick="submitReview('confirm')">Confirm (A)</button>
        <button class="btn btn-primary" onclick="submitReview('edit')">Save Edit (E)</button>
        <button class="btn btn-warn" onclick="submitReview('conflict')">Conflicting (C)</button>
        <button class="btn btn-bad" onclick="submitReview('reject')">Reject (X)</button>
      </div>
    </div>
  `;
};

window.submitReview = async function (action) {
  if (!state.selectedRecordId) return;
  const orcid = orcidInput.value.trim();
  if (!orcid) return toast("Enter your Curator ORCID in the top bar first.", true);

  let updatedPayload = null;
  if (action === "edit") {
    updatedPayload = {};
    document.querySelectorAll(".slot-editor").forEach((el) => {
      const slot = el.dataset.slot;
      const st = el.querySelector(".slot-state").value;
      const val = el.querySelector(".slot-val").value.trim();
      const curie = el.querySelector(".slot-curie").value.trim();
      const num = val !== "" && !isNaN(Number(val)) ? Number(val) : null;
      updatedPayload[slot] = {
        state: st,
        value: val || null,
        numeric_value: num,
        ontology_curie: curie || null,
      };
    });
  }

  try {
    await api(`/api/records/${state.selectedRecordId}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        reviewer_orcid: orcid,
        action,
        updated_payload: updatedPayload,
        rationale: $("#review-rationale")?.value || "",
        rulebook_feedback: $("#review-feedback")?.value || null,
      }),
    });
    toast(`Record marked ${action} by ${orcid}.`);
    await loadWorkbench();
    await loadProjects(state.activeProjectId);
  } catch (err) {
    toast(err.message, true);
  }
};

document.addEventListener("keydown", (e) => {
  if (!$("#tab-workbench").classList.contains("active")) return;
  if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
  const k = e.key.toLowerCase();
  if (k === "a") submitReview("confirm");
  else if (k === "c") submitReview("conflict");
  else if (k === "x") submitReview("reject");
});

// ---------------- Quality & Compliance Lab ----------------
async function loadCompliance() {
  if (!state.activeProjectId) {
    $("#compliance-kpis").innerHTML = `
      <div class="kpi"><div class="val">0</div><div class="lbl">Total Records</div></div>
      <div class="kpi"><div class="val">0</div><div class="lbl">ValidatedByHuman</div></div>
      <div class="kpi"><div class="val">0</div><div class="lbl">Needs Review Queue</div></div>
      <div class="kpi"><div class="val">—</div><div class="lbl">Quote Grounding</div></div>
      <div class="kpi"><div class="val">—</div><div class="lbl">Citation Compliance</div></div>
      <div class="kpi"><div class="val">—</div><div class="lbl">NCBI TaxID (GoaT)</div></div>
    `;
    return;
  }
  const [comp, ov] = await Promise.all([
    api(`/api/projects/${state.activeProjectId}/compliance`),
    api(`/api/projects/${state.activeProjectId}/overview`),
  ]);

  const humanVerified = comp.by_verification_status?.ValidatedByHuman || 0;
  const needsRev = comp.by_curation_status?.needs_review || 0;
  const ncbiPct = Math.round((comp.ncbi_taxid_rate ?? 0) * 100);

  $("#compliance-kpis").innerHTML = `
    <div class="kpi"><div class="val">${comp.total_records}</div><div class="lbl">Total Records</div></div>
    <div class="kpi"><div class="val">${humanVerified}</div><div class="lbl">ValidatedByHuman</div></div>
    <div class="kpi"><div class="val">${needsRev}</div><div class="lbl">Needs Review Queue</div></div>
    <div class="kpi"><div class="val">${Math.round(comp.quote_grounding_rate * 100)}%</div><div class="lbl">Quote Grounding</div></div>
    <div class="kpi"><div class="val">${Math.round(comp.citation_compliance_rate * 100)}%</div><div class="lbl">Citation Compliance</div></div>
    <div class="kpi"><div class="val">${ncbiPct}%</div><div class="lbl">NCBI TaxID (GoaT)</div></div>
  `;

  const hookEntries = Object.entries(comp.hook_summary || {});
  $("#hook-breakdown").innerHTML = hookEntries.length
    ? hookEntries
        .map(
          ([name, cnt]) =>
            `<div class="result-row row-between"><code>${esc(name)}</code><span>${statusPill("matched")} ${cnt.pass || 0} &nbsp; ${statusPill("rejected")} ${cnt.fail || 0}</span></div>`
        )
        .join("")
    : `<p class="muted">No machine hook runs recorded yet.</p>`;

  const cal = comp.calibration;
  const tel = comp.telemetry || {};
  $("#calibration-box").innerHTML = `
    <div><strong>LLM Extraction Runs:</strong> ${tel.run_count || 0} calls | ${(tel.total_prompt_tokens || 0).toLocaleString()} prompt / ${(tel.total_completion_tokens || 0).toLocaleString()} completion tokens | Est. spend: <code>$${Number(tel.total_estimated_cost_usd || 0).toFixed(4)}</code></div>
    ${
      cal
        ? `<div class="mt-8"><strong>Isotonic PAV Calibration (n=${cal.sample_size} human reviews):</strong>
             Empirical accuracy <strong>${Math.round(cal.value_accuracy * 100)}%</strong> |
             Brier score <code>${cal.brier_before}</code> &rarr; <code>${cal.brier_after}</code> |
             Gate safety <strong>${Math.round(cal.curation_gate_safety * 100)}%</strong>
             ${cal.high_tier_accuracy != null ? `| High-tier accuracy <strong>${Math.round(cal.high_tier_accuracy * 100)}%</strong>` : ""}
           </div>`
        : `<div class="muted mt-8">Review at least 3 machine-extracted records in the Workbench to automatically fit live isotonic confidence calibration.</div>`
    }
  `;

  $("#audit-ledger").innerHTML = (ov.audit_events || [])
    .map(
      (ev) =>
        `<div class="result-row"><strong>#${ev.seq}</strong> <code>${esc(ev.event_type)}</code> by ${esc(ev.actor)} <span class="muted">(${esc(ev.event_hash)})</span></div>`
    )
    .join("");
}

$("#quality-resolve-tax-btn").addEventListener("click", async () => {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  try {
    toast("Resolving missing taxa against GBIF v2 + NCBI Taxonomy...");
    const res = await api(`/api/projects/${state.activeProjectId}/resolve-taxonomy`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ offline: false, limit: 100 }),
    });
    toast(`Resolved ${res.resolved}/${res.processed} taxa (${res.ncbi_assigned} NCBI TaxIDs assigned).`);
    await loadCompliance();
  } catch (err) {
    toast(`Taxonomy resolution failed: ${err.message}`, true);
  }
});

// ---------------- Explorer & Exports ----------------
async function loadExplorer() {
  if (!state.activeProjectId) {
    $("#explorer-tbody").innerHTML = `<tr><td colspan="8" class="muted">Create or select a project in Tab 1 to explore and export records.</td></tr>`;
    return;
  }
  const q = $("#explorer-search").value.trim();
  const ver = $("#explorer-verif").value;
  const params = new URLSearchParams();
  if (q) params.set("search", q);
  if (ver) params.set("verification", ver);
  const recs = await api(`/api/projects/${state.activeProjectId}/records?${params.toString()}`);

  $("#explorer-tbody").innerHTML = recs.length
    ? recs
        .map((r) => {
          const traitsStr = Object.entries(r.trait_payload || {})
            .filter(([, tv]) => tv.state === "reported")
            .map(([k, tv]) => `<code>${esc(k)}</code>=${esc(tv.numeric_value ?? tv.value ?? tv.ontology_curie ?? "")}`)
            .join(", ");
          const taxStr = r.ncbi_taxid
            ? `<code>NCBI:${esc(r.ncbi_taxid)}</code>`
            : r.canonical_species
              ? esc(r.canonical_species)
              : '<span class="muted">—</span>';
          return `<tr>
            <td><em>${esc(r.printed_name)}</em></td>
            <td>${taxStr}</td>
            <td>${statusPill(r.curation_status)}</td>
            <td>${statusPill(r.dwc_verification_status)}</td>
            <td><span class="pill">${esc(r.signal_type)}</span></td>
            <td>${traitsStr || '<span class="muted">—</span>'}</td>
            <td class="muted">${esc(r.primary_doi || r.primary_citation || "—")}</td>
            <td class="muted">${esc(r.pav_curated_by || "AI")}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="8" class="muted">No matching records.</td></tr>`;
}

$("#explorer-refresh").addEventListener("click", loadExplorer);

async function triggerExport(verifiedOnly) {
  if (!state.activeProjectId) return toast("Select a project first.", true);
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ verified_only: verifiedOnly }),
    });
    const box = $("#export-links");
    box.innerHTML =
      `<strong>Release ready (${res.record_count} rows):</strong>` +
      Object.entries(res.files)
        .map(([k, url]) => `<a class="btn btn-ghost" href="${url}" target="_blank">${esc(k)}</a>`)
        .join("") +
      `<a class="btn btn-ghost" href="${res.manifest_url}" target="_blank">MANIFEST.sha256</a>`;
    box.classList.remove("hidden");
    toast(`Exported ${res.record_count} record(s) with SHA-256 manifest.`);
  } catch (err) {
    toast(err.message, true);
  }
}

$("#export-full-btn").addEventListener("click", () => triggerExport(false));
$("#export-verified-btn").addEventListener("click", () => triggerExport(true));

// ---------------- Init ----------------
(async function init() {
  await loadCompute();
  await loadProjects();
})();

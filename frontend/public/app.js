const state = {
  projects: [],
  activeProjectId: null,
  records: [],
  selectedRecordId: null,
  compute: null,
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
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 4200);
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
    machine_draft: "pill-accent",
    PredictedByMachine: "pill-accent",
    needs_review: "pill-warn",
    legacy_curated: "pill-warn",
    conflicting_lit: "pill-warn",
    Unverified: "pill-warn",
    rejected: "pill-bad",
    mismatch: "pill-bad",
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
  if (btn.dataset.tab === "workbench") loadWorkbench();
  if (btn.dataset.tab === "corpus") loadDocuments();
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
    snapSel.innerHTML =
      data.builtin_snapshots.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("") ||
      `<option value="">(None bundled)</option>`;

    $("#hardware-box").innerHTML = `
      <div><strong>CPU / SoC:</strong> ${esc(hw.cpu_brand)} (${esc(hw.arch)})</div>
      <div><strong>Unified Memory:</strong> ${esc(hw.memory_gb)} GB</div>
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
        local_base_url: fd.get("local_base_url"),
        local_model_id: fd.get("local_model_id"),
        budget_limit_usd: parseFloat(fd.get("budget_limit_usd")) || 25,
      }),
    });
    toast("Compute routing configuration saved.");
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
  await loadProjectOverview();
  await loadDocuments();
  await loadWorkbench();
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
  $("#studio-rulebook").textContent = ov.rulebook?.markdown_body || "";
  $("#proposal-list").innerHTML = ov.proposals
    .map(
      (pr) =>
        `<div class="result-row"><strong>${esc(pr.proposal_type)}</strong>: ${esc(pr.proposed_label)} ${pr.target_curie ? `<code>${esc(pr.target_curie)}</code>` : ""} — <span class="muted">${esc(pr.rationale)}</span></div>`
    )
    .join("");
}

$("#bootstrap-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  try {
    toast("Compiling ontology & bootstrapping project...");
    const res = await api("/api/projects/bootstrap", { method: "POST", body: fd });
    toast(
      `Project "${res.name}" created (${res.class_count} ontology classes, ${res.compiled_slot_count} LinkML slots${
        res.legacy_import ? `, ${res.legacy_import.rows_imported} legacy rows imported` : ""
      }).`
    );
    e.target.reset();
    await loadProjects(res.project_id);
  } catch (err) {
    toast(`Bootstrap failed: ${err.message}`, true);
  }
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

// ---------------- Corpus & Pipeline ----------------
async function loadDocuments() {
  if (!state.activeProjectId) return;
  const docs = await api(`/api/projects/${state.activeProjectId}/documents`);
  const tb = $("#docs-tbody");
  if (!docs.length) {
    tb.innerHTML = `<tr><td colspan="7" class="muted">No PDFs ingested yet. Drop a PDF above or fetch from OpenAlex/Deep Research.</td></tr>`;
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
        <button class="btn btn-primary" onclick="runExtract('${d.sha256}', false)">Extract</button>
        <button class="btn btn-secondary" onclick="runExtract('${d.sha256}', true)">Demo Extract</button>
      </td>
    </tr>`
    )
    .join("");
}

window.runExtract = async function (sha256, useDemo) {
  if (!state.activeProjectId) return;
  try {
    toast(`Running extraction on ${sha256.slice(0, 10)}...`);
    const res = await api(`/api/projects/${state.activeProjectId}/documents/${sha256}/extract`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ use_demo_extractor: useDemo, enable_dual_extraction: !useDemo }),
    });
    toast(`Committed ${res.records_committed} record(s) ($${res.total_cost_usd.toFixed(4)}). Open Verification Workbench to review!`);
    await loadDocuments();
    await loadProjects(state.activeProjectId);
  } catch (err) {
    toast(`Extraction failed: ${err.message}`, true);
  }
};

$("#pdf-upload-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeProjectId) return toast("Select or bootstrap a project first.", true);
  const fd = new FormData(e.target);
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/documents/upload`, {
      method: "POST",
      body: fd,
    });
    toast(`Ingested ${res.original_filename} (${res.page_count} pp, mismatch=${res.mismatch_status}).`);
    e.target.reset();
    loadDocuments();
  } catch (err) {
    toast(`Upload failed: ${err.message}`, true);
  }
});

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
          (c, i) => `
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

window.selectRecord = function (recId) {
  state.selectedRecordId = recId;
  document.querySelectorAll(".queue-item").forEach((el) => el.classList.remove("selected"));
  const rec = state.records.find((r) => r.id === recId);
  if (!rec) return;

  // Highlight selected in queue
  const idx = state.records.findIndex((r) => r.id === recId);
  const items = document.querySelectorAll(".queue-item");
  if (items[idx]) items[idx].classList.add("selected");

  // Center pane: highlighted PDF page
  const anchor = rec.evidence_anchors?.[0];
  if (anchor) {
    $("#pdf-pane-title").textContent = `Source PDF — Page ${anchor.page_number} (${anchor.grounding_mode})`;
    const rawLink = $("#open-raw-pdf");
    rawLink.href = `/api/documents/${anchor.document_sha256}/pdf#page=${anchor.page_number}`;
    rawLink.classList.remove("hidden");
    $("#quote-banner").innerHTML = `<strong>Verbatim Quote:</strong> &ldquo;${esc(anchor.verbatim_quote)}&rdquo;`;
    $("#quote-banner").classList.remove("hidden");

    const bboxParam = anchor.bbox_json ? `?bboxes=${encodeURIComponent(JSON.stringify(anchor.bbox_json))}` : "";
    const imgUrl = `/api/documents/${anchor.document_sha256}/page/${anchor.page_number}/render${bboxParam}`;
    $("#pdf-render-wrap").innerHTML = `<img src="${imgUrl}" alt="Highlighted PDF page ${anchor.page_number}" />`;
  } else {
    $("#pdf-pane-title").textContent = "No Source PDF Attached (Legacy Row)";
    $("#open-raw-pdf").classList.add("hidden");
    $("#quote-banner").classList.add("hidden");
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

  $("#wb-detail").innerHTML = `
    <div class="info-box">
      <div><strong>Printed Name:</strong> <em>${esc(rec.printed_name)}</em></div>
      <div><strong>Canonical / NCBI:</strong> ${esc(rec.canonical_species || "—")} | TaxID: ${esc(rec.ncbi_taxid ?? "—")}</div>
      <div class="row wrap mt-8">${statusPill(rec.curation_status)} ${statusPill(rec.dwc_verification_status)} <span class="pill">${esc(rec.signal_type)}</span></div>
      <div class="muted mt-8">DOI: ${esc(rec.primary_doi || "—")} | Curator: ${esc(rec.pav_curated_by || "AI")}</div>
      ${rec.notes ? `<div class="muted mt-8"><strong>Notes:</strong> ${esc(rec.notes)}</div>` : ""}
    </div>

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

// Keyboard shortcuts inside Verification Workbench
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
  if (!state.activeProjectId) return;
  const [comp, ov] = await Promise.all([
    api(`/api/projects/${state.activeProjectId}/compliance`),
    api(`/api/projects/${state.activeProjectId}/overview`),
  ]);

  const humanVerified = comp.by_verification_status?.ValidatedByHuman || 0;
  const needsRev = comp.by_curation_status?.needs_review || 0;

  $("#compliance-kpis").innerHTML = `
    <div class="kpi"><div class="val">${comp.total_records}</div><div class="lbl">Total Records</div></div>
    <div class="kpi"><div class="val">${humanVerified}</div><div class="lbl">ValidatedByHuman</div></div>
    <div class="kpi"><div class="val">${needsRev}</div><div class="lbl">Needs Review Queue</div></div>
    <div class="kpi"><div class="val">${Math.round(comp.quote_grounding_rate * 100)}%</div><div class="lbl">Quote Grounding</div></div>
    <div class="kpi"><div class="val">${Math.round(comp.citation_compliance_rate * 100)}%</div><div class="lbl">Citation Compliance</div></div>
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

  $("#audit-ledger").innerHTML = (ov.audit_events || [])
    .map(
      (ev) =>
        `<div class="result-row"><strong>#${ev.seq}</strong> <code>${esc(ev.event_type)}</code> by ${esc(ev.actor)} <span class="muted">(${esc(ev.event_hash)})</span></div>`
    )
    .join("");
}

// ---------------- Explorer & Exports ----------------
async function loadExplorer() {
  if (!state.activeProjectId) return;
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
          return `<tr>
            <td><em>${esc(r.printed_name)}</em></td>
            <td>${statusPill(r.curation_status)}</td>
            <td>${statusPill(r.dwc_verification_status)}</td>
            <td><span class="pill">${esc(r.signal_type)}</span></td>
            <td>${traitsStr || '<span class="muted">—</span>'}</td>
            <td class="muted">${esc(r.primary_doi || r.primary_citation || "—")}</td>
            <td class="muted">${esc(r.pav_curated_by || "AI")}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="7" class="muted">No matching records.</td></tr>`;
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

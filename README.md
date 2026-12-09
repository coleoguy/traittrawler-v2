# TraitTrawler 2.0

**Ontology-First, Evidence-Hardened Scientific Trait Extraction & Curation Platform**

TraitTrawler 2.0 turns domain ontologies (OLS4, `.obo`, `.owl`, or working `.tsv`)—optionally paired with legacy lab spreadsheets (`.csv`/`.tsv`/`.xlsx`)—into a verifiable, provenance-locked scientific trait database. Every machine-extracted value must be anchored to a literal verbatim quote or figure crop inside a SHA-256 content-addressed PDF, validated by deterministic biological & ontology hooks, and separated by a strict epistemic wall (`PredictedByMachine` vs. `legacy_curated` vs. `ValidatedByHuman`).

---

## Key Capabilities

- **Ontology-First Project Bootstrap (Tab 1)**:
  - Point at any live **OLS4** URL (e.g. Tree of Sex Ontology `https://toso.tol.sanger.ac.uk/ontologies/toso`), a bundled snapshot (`snapshots/toso-2026-05-18/`), or upload `.obo`/`.owl`/`.tsv`.
  - Runs an automated **Ontology Hygiene Audit** (duplicate labels, missing definitions, typos, baseURI mismatches) and offers an **Interactive Branch Picker** before auto-compiling **LinkML YAML** and seeding an **Editable Versioned Rulebook** (`v1.0.0` → `v1.1.0`…).
  - Export hygiene bugs and curator term/synonym proposals directly as a **GitHub Issue (`.md`)** or **ROBOT Template (`.tsv`)** for ontology maintainers.
  - Optionally profile & import existing lab spreadsheets strictly as `legacy_curated` (`dwc:identificationVerificationStatus = Unverified`) without ever mixing them into verified data.

- **Corpus Ingestion, Apple Vision OCR & Background Queue (Tab 2)**:
  - Drag-and-drop **multi-PDF batch upload** with SHA-256 deduplication, metadata mismatch checking, and scanned-PDF detection.
  - Built-in **native macOS Apple Vision OCR** (compiles a tiny Swift `Vision` helper on Apple Silicon) to recover text **and exact PDF bounding boxes** from scanned 1940s–1990s papers.
  - Literature discovery via **OpenAlex** + **Deep Research DOI report importer** + 5-source OA PDF cascade (including bioRxiv `10.64898`).
  - Persistent SQLite **Background Batch Job Queue** (`batch_extract`, `batch_ocr`, `resolve_taxonomy`) with live SSE progress bars, **Pause / Resume / Cancel**, and automatic pausing on API budget or CLI subscription quota limits.

- **Split-Pane Verification Workbench (Tab 3)**:
  - Keyboard-driven (`A` Confirm, `E` Save Edit, `C` Conflicting, `X` Reject) review queue paired with **yellow-highlighted source PDF page renders** and **cropped figure/table Vision previews**.
  - **Side-by-Side Extractor A vs. Extractor B Diff** highlighting disagreements with one-click **Load** buttons into the 5-state trait editor (`reported`, `not_reported`, `unresolved`, `conflicting`, `not_applicable`).
  - Every human decision stamps your **Curator ORCID** (`pav:curatedBy`) and appends to a **hash-chained `AuditEvent` ledger**.

- **Quality, Calibration & GoaT Compliance Lab (Tab 4)**:
  - Deterministic **universal & schema-driven hooks** (quote grounding, citation required, verbatim name preservation, 5-state integrity, ontology term validity, project-defined LinkML/schema bounds & allowed branch CURIEs, and secondary compilation guard—plus opt-in per-project custom hooks).
  - Live **Isotonic PAV Confidence Calibration** auto-fitted from human review decisions + LLM token/spend telemetry.
  - Live locally-cached **GBIF v2 + NCBI E-utilities TaxID** resolution for **GoaT** compatibility.

- **Reproducible Scientific Exports (Tab 5)**:
  - One-click **Full** or **Verified-Only (`ValidatedByHuman`)** release bundles: canonical `.tsv`, `.jsonl`, **GoaT NCBI `.tsv`**, compiled LinkML `.yaml`, standalone HTML **Evidence Bundle**, and cryptographic `MANIFEST.sha256`.

- **Universal Compute & Model Hub (Tab 6)**:
  - Mix and match **Apple Silicon local MLX / Ollama** (including LAN M4 Max inference), **BYO flat-rate subscription CLIs** (`claude`, `codex`, `gemini` — zero password scraping), and **pay-per-token cloud APIs** (keys encrypted in macOS Keychain — never plaintext) across **Extractor A**, **Extractor B**, and **Figure / Table Vision**, persisted to `~/.traittrawler-v2/routing_config.json`.

---

## Quick Start (macOS)

### Option 1: Double-Click Launcher
Double-click [`TraitTrawler.command`](./TraitTrawler.command) in Finder. It boots the local server and opens **http://127.0.0.1:8420/** automatically.

### Option 2: Terminal
```bash
uv sync --project backend
uv run --project backend traittrawler serve --host 127.0.0.1 --port 8420
```
Then open **http://127.0.0.1:8420/** in your browser.

---

## Running Local LLMs on an Apple M4 Max (Free Unlimited Extraction)

On your M4 Max (36–48+ GB unified memory), run the bundled setup script:

```bash
./scripts/setup_m4_max.sh
```

To share your M4 Max's local MLX server with another Mac on your lab/home Wi-Fi:

```bash
TT_MLX_HOST=0.0.0.0 ./scripts/setup_m4_max.sh
```

Then in **Tab 6 → Compute & Model Hub**, set **Local / LAN Server URL** to `http://<M4-MAX-IP>:8080/v1` and route Extractor A or B to **Local MLX / Ollama / LAN Mac**.

---

## Using Existing Paid Subscriptions (\$200/mo Plans)

TraitTrawler 2.0 supports official vendor CLIs via OAuth—no browser cookies or password scraping:
- **Claude Max**: install `claude` (Claude Code CLI) and run `claude login`
- **ChatGPT Pro**: install `codex` (OpenAI Codex CLI) and run `codex login`
- **Google AI Pro / Ultra**: install `gemini` (Gemini CLI) and authenticate

Tab 6 automatically detects installed CLIs and lets you assign them as **Extractor A** or **Extractor B** with quota-aware auto-pausing.

---

## Development & Tests

```bash
# Lint
uv run --project backend ruff check --config backend/pyproject.toml backend/src tests

# Run full test suite (includes native macOS Apple Vision OCR test)
uv run --project backend pytest -v -c backend/pyproject.toml tests
```

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) for the full technical design, data model, and zero-trust invariants.

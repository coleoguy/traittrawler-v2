# TraitTrawler 2.0 — Software Architecture Blueprint

> [!NOTE]
> **Purpose**: This blueprint plans the full architectural overhaul of **TraitTrawler** into a GUI-driven, evidence-hardened literature extraction and curation platform that seamlessly combines **local compute resources** and **cloud APIs**. It synthesizes:
> 1. **Forensic lessons from TraitTrawler v1–v6** (across *Coleoptera karyotypes*, *Sleep duration*, *Tau*, and *Selfing rate*, plus Anna Burnett's and Madison Anderson's human audits and the `context.md` Tree of Sex 2.0 design).
> 2. **The Berkeley Lab / Monarch Initiative talk** (*Harry Caufield*, `GMT20260805-130505_Recording_1920x1080.mp4`, 68 min) on **LinkML**, **OAK**, **dismech**, and agentic curation—plus the crucial Q&A critiques from the Tree of Sex consortium (Kamil Jaron, Cibele Sotero-Caio, Caitlin McDonough-Goldstein).

---

## 1. Synthesis: What We Learned Before Designing

### 1.1 Key Takeaways from Harry Caufield's Talk (`dismech` / Berkeley Lab) & Q&A

Harry Caufield (Chris Mungall's group, LBNL / Monarch Initiative) demonstrated **dismech** (`dismech.monarchinitiative.org` — 1,800+ agent-curated disorder mechanism records) and its reusable open-source curation stack:

| Concept from Talk | Why It Matters for TraitTrawler 2.0 |
| :--- | :--- |
| **Schema-First with LinkML** | Define record shape *before* extraction in human-readable LinkML YAML. LinkML auto-generates Pydantic models, JSON Schema, SQL DDL, and TSV/Parquet serializers—eliminating ad-hoc schema drift (`schema.json.pre_v17/18/19`). |
| **Never Let LLMs Recall IDs (OAK + `linkml-term-validator`)** | LLMs hallucinate or mis-assign ontology & taxon IDs from memory. Grounding must happen via deterministic tool lookup against pinned OBO/OWL ontologies (NCBI Taxon, PATO, UBERON, CL, GO, SO, ENVO, Tree of Sex ontology) using **Ontology Access Kit (OAK)**, checking for obsolete terms and hierarchy specificity. |
| **Deterministic Evidence Checking (`linkml-reference-validator`)** | As Kamil Jaron asked in Q&A, probabilistic LLMs cannot be trusted to verify their own quotes. Source texts must be cached locally and checked via deterministic string/anchor validation *outside* the model. |
| **Deep Research Upstream, Primary Reading Downstream** | Use deep-research agents (Edison/Falcon, OpenAI, Claude, Perplexity) to discover literature leads, then force extraction workers to read the primary PDFs themselves to populate LinkML records. |
| **The Bottleneck Has Shifted to Human Review** | Agents draft records far faster than domain experts can verify, and they are **confidently wrong**—flattening ongoing scientific debates, misattaching quotes that don't actually support a claim, and missing polysemy. |
| **Compliance Dashboard & Embedding Explorer** | Track dataset-wide evidence compliance scores (e.g., 89% in `dismech`) and embed curated records to visualize clusters, surface gaps, detect polysemy, and catch outliers. |
| **Q&A Breakthrough (Kamil Jaron & Cibele Sotero-Caio)** | **GitHub PRs do NOT scale to hundreds of non-technical biologists.** Curation must move into a **Stack Overflow-style GUI review queue** with ORCID login, one-click PDF inspection, and a **hard wall separating AI-extracted records from human-verified records**. |

### 1.2 Forensic Audit of TraitTrawler v1–v6

TraitTrawler v6 already pioneered several capabilities that go *beyond* `dismech` (multi-source OA PDF fetching, page-level PDF provenance, isotonic confidence calibration, DwC/PAV/PROV-O standards, primary-vs-compilation lineage). At the same time, the verification audits exposed exact structural failure modes the overhaul must permanently eliminate:

| What v1–v6 Got Right (Preserve & Elevate) | Where v1–v6 Broke (Fix by Architecture) |
| :--- | :--- |
| Content-addressed PDFs (`sha256`) + verbatim quote + ±10-word context | **Flat-file state sprawl**: `results.csv`, `ledger.jsonl.pre_*`, 601 `claims/` files, hardcoded `/Users/blackmon/Desktop/...` paths, brittle `migrate_v15..v19.py` scripts |
| Deterministic Python validation hooks (`Pass`/`Fail`, hard vs soft) | **Single-extractor bias**: confident off-by-1 karyotype errors (Madison's audit), ungrounded rows, and silent flattening of scientific conflicts |
| Isotonic confidence calibration + HTML evidence bundles | **Silent name corruption**: common names silently converted to Latin binomials without preserving verbatim text; spelling errors (`Triodes` vs `Trichodes`); **stale GBIF v1 API** (frozen 2023) & subspecies collapse |
| 5-source OA cascade (OpenAlex, Unpaywall, EuropePMC, bioRxiv incl. `10.64898`, CrossRef) + manual PDF drop-in | **Figure blindness & monograph under-recall**: Anna flagged figure-only papers (Yano 2024) emitting `NA` rows from captions; Smith & Virkki 1978 yielded only 481 of 1,787 species (**27% recall**); 4/9 seed PDFs mislabeled |
| Primary vs compilation separation + `compilation_drift_flag` | **Provenance leaks**: 609 pre-2014 Coleoptera rows missing citations; NUL-byte ligature corruption from raw PDF text extraction |
| DwC + PAV + PROV-O metadata columns | **High-friction curation**: human verification happened in Excel/CSV workbooks disconnected from the source PDFs and audit ledger |

---

## 2. Core Architectural Principles ("Hard Evidence, Minimum Mistakes")

TraitTrawler 2.0 is governed by six non-negotiable invariants enforced in code—never merely requested in prompts:

1. **Zero-Trust Evidence Invariant**: No extracted claim can be committed unless its source document exists in the content-addressed blob store (`sha256`), and its `verbatim_quote` (or figure/table bounding box) passes deterministic grounding against the cached page text or rendered crop *outside* the LLM.
2. **Separation of Capture, Grounding, Validation, and Writing**:
   - **Capture**: Two independent extractors (ideally different models or distinct prompts/modalities) read the source independently and produce raw candidate claims.
   - **Grounding**: Deterministic code—never LLM memory—resolves species names (preserving `printed_name` verbatim!) and ontology terms against **pinned local snapshots** (NCBI Taxon, GBIF/CoL, OTL, OBO/Tree of Sex ontology via OAK).
   - **Validation**: LinkML schema checks + `linkml-reference-validator` + `linkml-term-validator` + trait-specific Python hooks + cross-paper outlier & method-drift checks.
   - **Single Writer**: Only one transactional service writes to the database and append-only audit ledger. No LLM or worker agent ever edits database tables or export files directly.
3. **Five Explicit Field States**: Every trait field supports five formal states (`reported`, `not_reported`, `unresolved`, `conflicting`, `not_applicable`) so absence of evidence or genuine literature disagreement is preserved rather than coerced into `NULL` or a guessed value.
4. **Hard Epistemic Wall (`PredictedByMachine` vs `ValidatedByHuman`)**: AI-generated rows and human-verified rows are strictly distinguished at the database level (with full DwC/PAV/PROV-O attribution and curator ORCID). Downstream exports can filter to human-verified-only, calibrated high-confidence, or full corpus in one click.
5. **Versioned, Gated Rulebook**: Extraction skills, synonym tables, notation rules, and trait hooks live in a versioned **Rulebook**. Any change to the rulebook or model config is automatically regression-tested against a held-out validation split before promotion (directly supporting the 250-paper benchmark design in `context.md`).
6. **Local-First, Bring-Your-Own-Compute by Design**: Runs locally on Apple Silicon (e.g., an **M4 Max** with 36–48 GB unified RAM and 410–546 GB/s bandwidth, plus optional LAN offloading to a second Mac) using SQLite + native **MLX/MLX-VLM** + local OCR/layout tools, while giving users an easy GUI to plug in **existing paid memberships** (Claude Max, ChatGPT Pro, Gemini via their official CLIs), **pay-per-token / Batch API keys**, or **Deep Research** reports—and cleanly scales to a shared lab/consortium web server (Postgres + ORCID auth) for Tree of Sex and CURE courses.
7. **Ontology-First Entry Point (Zero-Code Bootstrap)**: Biologists should never have to hand-write LinkML YAML to start a project. You start the software by supplying **an ontology** (`.owl`, `.obo`, `.json`, OBO Foundry ID, GitHub URL, or working term TSV)—or **an ontology plus an existing database spreadsheet** (`.csv`, `.tsv`, `.xlsx`). TraitTrawler inspects them automatically via OAK, compiles the internal LinkML schema, seeds the Rulebook from ontology definitions and synonyms, maps existing spreadsheet columns to pinned CURIEs, and immediately generates a taxonomic coverage/gap map and evidence-hardening queue.

---

## 3. High-Level System Architecture

```mermaid
flowchart TB
    subgraph UI["GUI Front End (React + TypeScript + pdf.js — Web or Tauri Desktop)"]
        UI1["1. Project & Schema Studio\n(LinkML + OAK + Hooks + Rulebook)"]
        UI2["2. Corpus & Pipeline Manager\n(Search, OA Fetch, PDF Drop, Live DAG)"]
        UI3["3. Verification Workbench\n(Split-Pane PDF + Review Queue)"]
        UI4["4. QA, Benchmark & Embeddings Lab\n(Compliance, Calibration, UMAP)"]
        UI5["5. Explorer & Release Builder\n(SQL/Faceted Query, Parquet, DwC-A, GoaT)"]
        UI6["6. Compute & Model Hub\n(MLX/Ollama, Official CLIs, API Vault, Routing)"]
    end

    subgraph API["Local / Server Orchestrator (Python 3.12+ FastAPI + SSE)"]
        CTRL["Pipeline Controller & Job Queue\n(DAG Scheduler, Checkpoints, Pacing & Budgets)"]
        ROUTER["4-Mode Universal Model Router\n(Local MLX/Ollama | Official Sub CLIs | Cloud/Batch APIs)"]
        WRITER["Single Schema-Enforced Writer\n(Transactional Commit + Audit Ledger)"]
    end

    subgraph PIPE["Extraction & Verification Engine"]
        ING["PDF Ingestion & Layout\n(PyMuPDF, Docling/Marker, OCR, Mismatch Check)"]
        EXTA["Extractor A\n(e.g., Claude Max CLI / Frontier API)"]
        EXTB["Extractor B\n(e.g., Codex/Gemini CLI or Local M4 Max MLX)"]
        GND["Deterministic Grounding\n(OAK + Pinned NCBI/GBIF/OTL)"]
        VAL["Deterministic Validators\n(LinkML + Quote Anchor + Trait Hooks + Outlier QC)"]
        CAL["Calibration & Triage\n(Isotonic Calibrator + Disagreement Scorer)"]
    end

    subgraph STORE["Unified Storage Layer (Portable Project Bundle / Postgres)"]
        DB[("SQLite WAL / PostgreSQL\n(Normalized Tables + Audit Log)")]
        BLOBS[("Content-Addressed Blob Store\n(PDFs by SHA-256, Crops, OCR)")]
        VEC[("Local Vector Index\n(sqlite-vec / LanceDB)")]
        SNAP[("Pinned Snapshots\n(OBO/OWL, NCBI Taxon, GBIF/CoL)")]
    end

    UI <-->|"REST + SSE Live Events"| API
    CTRL --> ING
    ING --> EXTA & EXTB
    EXTA & EXTB -->|"via Universal Router"| ROUTER
    EXTA & EXTB --> GND
    GND --> SNAP
    GND --> VAL
    VAL --> CAL
    CAL --> WRITER
    WRITER --> DB
    ING --> BLOBS
    WRITER --> VEC
    UI3 -->|"Stream PDF + BBox Highlights"| BLOBS
    UI3 -->|"Human Review Decisions"| WRITER
```

### Recommended Technology Stack

| Layer | Choice | Rationale |
| :--- | :--- | :--- |
| **Backend & Orchestrator** | **Python 3.12+ (FastAPI + Pydantic v2 + SQLAlchemy 2.0 + Alembic)** | Native home of LinkML, OAK, PyMuPDF, Docling, `scikit-learn` (isotonic calibration), `litellm`, and scientific Python (`pyarrow`/`parquet`). |
| **GUI Front End** | **React 19 + TypeScript + Vite + Tailwind CSS + `pdf.js` + TanStack Table** | Best-in-class split-pane PDF highlighting, virtualized 50k+ row tables, fast keyboard-driven review queues, and interactive UMAP/compliance charts. |
| **Packaging / Deployment** | **Dual-mode**: Local desktop app (**Tauri** or one-command `uv run traittrawler` launching browser) **OR** shared lab/consortium web server (Docker + Postgres + ORCID OAuth) | Single codebase serves both a solo PI on a MacBook Pro and a 100-student CURE course or Tree of Sex consortium. |
| **Database** | **SQLite (WAL mode)** by default; **PostgreSQL** via SQLAlchemy DSN for multi-user servers | Zero external dependencies locally (a project is a single portable folder); zero code rewrite to scale to multi-user consortium hosting. |
| **Task Execution** | **Embedded SQLite-backed async worker pool** (pause/resume/retry per paper, live SSE progress) | No Redis/Celery overhead for biologists; survives laptop sleep, crashes, and rate limits cleanly. |
| **Schema & Ontologies** | **LinkML** + **OAK (`oaklib`)** + **`linkml-reference-validator`** | Direct interoperability with Berkeley Lab / Monarch / OBO Foundry / Tree of Sex ontology ecosystem. |
| **Local Vector Search** | **`sqlite-vec`** (or **LanceDB**) + local `sentence-transformers` / MLX embeddings | Powers semantic deduplication, polysemy detection, and the dismech-style Embedding Explorer at zero API cost. |

---

## 4. Universal Model & Compute Router (Local + Subscriptions + APIs)

Academic labs rarely operate on a single billing model: a PI may already pay for **Claude Max (\$200/mo)**, **ChatGPT Pro (\$200/mo)**, and a **Google AI / Gemini membership**, own an **Apple M4 Max** (410–546 GB/s bandwidth, 36–48 GB+ unified RAM) alongside an M1 Pro, *and* hold AWS Bedrock or direct API credits for large overnight crawls. TraitTrawler 2.0 treats all of these as first-class, pluggable backends behind one **Universal Model Router**:

```mermaid
flowchart LR
    TASK["Pipeline Stage Task"] --> ROUTE{"Role Routing Policy\n(Configured in GUI)"}

    ROUTE -->|"Deterministic / Symbolic"| T0["Tier 0: Local CPU/ANE/SQLite ($0)\n• PyMuPDF + Docling layout/tables\n• Apple Vision / Surya OCR\n• Quote & regex grounding\n• OAK + NCBI/GBIF v2 lookup\n• LinkML & Python hooks\n• Local embeddings & UMAP"]

    ROUTE -->|"High-Volume Screening,\nLocal Vision, or Extractor B"| T1["Tier 1: Local Apple Silicon / GPU ($0)\n• MLX-LM & MLX-VLM (M4 Max: 25–40+ tok/s)\n• Ollama / LM Studio / vLLM\n• Optional LAN Mac worker (e.g., M1 Pro)\n• Abstract triage, mismatch check\n• Local 27B–32B Extractor B"]

    ROUTE -->|"Existing $200/mo Plans\n(No Extra Token Bill)"| T2A["Tier 2A: Official Subscription CLIs\n• Claude Code CLI (claude — Claude Max)\n• OpenAI Codex CLI (codex — ChatGPT Pro)\n• Gemini CLI (gemini — Google AI)\n• OAuth handled by official CLI\n• Quota-aware pacing & auto-pause"]

    ROUTE -->|"High-Concurrency /\nOvernight Batch Crawls"| T2B["Tier 2B: Cloud & Batch APIs\n• Anthropic, OpenAI, Gemini, Bedrock, OpenRouter\n• Keys stored in OS Keychain (never plaintext)\n• 50%-off Batch API mode\n• Hard dollar caps & cost-per-paper meter"]

    ROUTE -->|"Upstream Lead Discovery"| T2C["Tier 2C: Deep Research Handoff\n• ChatGPT Pro / Claude / Gemini Deep Research\n• Prompt pack export + one-click report import"]
```

### How the 4 Access Modes Work Cleanly & Safely

| Mode | Backends Supported | Auth & Security | Strengths & Tradeoffs |
| :--- | :--- | :--- | :--- |
| **1. Local Models (M4 Max First-Class)** | **MLX-LM / MLX-VLM** (native Apple Silicon), **Ollama**, **LM Studio**, **vLLM**, plus optional **LAN worker URL** (so your M1 Pro can assist your M4 Max over Wi-Fi/Ethernet) | Localhost / LAN only; zero credentials | **\$0 marginal cost**, fully private/offline. On an **M4 Max**, 27B–32B quantized models + local vision-language models run fast enough to serve as a true **heterogeneous Extractor B** alongside a cloud frontier Extractor A. |
| **2. Official Subscription CLI Bridges ("BYO Plan")** | **`claude`** (Claude Code CLI → uses your **Claude Max \$200/mo** plan), **`codex`** (OpenAI Codex CLI → uses your **ChatGPT Pro \$200/mo** plan), **`gemini`** (Gemini CLI → uses your **Google AI / Gemini** membership) | Delegated 100% to each vendor's official CLI OAuth login—TraitTrawler never asks for passwords, never scrapes web UIs, and invokes the official headless CLI with structured JSON output | Lets you run **heterogeneous Claude + GPT + Gemini dual extraction** using memberships you already pay for! *Caveat*: subject to each plan's rolling rate/quota windows and lower parallelism than paid APIs—so TraitTrawler includes **built-in concurrency throttles, quota-limit detection, graceful pause/resume, and optional automatic failover**. |
| **3. Cloud Pay-Per-Token & Batch APIs** | **Anthropic API**, **OpenAI API**, **Google Gemini API**, **AWS Bedrock** (e.g., for Amazon Research Award credits), **OpenRouter**, any OpenAI-compatible endpoint | Encrypted in **OS Keychain** (`keyring` on macOS Keychain / Windows Credential Manager / Linux Secret Service)—never written to plaintext config files or git | Highest throughput, guaranteed strict JSON schema mode, **50% cheaper Batch API** for 1,000+ paper crawls, and exact per-paper dollar tracking with hard spend stop-switches. |
| **4. Deep Research Web Handoff** | **ChatGPT Pro Deep Research**, **Claude Research**, **Gemini Deep Research**, **Edison/Falcon** | Manual copy/paste or file import in GUI | Exploits the generous Deep Research allowances bundled in \$200/mo plans as an upstream literature-discovery feeder (matching Harry Caufield's `dismech` workflow). |

> [!IMPORTANT]
> **Why keep all 4 modes behind one adapter interface?** Consumer subscriptions (`claude`, `codex`, `gemini` CLIs) have rolling usage caps and evolving vendor policies for automated workloads, while raw APIs cost money per token and local models trade peak reasoning for zero cost. Because every pipeline stage calls a single uniform `ModelProvider` contract (with strict Pydantic/LinkML schema validation on every response), you can run **Claude Max CLI + Local M4 Max MLX** on Tuesday, switch to **AWS Bedrock / Anthropic Batch API** for a 3,000-paper grant run on Friday, or hand a project to a grad student using **Gemini CLI + Ollama**—with zero code changes.

### Ready-Made Routing Presets (Editable per Stage in GUI)
- **Subscription Power Pack (Recommended for your setup)**: Triage & OCR on **M4 Max Local** → Extractor A via **Claude Max (`claude` CLI)** → Extractor B via **ChatGPT Pro (`codex` CLI)** or **M4 Max MLX 32B** → Figure Vision via **Gemini / Claude** → Adjudication via **Claude Opus / GPT Pro**.
- **Grant / High-Throughput Batch Mode**: Triage on **M4 Max Local** → Extractor A via **Anthropic Batch API** (50% off) → Extractor B via **Gemini Batch API** or **M4 Max MLX 32B**.
- **Zero-Dollar / Offline Lab Mode**: Everything runs locally on **M4 Max MLX-LM + MLX-VLM + Docling + Apple Vision**.

---

## 5. Deep-Dive: Solving TraitTrawler's Hardest Scientific Failure Modes

### 5.1 PDF Ingestion, Mismatch Detection, Monograph Recall & Figures
- **Ingestion Hygiene**: Every PDF (whether fetched via the 5-source OA cascade, EZproxy/VPN, or dropped into the GUI) is hashed (`sha256`), sanitized (fixing NUL-byte ligatures, soft hyphens, smart quotes), and checked against its expected DOI/title/authors **before** extraction—catching mislabeled PDFs immediately.
- **Layout-Aware Parsing (Docling / PyMuPDF)**: Converts PDFs into structured blocks with **exact page bounding boxes**: prose paragraphs, parsed tables (preserving merged headers and multi-page continuations), and cropped figure panels + captions.
- **Solving Low Recall on Monographs (Smith & Virkki 1978 Problem)**: Instead of feeding a 200-page book into one context window (where LLMs silently stop after ~25% of rows), a **Table/Monograph Enumeration Stage** deterministically detects every species-bearing table/page range, slices it into overlapping page chunks (e.g., 2–4 pages per job), extracts row-by-row with a row-count completeness verifier, and tracks page-by-page coverage in the GUI.
- **Solving Figure-Locked Data (Yano 2024 Problem)**: When caption keywords indicate quantitative data absent from prose/tables, the pipeline automatically renders high-DPI crops of the figure panel, dispatches a Vision-LLM extractor (plus optional interactive digitizer assist in the GUI), tags rows explicitly as `signal_type = figure_extracted` with the saved crop image attached, and **never** allows caption-only `NA` rows to pollute primary records.

### 5.2 Grounding, Taxonomy & Ontology Engine
- **Verbatim Name Preservation**: Every row stores `printed_name` (exact string as written in the paper, including common names or typos) alongside deterministically resolved `canonical_species`, `subspecies`, `taxon_rank`, `ncbi_taxid` (join key to **GoaT**), `gbif_usage_key` (using **GBIF v2 / Catalogue of Life**, replacing the frozen 2023 v1 endpoint), `otl_ott_id`, and `resolution_status` (`exact`, `synonym`, `fuzzy_needs_review`, `common_name_mapped`, `unresolved`).
- **Pinned Ontology Snapshots**: Each project pins exact versions (commit SHA / release date) of its ontologies (e.g., Tree of Sex ontology, PATO, UBERON, ENVO, NCBI Taxon) so identifiers never drift mid-project. Every ontology term is validated via OAK + `linkml-term-validator` with label/definition cross-check.
- **Primary vs. Compilation Lineage**: First-class distinction between `source_document` (the PDF on disk where the quote is verified) and `primary_citation` (the original study). Compilations (e.g., Capellini 2008, Zepelin 2005, Serrano 1998) act as explicit verification bridges without overwriting primary attribution, and automatically cross-check against primary rows to flag **method/window divergence** (not conflated with transcription errors).

### 5.3 Normalized Database Schema (Core Entities)

```mermaid
erDiagram
    PROJECT ||--o{ SCHEMA_VERSION : "versions (LinkML)"
    PROJECT ||--o{ RULEBOOK_VERSION : "versions (Skills/Hooks)"
    PROJECT ||--o{ CANDIDATE : "discovers"
    CANDIDATE ||--o| DOCUMENT : "fetches (SHA-256)"
    DOCUMENT ||--o{ DOCUMENT_PAGE : "parses layout/OCR"
    DOCUMENT ||--o{ EXTRACTION_RUN : "processed by (A & B)"
    EXTRACTION_RUN ||--o{ RAW_CLAIM : "emits"
    RAW_CLAIM }o--|| CANONICAL_RECORD : "adjudicated into"
    CANONICAL_RECORD ||--|{ EVIDENCE_ANCHOR : "grounded by (quote + bbox)"
    CANONICAL_RECORD ||--o{ VALIDATION_RESULT : "checked by hooks"
    CANONICAL_RECORD ||--o{ CURATION_REVIEW : "reviewed by human (ORCID)"
    CANONICAL_RECORD }o--|| TAXON_RESOLUTION : "pinned snapshot"
    PROJECT ||--o{ BENCHMARK_ITEM : "sealed/open eval"
    PROJECT ||--o{ AUDIT_EVENT : "append-only ledger"
```

Key design details:
- **`CANONICAL_RECORD`** stores core universal columns (`record_id`, `project_id`, `printed_name`, `taxon_id`, `field_state` ∈ {`reported`, `not_reported`, `unresolved`, `conflicting`, `not_applicable`}, `signal_type`, `curation_status` ∈ {`machine_draft`, `needs_review`, `human_verified`, `human_edited`, `rejected`, `conflicting_lit`}, `dwc_basisOfRecord`, `dwc_identificationVerificationStatus`, `calibrated_confidence`, `confidence_tier`, `primary_doi`, `is_compilation`) plus a **LinkML-validated `trait_payload` JSONB/JSON** column (materialized into typed columns/views on export!).
- **`EVIDENCE_ANCHOR`** stores `document_sha256`, `page_number`, `verbatim_quote`, `context_before_10w`, `context_after_10w`, `bbox_json` (for exact yellow highlighting in the GUI PDF viewer!), `crop_blob_path` (for figures/tables), `grounding_mode` (`strict_substring`, `normalized_substring`, `bbox_ocr`, `figure_crop`, `failed`), and `grounding_score`.
- **`CURATION_REVIEW`** records immutable human actions (`reviewer_orcid`, `action`, `previous_payload`, `new_payload`, `rationale`, `rulebook_feedback`, `timestamp`). Human feedback can be promoted directly into a candidate Rulebook update!

---

## 6. GUI Front End Design: Six Integrated Workspaces

The GUI replaces CLI commands, scattered Markdown checkpoints, Excel audits, and GitHub PRs with a fast, biologist-friendly interface:

### Workspace 1: Ontology-First Project & Schema Studio *(The Front Door)*
Instead of editing YAML by hand, every new project launches through an interactive **Ontology (+ Optional Spreadsheet) Bootstrap Wizard**:

```mermaid
flowchart LR
    IN1["Start A: Ontology Only\n(.owl, .obo, .json, OBO ID,\nGitHub URL, or Term TSV)"] --> OAK["OAK Ontology Parser\n& Snapshot Pinner"]
    IN2["Start B: Ontology +\nExisting Database Spreadsheet\n(.csv, .tsv, .xlsx)"] --> OAK
    IN2 --> PROF["Spreadsheet Profiler\n(Types, Ranges, Citations, Taxa)"]
    OAK --> PICK["Interactive GUI Picker & Mapper\n• Select target ontology branches\n• Map spreadsheet cols -> CURIEs\n• Flag unmapped/polysemous values"]
    PROF --> PICK
    PICK --> OUT1["Auto-Compiled LinkML Schema\n(+ 5-State & Provenance Base)"]
    PICK --> OUT2["Seeded Rulebook v1.0\n(Definitions, Synonyms, Ranges)"]
    PICK --> OUT3["Legacy Baseline & Gap Map\n(legacy_curated rows + DOI queue\nfor evidence hardening & gap-filling)"]
```

- **Path A — Ontology-Only Bootstrap**: Drop in a local `.owl`/`.obo`/`.json` file, paste an **OLS4 web/API URL** (e.g., `https://toso.tol.sanger.ac.uk/ontologies/toso` — TraitTrawler auto-discovers the OLS4 v2 REST API, downloads all classes/properties, and pins a local JSON+OBO snapshot with SHA-256), a GitHub repo URL, an OBO Foundry ID, or a pre-release working term TSV. On import, TraitTrawler runs an automatic **Ontology Hygiene Audit** (flagging duplicate labels like `Karyotype` `TOSO:0000082`/`TOSO:0000099` and `ploidy`, sparse definitions, missing synonyms, label typos, and IRI/baseUri mismatches—always keying records by CURIE/IRI, never bare labels). It displays the ontology hierarchy in an interactive tree, lets you pick target trait branches, **auto-compiles the LinkML schema**, and **auto-seeds Rulebook v1.0** from available definitions and synonyms.
- **Path B — Ontology + Existing Database Spreadsheet Bootstrap**: Drop in both your ontology and your existing lab spreadsheet (e.g., Tree of Sex v1, `hbdat.csv`, or Capellini 2008). The **Column Mapping Studio** auto-detects species, citation/DOI, categorical, and numeric columns; proposes mappings from existing cell codes (e.g., `XY`, `Xyp`, `TSD`) to pinned ontology CURIEs; highlights unmapped or polysemous labels for one-click resolution; auto-proposes soft biological-range hooks from observed distributions; and imports existing rows under a dedicated `legacy_curated` status (strictly separated from `MachineObservation` and `ValidatedByHuman`). This immediately unlocks three workflows:
  1. **Gap-filling** under-sampled clades and post-cutoff literature,
  2. **Evidence-hardening** legacy rows by fetching their cited PDFs and attaching verified verbatim quotes + page highlights, and
  3. **Instant benchmarking** of AI extraction against your existing human-curated table.
- **Path C — Spreadsheet-Only Fallback**: If a lab has a spreadsheet but no formal ontology yet, TraitTrawler infers a starter LinkML schema + draft local controlled vocabulary and suggests OBO Foundry alignments via OAK so work is never blocked.
- **Ontology Evolution Feedback Loop**: Whenever extraction or human review surfaces a term missing from the ontology, a new synonym, or a polysemous label (Cibele's bottleneck in the talk), curators flag it with one click (`F`) and export a structured **Ontology Change Request bundle** (with supporting verbatim quotes and DOIs) back to the ontology maintainers.
- **Visual Hook & Rulebook Editor**: Inspect/refine the auto-generated LinkML schema, add deterministic Python hooks with an inline **"Run Hooks on Sample"** tester, and gate Rulebook updates against the validation split.

### Workspace 2: Literature & Corpus Manager
- **Unified Discovery**: Run structured queries (OpenAlex, PubMed, CrossRef, bioRxiv), import DOIs/RIS/BibTeX, or ingest Deep Research lead lists.
- **Acquisition & PDF Dropbox**: One-click 5-source OA cascade fetcher; automatic generation of an institutional proxy/ILL queue for paywalled targets; **drag-and-drop batch PDF/ZIP upload** with instant SHA-256 deduplication and PDF-to-metadata mismatch alerts.
- **Live Pipeline DAG & Cost Monitor**: Visual queue showing papers moving through *Triage → Parse/OCR → Dual Extract → Ground → Validate → Calibrate*, with per-paper logs, pause/resume, and real-time local vs. API spend meters.

### Workspace 3: Split-Pane Evidence & Verification Workbench *(The "Stack Overflow Review Queue")*
Designed directly around Kamil Jaron's and Cibele Sotero-Caio's feedback—making expert verification effortless for non-technical biologists and CURE students:
- **Smart Queue Sidebar**: Filter/sort unverified records by *Extractor Disagreement*, *Hard/Soft Hook Warnings*, *Low Calibrated Confidence*, *Method Drift*, *Fuzzy Taxon Match*, or *Clade*.
- **Left Pane — Grounded PDF Viewer (`pdf.js`)**: Automatically opens the cited PDF to the exact page and **highlights the verbatim quote (or zooms to the cropped table/figure panel)** in bright yellow. Toggle between original PDF, parsed table view, and OCR text.
- **Right Pane — Verification Card**:
  - Side-by-side **Extractor A vs. Extractor B** comparison (differences highlighted).
  - Resolved taxonomy & ontology term pills with hover definitions and pinned snapshot IDs.
  - Deterministic hook checkmarks/warnings and primary-vs-compilation lineage badge.
  - **Keyboard-first actions**: `A` Confirm (`ValidatedByHuman`), `E` Inline Edit, `C` Mark Conflicting Literature, `X` Reject (with reason code), `F` Flag for Rulebook/Ontology Update.
- **Course / Blind Curation Mode**: Hide AI extractions so students/curators extract blindly from the same PDF workbench, automatically computing inter-rater consensus for the benchmark corpus!

### Workspace 4: Benchmark, Calibration & Quality Lab
- **Compliance Dashboard** (inspired by `dismech`): Live KPIs for quote grounding rate, ontology term validity, taxonomy resolution rate, primary vs. compilation ratio, and zero-citation count (enforced at 0%).
- **Three-Number Benchmark Scorecard** (from `context.md`):
  1. *Value accuracy* vs. human consensus (stratified by clade, including unseen-clade holdouts).
  2. *Confidence calibration* (reliability curve showing High/Medium/Low tiers actually hold).
  3. *Curation gate safety* (% of wrong machine records correctly flagged rather than waved through).
- **Semantic Embedding Explorer**: Interactive 2D UMAP plot of records/quotes (computed locally) to spot near-duplicate studies, taxonomic blind spots, and polysemous terminology clusters.

### Workspace 5: Database Explorer & Interoperable Release Builder
- **Faceted Data Grid**: Fast virtualized table filterable by clade, curation status (`ValidatedByHuman` vs `PredictedByMachine`), confidence tier, `signal_type`, `method_type`, and `field_state`.
- **One-Click Reproducible Releases**: Export versioned snapshots with `MANIFEST.sha256` in **Parquet**, **TSV/CSV**, **LinkML YAML/JSON-LD**, **Darwin Core Archive (DwC-A)**, **GoaT-ready tables** (keyed on `ncbi_taxid`), and standalone **HTML Evidence Bundles** ready for Zenodo/Dryad deposition.

### Workspace 6: Compute & Model Hub *(Plug-and-Play Local + Subscriptions + APIs)*
Makes connecting paid memberships, API keys, and local Apple Silicon hardware effortless—no config YAML editing required:
- **Auto-Detected Provider Cards**:
  - *Local Hardware*: Detects your **M4 Max** GPU/RAM, lists installed **MLX-LM / MLX-VLM / Ollama** models with one-click download/warm-up, and lets you add a secondary **LAN Mac worker** (e.g., your M1 Pro) by IP.
  - *Subscription CLIs*: Automatically detects whether `claude` (Claude Max), `codex` (ChatGPT Pro), and `gemini` (Google AI) CLIs are installed and signed in, provides guided one-click OAuth setup instructions if not, shows live status + **"Test Connection"**, and lets you set gentle **pacing/concurrency limits** so you stay comfortably inside rolling membership windows.
  - *API Key Vault*: Paste keys for Anthropic, OpenAI, Gemini, AWS Bedrock, or OpenRouter → stored encrypted in **macOS Keychain** (never plaintext files), with toggleable **Batch API mode (50% off)** and hard dollar stop-caps.
- **Per-Stage Routing Matrix**: Simple dropdowns assigning a primary model + optional fallback to each pipeline role (*Abstract Triage*, *Extractor A*, *Extractor B*, *Figure/Table Vision*, *Dispute Adjudicator*, *Rulebook Miner*) plus one-click presets (*Subscription Power Pack*, *Grant Batch*, *Zero-Dollar Offline*).
- **Live Spend & Quota Telemetry**: Real-time tokens/paper, API dollars spent vs. cap, subscription request pacing bar, and local GPU/MLX throughput.

---

## 7. Phased Build Roadmap

| Phase | Deliverable | Exit Criteria / Verification |
| :--- | :--- | :--- |
| **Phase 1: Core Engine & Data Foundation** | Python package (`traittrawler_core`): **Ontology-to-LinkML compiler & Spreadsheet Profiler/Mapper** (`.owl`/`.obo`/`.json`/TSV + `.csv`/`.xlsx` → LinkML + seeded Rulebook + `legacy_curated` import), SQLAlchemy/SQLite WAL database + audit ledger, SHA-256 blob store, Docling/PyMuPDF layout + Apple Vision/Surya OCR + mismatch checker, OAK + pinned NCBI/GBIF v2 taxonomy resolver, deterministic quote/hook validator, and the **4-Mode Universal Model Router** (MLX-LM/MLX-VLM/Ollama + `claude`/`codex`/`gemini` CLI adapters + Keychain Cloud/Batch APIs). | CLI/pytest suite bootstraps directly from a Tree of Sex ontology snapshot (+ optional Coleoptera `hbdat.csv` spreadsheet) and passes end-to-end on a 10-paper pilot (including 1 monograph excerpt, 1 scanned OCR paper, 1 figure-only paper, 1 mislabeled PDF) using both local MLX and subscription/API backends. |
| **Phase 2: Dual-Extraction, Acquisition & Calibration** | 5-source OA fetcher + manual ingest queue + Deep Research report importer, heterogeneous dual-extractor + adjudicator with quota-aware pacing/failover, single schema-enforced writer, isotonic calibrator, benchmark evaluation & rulebook gating harness. | Re-runs cleanly on a sample of existing Sleep & Coleoptera papers; matches or beats v6 accuracy while flagging >95% of known Anna/Madison error cases automatically. |
| **Phase 3: GUI Front End MVP** | FastAPI + React/TS web app (launchable locally via one command): **Ontology/Spreadsheet Bootstrap Wizard** (Workspace 1), **Compute & Model Hub** (Workspace 6), Corpus & Live Pipeline Manager, **Split-Pane PDF Verification Workbench**, and Release Exporter. | Non-technical biologist can drop in an ontology (+ optional spreadsheet), connect their subscription CLI / API key / local MLX model in <1 minute, drop in 10 PDFs, watch extraction live, verify/edit 20 rows with highlighted PDF quotes in <5 minutes, and export a verified Parquet + Evidence Bundle. |
| **Phase 4: Consortium Scale, QA Lab & Migration** | Compliance Dashboard, local UMAP Embedding Explorer, Multi-user/ORCID Blind Curation Mode (for Spring 2027 course & Tree of Sex), optional Tauri desktop packaging, and **v6 Importer** to migrate existing Coleoptera, Sleep, Tau, and Selfing datasets into TraitTrawler 2.0. | All 4 legacy TraitTrawler datasets imported with full provenance; multi-user review queue stress-tested. |

---

## 8. Locked-In Decisions & Fresh Repository Blueprint

### Confirmed Decisions
- **Repository**: Fresh Git/GitHub repo at `~/Desktop/GitHub/traittrawler-v2` (keeps the Google Drive `TraitTrawler` folder clean as the manuscript and v1–v6 validation archive, and avoids SQLite WAL / virtualenv conflicts with cloud sync).
- **Primary Compute Target**: **Apple M4 Max** (first-class local **MLX-LM / MLX-VLM** + GPU Docling/OCR + optional M1 Pro LAN worker) paired with the **4-Mode Universal Model Router** (Claude Max `claude` CLI, ChatGPT Pro `codex` CLI, Gemini `gemini` CLI, OS-Keychain APIs + Batch APIs, and Deep Research handoff).
- **Deployment Track**: **Local-first MVP** (SQLite WAL + embedded async queue + FastAPI + React/TS GUI runnable locally on macOS; PostgreSQL + ORCID multi-user server added in Phase 4).
- **First End-to-End Pilot**: **Tree of Sex / Karyotypes** bootstrapped directly from an **ontology** (+ optional existing spreadsheet such as Coleoptera `hbdat.csv` or Tree of Sex v1), directly supporting the Coleoptera validation benchmark and the Spring 2027 *Sex Determination Systems Across the Tree of Life* course.

### Repository Layout (`traittrawler-v2/`)

```text
traittrawler-v2/
├── docs/
│   └── ARCHITECTURE.md                 # Living architecture blueprint
├── schemas/
│   ├── core_provenance.linkml.yaml     # Shared DwC + PAV + PROV-O + 5-state + EvidenceAnchor base
│   └── templates/                      # Optional pre-built starter profiles (compiled from ontologies)
├── backend/
│   ├── pyproject.toml                  # uv-managed Python 3.12+ project
│   └── src/traittrawler/
│       ├── bootstrap/
│       │   ├── ontology_compiler.py    # Ontology (.owl/.obo/.json/TSV/OBO ID) -> LinkML + Rulebook v1.0
│       │   ├── spreadsheet_profiler.py # .csv/.tsv/.xlsx profiling, column->CURIE mapping, range inference
│       │   ├── legacy_importer.py      # Imports existing rows as legacy_curated + builds gap/DOI queue
│       │   └── ontology_proposals.py   # Exports missing terms/synonyms/polysemy back to ontology maintainers
│       ├── core/
│       │   ├── config.py               # Project & compute profile settings
│       │   ├── db.py                   # SQLAlchemy 2.0 (SQLite WAL / Postgres) + Alembic migrations
│       │   ├── models.py               # Normalized ORM tables + append-only AuditEvent
│       │   ├── blobs.py                # SHA-256 content-addressed PDF, OCR, and figure-crop store
│       │   └── writer.py               # Single Schema-Enforced Writer (transactional commit)
│       ├── providers/
│       │   ├── base.py                 # Uniform ModelProvider contract + structured output enforcement
│       │   ├── local_mlx.py            # Native Apple Silicon MLX-LM / MLX-VLM + Ollama + LAN worker
│       │   ├── cli_bridge.py           # Official OAuth CLI adapters (claude, codex, gemini) + quota pacing
│       │   ├── cloud_api.py            # LiteLLM / Batch API adapters + OS Keychain (keyring) vault
│       │   └── router.py               # Role-based routing, budgets, and automatic failover
│       ├── ingest/
│       │   ├── search.py               # OpenAlex, PubMed, CrossRef, bioRxiv, Deep Research lead importer
│       │   ├── fetcher.py              # 5-source OA cascade + proxy/ILL queue + manual PDF drop-in
│       │   ├── pdf_parser.py           # PyMuPDF + Docling layout/tables + ligature sanitizer + bbox index
│       │   ├── ocr.py                  # Apple Vision / Surya OCR fallback
│       │   └── mismatch.py             # Pre-extraction PDF-vs-metadata verifier
│       ├── grounding/
│       │   ├── taxonomy.py             # Verbatim printed_name + pinned NCBI Taxon / GBIF v2 / OTL resolver
│       │   ├── ontology.py             # OAK (oaklib) + pinned OBO / Tree of Sex ontology lookup
│       │   └── quote_anchor.py         # Deterministic verbatim quote & bbox grounding (linkml-reference-validator)
│       ├── validation/
│       │   ├── schema_validator.py     # LinkML + Pydantic + linkml-term-validator
│       │   ├── hooks.py                # Trait-specific deterministic Pass/Fail hooks (hard & soft)
│       │   └── calibration.py          # Isotonic calibrator + 3-metric benchmark scorecard
│       ├── pipeline/
│       │   ├── queue.py                # Embedded SQLite async job queue (pause/resume/retry)
│       │   ├── extractors.py           # Dual independent extractors + monograph page-window chunker + figure vision
│       │   └── adjudicator.py          # Extractor A vs B diffing + triage routing
│       ├── export/
│       │   ├── releases.py             # Parquet, TSV, DwC-A, LinkML YAML/JSON-LD, GoaT tables, MANIFEST.sha256
│       │   └── evidence_bundle.py      # Standalone HTML evidence reports
│       └── api/
│           ├── app.py                  # FastAPI server + SSE live event stream
│           └── routes/                 # Projects, Compute Hub, Corpus, Review Queue, QA Lab, Exports
├── frontend/                           # React 19 + TypeScript + Vite + Tailwind + pdf.js
│   ├── package.json
│   └── src/
│       ├── workspaces/
│       │   ├── ProjectStudio/
│       │   ├── CorpusPipeline/
│       │   ├── VerificationWorkbench/  # Split-pane pdf.js highlight + keyboard review queue
│       │   ├── QualityLab/
│       │   ├── DatabaseExplorer/
│       │   └── ComputeHub/             # Provider cards, CLI status, Keychain vault, routing matrix
│       └── components/
└── tests/
    ├── fixtures/                       # Pilot PDFs (normal, monograph excerpt, scanned OCR, figure-only, mislabeled)
    └── test_phase1_*.py
```

### Pilot Schema Sketch: `tree_of_sex_karyotype.linkml.yaml`
Built on top of `core_provenance.linkml.yaml`, every Tree of Sex / Karyotype record enforces:
- **Taxon Identity**: `printed_name` (exact verbatim string from paper, required), `ncbi_taxid` (GoaT join key), `gbif_usage_key` (v2/CoL), `canonical_species`, `subspecies`, `taxon_resolution_status`.
- **Explicit 5-State Fields**: `sex_determination_system` (grounded to pinned Tree of Sex ontology ID via OAK), `sex_chromosome_system` (canonicalized enum: `XY`, `ZW`, `X0`, `Z0`, `Xyp`, `neoXY`, `multiple`, etc.), `haploid_autosome_count` (int), `diploid_number_2n` (int), `ploidy`, `b_chromosomes`, `sex_examined`, `fundamental_number_fn`, `environmental_trigger` (grounded to ENVO where applicable)—each carrying `{state: reported | not_reported | unresolved | conflicting | not_applicable, value, unit}`.
- **Hard Evidence Anchor**: `document_sha256`, `page_number`, `verbatim_quote`, `context_before_10w`, `context_after_10w`, `bbox_json`, `crop_blob_path`, `source_modality`, `grounding_mode`.
- **Lineage & Epistemic Wall**: `is_compilation`, `primary_doi`, `primary_citation`, `dwc_basisOfRecord` (`MachineObservation` vs `HumanObservation`), `dwc_identificationVerificationStatus` (`PredictedByMachine` vs `ValidatedByHuman`), `curation_status`, `calibrated_confidence`, `confidence_tier`, `pav_curatedBy` (ORCID).
- **Starter Deterministic Hooks**:
  - `hook_2n_hac_scs_arithmetic`: Checks `2n == 2 * HAC + n_sex_chr` (hard-fails/flags off-by-1 errors caught in Madison's audit).
  - `hook_quote_grounded`: Hard-fails if verbatim quote is not deterministically anchored to `document_sha256` page text (or verified figure crop).
  - `hook_ontology_term_valid`: Hard-fails if any ontology CURIE does not exist or is obsolete in the pinned snapshot.
  - `hook_citation_required`: Hard-fails if neither primary DOI nor verifiable citation is present (prevents the 609 no-citation leak).
  - `hook_verbatim_name_preserved`: Hard-fails if `printed_name` is missing or silently replaced by a canonical name not present in the quote/page.

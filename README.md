# TraitTrawler 2.0

**Ontology-first, evidence-hardened literature extraction and human-in-the-loop curation platform.**

TraitTrawler 2.0 turns published scientific literature into verifiable, ontology-grounded trait databases—combining **local compute** (Apple Silicon MLX/MLX-VLM, Ollama, local PDF layout/OCR/grounding) with **bring-your-own subscriptions and cloud APIs** (Claude Max, ChatGPT Pro, Gemini, Anthropic/OpenAI/Gemini/Bedrock APIs).

## Core Principles

1. **Ontology-First Entry Point**: Start from an ontology (OLS4 URL, `.owl`, `.obo`, `.json`, or working TSV)—optionally paired with an existing lab spreadsheet (`.csv`, `.tsv`, `.xlsx`)—and auto-compile an internal LinkML schema, Rulebook v1.0, and Ontology Hygiene Audit.
2. **Zero-Trust Evidence Invariant**: Every extracted claim is tied to a SHA-256 content-addressed PDF, page number, bounding box / figure crop, and a verbatim quote verified deterministically *outside* any LLM.
3. **Separation of Capture, Grounding, Validation, and Writing**: Dual independent extraction → deterministic ontology & pinned taxonomy grounding (preserving `printed_name` verbatim) → LinkML + deterministic Python hook validation → single schema-enforced transactional writer with an append-only audit ledger.
4. **Five Explicit Field States**: `reported`, `not_reported`, `unresolved`, `conflicting`, `not_applicable`.
5. **Hard Epistemic Wall**: Strict separation between `MachineObservation` (`PredictedByMachine`), `legacy_curated`, and `HumanObservation` (`ValidatedByHuman`) with curator ORCID attribution.

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the complete architecture blueprint, data model, 4-mode Universal Model Router, and 6-workspace GUI design.

## Quickstart (Launch the 6-Workspace GUI)

```bash
cd backend
uv sync --extra api --extra dev
uv run traittrawler serve --port 8420
```

Then open **http://127.0.0.1:8420** in your browser.

### Run the Test Suite

```bash
cd backend
uv run pytest -v ../tests
```

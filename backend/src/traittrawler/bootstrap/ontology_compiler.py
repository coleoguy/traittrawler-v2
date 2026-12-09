"""Compile an OntologyGraph (+ optional spreadsheet profile) into LinkML YAML & Rulebook v1.0."""

from __future__ import annotations

import hashlib
import re
from typing import Any

import yaml
from pydantic import BaseModel, Field

from traittrawler.bootstrap.ontology_loader import (
    OntologyGraph,
    OntologyHygieneReport,
    OntologyTerm,
    audit_ontology_hygiene,
)

# Roots that represent taxonomic ranks rather than phenotypic traits
_TAXONOMIC_RANK_LABELS = {"order", "family", "genus", "species", "subspecies", "class", "phylum"}
_NUMERIC_HINTS = ("number", "count", "duration", "rate", "period", "index", "size", "length", "mass")


def _slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").strip().lower()).strip("_")
    if not s or s[0].isdigit():
        s = f"t_{s}"
    return s


def _pascal_case(text: str) -> str:
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", text or "") if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "TraitEnum"


class CompiledTraitSlot(BaseModel):
    slot_name: str
    root_curie: str | None = None
    label: str
    value_kind: str  # ontology_enum, numeric, string, boolean
    enum_name: str | None = None
    permissible_curies: list[str] = Field(default_factory=list)
    description: str = ""


class CompiledProjectArtifacts(BaseModel):
    linkml_yaml: str
    json_schema: dict[str, Any]
    content_sha256: str
    rulebook_markdown: str
    rulebook_rules: dict[str, Any]
    slots: list[CompiledTraitSlot]
    hygiene_report: OntologyHygieneReport


def select_default_trait_roots(graph: OntologyGraph) -> list[str]:
    """Choose sensible top-level trait branches, skipping taxonomic ranks and empty duplicate shells."""
    roots = graph.root_terms()
    by_label: dict[str, list[OntologyTerm]] = {}
    for r in roots:
        lbl = r.label.strip().lower()
        if not lbl or lbl == r.curie.lower() or lbl == r.curie.lower().replace(":", "_"):
            continue
        if lbl in _TAXONOMIC_RANK_LABELS:
            continue
        if r.curie.startswith("BFO:"):
            continue
        by_label.setdefault(lbl, []).append(r)

    chosen: list[str] = []
    for _lbl, candidates in sorted(by_label.items()):
        # Prefer the candidate that actually has children (handles duplicate Karyotype TOSO:0000082 vs 0000099)
        best = max(candidates, key=lambda t: (len(graph.descendants_of(t.curie)), bool(t.definition)))
        chosen.append(best.curie)
    return chosen


def compile_linkml_from_ontology(
    graph: OntologyGraph,
    *,
    project_slug: str,
    selected_root_curies: list[str] | None = None,
    extra_slots: list[dict[str, Any]] | None = None,
) -> CompiledProjectArtifacts:
    """Compile selected ontology branches into a valid LinkML schema + JSON Schema + Rulebook v1.0."""
    hygiene = audit_ontology_hygiene(graph)
    root_curies = selected_root_curies or select_default_trait_roots(graph)

    enums: dict[str, Any] = {}
    attributes: dict[str, Any] = {}
    slots_meta: list[CompiledTraitSlot] = []
    json_props: dict[str, Any] = {}
    rulebook_terms: list[dict[str, Any]] = []

    used_slot_names: set[str] = set()

    for curie in root_curies:
        root_term = graph.terms.get(curie)
        if root_term is None:
            continue
        descendants = graph.descendants_of(curie)
        base_name = _slugify(root_term.label or curie)
        slot_name = base_name
        if slot_name in used_slot_names:
            slot_name = f"{base_name}_{_slugify(curie)}"
        used_slot_names.add(slot_name)

        all_branch_terms = [root_term] + descendants
        is_numeric = (
            not descendants and any(h in root_term.label.lower() for h in _NUMERIC_HINTS)
        )

        if descendants and not is_numeric:
            enum_name = f"{_pascal_case(root_term.label or curie)}Enum"
            pvs: dict[str, Any] = {}
            pv_curies: list[str] = []
            for t in descendants:
                # Key permissible values by CURIE-safe slug OR exact CURIE to avoid duplicate-label collisions
                pv_key = t.curie
                pv_entry: dict[str, Any] = {
                    "title": t.label or t.curie,
                    "meaning": t.curie,
                }
                if t.definition:
                    pv_entry["description"] = t.definition
                pvs[pv_key] = pv_entry
                pv_curies.append(t.curie)

            enums[enum_name] = {
                "description": root_term.definition or f"Controlled terms under {root_term.label} ({curie}).",
                "permissible_values": pvs,
            }
            attributes[slot_name] = {
                "description": root_term.definition or f"Trait grounded to {root_term.label} ({curie}).",
                "range": "TraitValue",
                "annotations": {
                    "ontology_root_curie": curie,
                    "controlled_enum": enum_name,
                },
            }
            json_props[slot_name] = {
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "enum": ["reported", "not_reported", "unresolved", "conflicting", "not_applicable"],
                    },
                    "ontology_curie": {"type": ["string", "null"], "enum": pv_curies + [None]},
                    "ontology_label": {"type": ["string", "null"]},
                    "value": {},
                    "numeric_value": {"type": ["number", "null"]},
                    "unit": {"type": ["string", "null"]},
                },
                "required": ["state"],
            }
            slots_meta.append(
                CompiledTraitSlot(
                    slot_name=slot_name,
                    root_curie=curie,
                    label=root_term.label or curie,
                    value_kind="ontology_enum",
                    enum_name=enum_name,
                    permissible_curies=pv_curies,
                    description=root_term.definition,
                )
            )
        else:
            val_kind = "numeric" if is_numeric else "string"
            attributes[slot_name] = {
                "description": root_term.definition or f"Trait slot for {root_term.label} ({curie}).",
                "range": "TraitValue",
                "annotations": {
                    "ontology_root_curie": curie,
                    "expected_value_kind": val_kind,
                },
            }
            json_props[slot_name] = {
                "type": "object",
                "properties": {
                    "state": {
                        "type": "string",
                        "enum": ["reported", "not_reported", "unresolved", "conflicting", "not_applicable"],
                    },
                    "value": {},
                    "numeric_value": {"type": ["number", "null"]},
                    "unit": {"type": ["string", "null"]},
                    "ontology_curie": {"type": ["string", "null"]},
                },
                "required": ["state"],
            }
            slots_meta.append(
                CompiledTraitSlot(
                    slot_name=slot_name,
                    root_curie=curie,
                    label=root_term.label or curie,
                    value_kind=val_kind,
                    description=root_term.definition,
                )
            )

        for t in all_branch_terms:
            rulebook_terms.append(
                {
                    "slot": slot_name,
                    "curie": t.curie,
                    "label": t.label,
                    "definition": t.definition,
                    "synonyms": t.synonyms,
                    "parents": t.parent_curies,
                }
            )

    # Merge any extra columns inferred from an existing lab spreadsheet
    for extra in extra_slots or []:
        ename = _slugify(extra["name"])
        if ename in used_slot_names:
            continue
        used_slot_names.add(ename)
        ekind = extra.get("value_kind", "string")
        attributes[ename] = {
            "description": extra.get("description", f"Imported spreadsheet slot: {extra['name']}"),
            "range": "TraitValue",
            "annotations": {
                "source_column": extra["name"],
                "expected_value_kind": ekind,
                **({"suggested_min": extra["min"], "suggested_max": extra["max"]} if "min" in extra else {}),
            },
        }
        num_prop: dict[str, Any] = {"type": ["number", "null"]}
        if "min" in extra and extra["min"] is not None:
            num_prop["minimum"] = extra["min"]
        if "max" in extra and extra["max"] is not None:
            num_prop["maximum"] = extra["max"]
        json_props[ename] = {
            "type": "object",
            "properties": {
                "state": {
                    "type": "string",
                    "enum": ["reported", "not_reported", "unresolved", "conflicting", "not_applicable"],
                },
                "value": {},
                "numeric_value": num_prop,
                "unit": {"type": ["string", "null"]},
            },
            "required": ["state"],
        }
        slots_meta.append(
            CompiledTraitSlot(
                slot_name=ename,
                root_curie=extra.get("ontology_curie"),
                label=extra["name"],
                value_kind=ekind,
                description=extra.get("description", ""),
            )
        )

    record_class_name = f"{_pascal_case(project_slug)}Record"
    prefix_key = (graph.preferred_prefix or graph.ontology_id or "ONT").upper()
    sample_iri_base = (
        graph.declared_base_uris[0]
        if graph.declared_base_uris
        else f"http://purl.obolibrary.org/obo/{prefix_key}_"
    )
    # Prefer actual class IRI prefix when declared baseUri disagrees (e.g. TOSO w3id)
    for t in graph.terms.values():
        if t.curie.startswith(f"{prefix_key}:") and "_" in t.iri:
            sample_iri_base = t.iri.rsplit("_", 1)[0] + "_"
            break

    schema_doc: dict[str, Any] = {
        "id": f"https://w3id.org/traittrawler/projects/{_slugify(project_slug)}",
        "name": _slugify(project_slug),
        "title": f"{graph.title} — Compiled TraitTrawler 2.0 Schema",
        "description": (
            f"Auto-compiled from pinned ontology {graph.ontology_id} "
            f"(version={graph.version_label}, sha256={graph.content_sha256[:12]})."
        ),
        "version": "1.0.0",
        "prefixes": {
            "tt": "https://w3id.org/traittrawler/vocab/",
            "linkml": "https://w3id.org/linkml/",
            prefix_key: sample_iri_base,
        },
        "default_prefix": "tt",
        "imports": ["core_provenance"],
        "enums": enums,
        "classes": {
            record_class_name: {
                "is_a": "CanonicalTraitRecord",
                "description": f"Ontology-grounded trait record for project {project_slug}.",
                "attributes": attributes,
            }
        },
    }

    linkml_yaml = yaml.safe_dump(schema_doc, sort_keys=False, allow_unicode=True)
    content_sha256 = hashlib.sha256(linkml_yaml.encode("utf-8")).hexdigest()

    json_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": record_class_name,
        "type": "object",
        "properties": json_props,
        "additionalProperties": True,
    }

    # Build seeded Rulebook v1.0 markdown
    lines = [
        f"# Rulebook v1.0 — {graph.title}",
        "",
        f"- **Pinned ontology**: `{graph.ontology_id}` (`{graph.version_label}`, sha256 `{graph.content_sha256[:12]}`)",
        f"- **Compiled trait slots**: {len(slots_meta)}",
        f"- **Hygiene alerts**: {len(hygiene.issues)} (duplicate labels: {hygiene.duplicate_label_count}, missing labels: {hygiene.missing_label_count})",
        "",
        "## Grounding & Extraction Rules",
        "1. Always preserve the exact `printed_name` from the source text; never overwrite with a canonical name.",
        "2. Ground categorical traits strictly by pinned CURIE (never bare labels).",
        "3. Use the 5 explicit field states (`reported`, `not_reported`, `unresolved`, `conflicting`, `not_applicable`).",
        "",
        "## Compiled Trait Slots & Ontology Terms",
    ]
    for sl in slots_meta:
        lines.append(f"\n### `{sl.slot_name}` — {sl.label} ({sl.root_curie or 'spreadsheet'})")
        if sl.description:
            lines.append(f"> {sl.description}")
        if sl.permissible_curies:
            for c in sl.permissible_curies:
                t = graph.terms[c]
                d = f" — {t.definition}" if t.definition else ""
                s = f" *(synonyms: {', '.join(t.synonyms)})*" if t.synonyms else ""
                lines.append(f"- `{c}` **{t.label}**{d}{s}")

    if hygiene.issues:
        lines.append("\n## Ontology Hygiene Flags (Feed Back to Maintainers)")
        for issue in hygiene.issues:
            lines.append(f"- [{issue.severity.upper()}] `{issue.code}`: {issue.message}")

    return CompiledProjectArtifacts(
        linkml_yaml=linkml_yaml,
        json_schema=json_schema,
        content_sha256=content_sha256,
        rulebook_markdown="\n".join(lines) + "\n",
        rulebook_rules={
            "ontology_id": graph.ontology_id,
            "ontology_sha256": graph.content_sha256,
            "slots": [s.model_dump() for s in slots_meta],
            "terms": rulebook_terms,
            "hygiene_issues": [i.model_dump() for i in hygiene.issues],
        },
        slots=slots_meta,
        hygiene_report=hygiene,
    )

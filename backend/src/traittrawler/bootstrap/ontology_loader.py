"""Load ontologies from OLS4 APIs/snapshots, OBO, OWL, or term TSVs and audit hygiene."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field


class OntologyTerm(BaseModel):
    curie: str
    iri: str
    label: str = ""
    definition: str = ""
    synonyms: list[str] = Field(default_factory=list)
    parent_curies: list[str] = Field(default_factory=list)
    parent_iris: list[str] = Field(default_factory=list)
    is_obsolete: bool = False
    is_imported: bool = False


class HygieneIssue(BaseModel):
    code: str  # duplicate_label, missing_label, label_punctuation, sparse_definitions, namespace_mismatch
    severity: str  # warning, error, info
    curies: list[str] = Field(default_factory=list)
    message: str


class OntologyHygieneReport(BaseModel):
    total_classes: int
    with_definitions: int
    with_synonyms: int
    duplicate_label_count: int
    missing_label_count: int
    issues: list[HygieneIssue] = Field(default_factory=list)


class OntologyGraph(BaseModel):
    ontology_id: str
    title: str
    source_uri: str
    source_format: str
    version_label: str = "unversioned"
    preferred_prefix: str = ""
    declared_base_uris: list[str] = Field(default_factory=list)
    content_sha256: str
    terms: dict[str, OntologyTerm] = Field(default_factory=dict)  # keyed by CURIE
    properties: list[dict[str, Any]] = Field(default_factory=list)

    def children_of(self, curie: str) -> list[OntologyTerm]:
        return sorted(
            [t for t in self.terms.values() if curie in t.parent_curies],
            key=lambda t: (t.label.lower() or t.curie),
        )

    def descendants_of(self, curie: str) -> list[OntologyTerm]:
        seen: set[str] = set()
        out: list[OntologyTerm] = []
        queue = list(self.children_of(curie))
        while queue:
            cur = queue.pop(0)
            if cur.curie in seen:
                continue
            seen.add(cur.curie)
            out.append(cur)
            queue.extend(self.children_of(cur.curie))
        return out

    def root_terms(self) -> list[OntologyTerm]:
        return sorted(
            [
                t
                for t in self.terms.values()
                if not t.parent_curies or all(p not in self.terms for p in t.parent_curies)
            ],
            key=lambda t: (t.label.lower() or t.curie),
        )

    def find_by_label(self, query: str) -> list[OntologyTerm]:
        q = _norm_label(query)
        matches: list[OntologyTerm] = []
        for term in self.terms.values():
            if _norm_label(term.label) == q:
                matches.append(term)
            elif any(_norm_label(s) == q for s in term.synonyms):
                matches.append(term)
        return matches


def _norm_label(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _iri_to_curie(iri: str) -> str:
    if "/" in iri:
        tail = iri.rsplit("/", 1)[-1]
        if "#" in tail:
            tail = tail.rsplit("#", 1)[-1]
        if "_" in tail:
            prefix, local = tail.split("_", 1)
            if prefix.isalpha() and local:
                return f"{prefix}:{local}"
        return tail
    return iri


def load_ols4_snapshot_dir(snapshot_dir: Path | str) -> OntologyGraph:
    """Load a pinned OLS4 JSON snapshot directory (meta + classes + properties)."""
    base = Path(snapshot_dir).expanduser().resolve()
    meta_path = base / "toso_api_meta.json"
    classes_path = base / "toso_api_classes.json"
    props_path = base / "toso_api_properties.json"

    # Also support generic meta.json / classes.json / properties.json naming
    if not meta_path.exists():
        meta_path = base / "meta.json"
    if not classes_path.exists():
        classes_path = base / "classes.json"
    if not props_path.exists():
        props_path = base / "properties.json"

    meta_bytes = meta_path.read_bytes()
    classes_bytes = classes_path.read_bytes()
    props_bytes = props_path.read_bytes() if props_path.exists() else b"{}"

    sha = hashlib.sha256(meta_bytes + classes_bytes + props_bytes).hexdigest()
    meta = json.loads(meta_bytes.decode("utf-8"))
    classes_raw = json.loads(classes_bytes.decode("utf-8"))
    props_raw = json.loads(props_bytes.decode("utf-8")) if props_path.exists() else {}

    return _parse_ols4_payloads(
        meta=meta,
        classes_raw=classes_raw,
        props_raw=props_raw,
        source_uri=str(base),
        content_sha256=sha,
    )


def resolve_ols4_api_base(url: str) -> tuple[str, str]:
    """Resolve an OLS4 web URL (e.g. https://toso.tol.sanger.ac.uk/ontologies/toso)
    into (api_base_url, ontology_id)."""
    parsed = urlparse(url.strip())
    path_parts = [p for p in parsed.path.split("/") if p]
    ontology_id = path_parts[-1] if path_parts else "toso"
    if "ontologies" in path_parts:
        idx = path_parts.index("ontologies")
        if idx + 1 < len(path_parts):
            ontology_id = path_parts[idx + 1]

    host = parsed.netloc
    # Known Sanger Tree of Life OLS4 split frontend/API host
    if host == "toso.tol.sanger.ac.uk":
        api_base = "https://toso-api.tol.sanger.ac.uk/api/v2"
    elif "/api/v2" in parsed.path:
        api_base = f"{parsed.scheme}://{host}/api/v2"
    else:
        api_base = f"{parsed.scheme}://{host}/api/v2"
    return api_base, ontology_id


def fetch_and_pin_ols4(
    url: str,
    dest_dir: Path | str,
    *,
    timeout: float = 30.0,
) -> OntologyGraph:
    """Download an ontology from an OLS4 endpoint and pin raw JSON files to disk."""
    api_base, ontology_id = resolve_ols4_api_base(url)
    out = Path(dest_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r_meta = client.get(f"{api_base}/ontologies/{ontology_id}", params={"lang": "en"})
        r_meta.raise_for_status()
        r_cls = client.get(
            f"{api_base}/ontologies/{ontology_id}/classes",
            params={"size": 1000, "lang": "en"},
        )
        r_cls.raise_for_status()
        r_props = client.get(
            f"{api_base}/ontologies/{ontology_id}/properties",
            params={"size": 1000, "lang": "en"},
        )
        r_props.raise_for_status()

    (out / "meta.json").write_bytes(r_meta.content)
    (out / "classes.json").write_bytes(r_cls.content)
    (out / "properties.json").write_bytes(r_props.content)

    sha = hashlib.sha256(r_meta.content + r_cls.content + r_props.content).hexdigest()
    return _parse_ols4_payloads(
        meta=r_meta.json(),
        classes_raw=r_cls.json(),
        props_raw=r_props.json(),
        source_uri=url,
        content_sha256=sha,
    )


def _parse_ols4_payloads(
    *,
    meta: dict[str, Any],
    classes_raw: dict[str, Any],
    props_raw: dict[str, Any],
    source_uri: str,
    content_sha256: str,
) -> OntologyGraph:
    elements = classes_raw.get("elements", [])
    iri_to_curie_map: dict[str, str] = {}
    for elem in elements:
        iri = elem.get("iri", "")
        curie = elem.get("curie") or _iri_to_curie(iri)
        if iri:
            iri_to_curie_map[iri] = curie

    terms: dict[str, OntologyTerm] = {}
    for elem in elements:
        iri = elem.get("iri", "")
        curie = elem.get("curie") or _iri_to_curie(iri)
        raw_lbl = elem.get("label")
        if isinstance(raw_lbl, list):
            label = str(raw_lbl[0]) if raw_lbl else ""
        else:
            label = str(raw_lbl or "")

        raw_def = elem.get("definition") or []
        if isinstance(raw_def, list):
            definition = " ".join(str(x) for x in raw_def if x).strip()
        else:
            definition = str(raw_def).strip()

        raw_syns = elem.get("synonym") or []
        synonyms = [str(s).strip() for s in raw_syns if str(s).strip()]

        parent_iris = [str(p) for p in (elem.get("directParent") or []) if p]
        parent_curies = [iri_to_curie_map.get(p, _iri_to_curie(p)) for p in parent_iris]

        terms[curie] = OntologyTerm(
            curie=curie,
            iri=iri,
            label=label,
            definition=definition,
            synonyms=synonyms,
            parent_curies=parent_curies,
            parent_iris=parent_iris,
            is_obsolete=bool(elem.get("isObsolete", False)),
            is_imported=elem.get("isDefiningOntology") is False,
        )

    base_uris = meta.get("baseUri") or []
    if isinstance(base_uris, str):
        base_uris = [base_uris]

    version_label = (
        str(meta.get("version") or meta.get("versionIri") or meta.get("loaded") or "unversioned")
    )
    return OntologyGraph(
        ontology_id=str(meta.get("ontologyId") or "ontology"),
        title=str(meta.get("title") or meta.get("ontologyId") or "Untitled Ontology"),
        source_uri=source_uri,
        source_format="ols4",
        version_label=version_label,
        preferred_prefix=str(meta.get("preferredPrefix") or "").upper(),
        declared_base_uris=[str(u) for u in base_uris],
        content_sha256=content_sha256,
        terms=terms,
        properties=list(props_raw.get("elements", [])),
    )


def load_obo_file(path: Path | str) -> OntologyGraph:
    """Parse a standard OBO 1.2/1.4 flat file into an OntologyGraph."""
    p = Path(path).expanduser().resolve()
    raw = p.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    sha = hashlib.sha256(raw).hexdigest()

    stanzas = re.split(r"\r?\n(?=\[)", text)
    header = stanzas[0] if stanzas else ""
    ontology_id = p.stem
    version_label = "unversioned"
    for line in header.splitlines():
        if line.startswith("ontology:"):
            ontology_id = line.split(":", 1)[1].strip()
        elif line.startswith("data-version:"):
            version_label = line.split(":", 1)[1].strip()

    terms: dict[str, OntologyTerm] = {}
    for stanza in stanzas[1:]:
        if not stanza.startswith("[Term]"):
            continue
        curie = label = definition = ""
        parents: list[str] = []
        synonyms: list[str] = []
        is_obsolete = False
        for line in stanza.splitlines()[1:]:
            if line.startswith("id:"):
                curie = line.split(":", 1)[1].strip()
            elif line.startswith("name:"):
                label = line.split(":", 1)[1].strip()
            elif line.startswith("def:"):
                m = re.search(r'"((?:[^"\\]|\\.)*)"', line)
                definition = m.group(1) if m else line.split(":", 1)[1].strip()
            elif line.startswith("synonym:"):
                m = re.search(r'"((?:[^"\\]|\\.)*)"', line)
                if m:
                    synonyms.append(m.group(1))
            elif line.startswith("is_a:"):
                parent = line.split(":", 1)[1].split("!", 1)[0].strip()
                if parent:
                    parents.append(parent)
            elif line.startswith("is_obsolete:") and "true" in line.lower():
                is_obsolete = True
        if curie:
            terms[curie] = OntologyTerm(
                curie=curie,
                iri=f"http://purl.obolibrary.org/obo/{curie.replace(':', '_')}",
                label=label,
                definition=definition,
                synonyms=synonyms,
                parent_curies=parents,
                is_obsolete=is_obsolete,
            )

    return OntologyGraph(
        ontology_id=ontology_id,
        title=ontology_id,
        source_uri=str(p),
        source_format="obo",
        version_label=version_label,
        preferred_prefix=ontology_id.upper(),
        content_sha256=sha,
        terms=terms,
    )


def load_owl_file(path: Path | str) -> OntologyGraph:
    """Lightweight RDF/XML OWL loader (zero Java/ROBOT dependency)."""
    p = Path(path).expanduser().resolve()
    raw = p.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    root = ET.fromstring(raw)

    ns = {
        "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
        "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
        "owl": "http://www.w3.org/2002/07/owl#",
        "obo": "http://purl.obolibrary.org/obo/",
        "oboInOwl": "http://www.geneontology.org/formats/oboInOwl#",
    }
    rdf_about = f"{{{ns['rdf']}}}about"
    rdf_resource = f"{{{ns['rdf']}}}resource"

    terms: dict[str, OntologyTerm] = {}
    for cls_el in root.findall(".//owl:Class", ns):
        iri = cls_el.attrib.get(rdf_about, "")
        if not iri:
            continue
        curie = _iri_to_curie(iri)
        lbl_el = cls_el.find("rdfs:label", ns)
        label = (lbl_el.text or "").strip() if lbl_el is not None else ""
        def_el = cls_el.find("obo:IAO_0000115", ns)
        definition = (def_el.text or "").strip() if def_el is not None else ""
        parents: list[str] = []
        parent_iris: list[str] = []
        for sub in cls_el.findall("rdfs:subClassOf", ns):
            res = sub.attrib.get(rdf_resource)
            if res:
                parent_iris.append(res)
                parents.append(_iri_to_curie(res))
        syns: list[str] = []
        for tag in ("hasExactSynonym", "hasRelatedSynonym", "hasNarrowSynonym", "hasBroadSynonym"):
            for s_el in cls_el.findall(f"oboInOwl:{tag}", ns):
                if s_el.text and s_el.text.strip():
                    syns.append(s_el.text.strip())
        terms[curie] = OntologyTerm(
            curie=curie,
            iri=iri,
            label=label,
            definition=definition,
            synonyms=syns,
            parent_curies=parents,
            parent_iris=parent_iris,
        )

    return OntologyGraph(
        ontology_id=p.stem,
        title=p.stem,
        source_uri=str(p),
        source_format="owl",
        preferred_prefix=p.stem.upper(),
        content_sha256=sha,
        terms=terms,
    )


def load_term_tsv(path: Path | str, *, ontology_id: str | None = None) -> OntologyGraph:
    """Load a pre-release working term table (TSV/CSV with id/curie, label, parent, definition, synonyms)."""
    p = Path(path).expanduser().resolve()
    raw = p.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    delimiter = "\t" if p.suffix.lower() == ".tsv" else ","
    terms: dict[str, OntologyTerm] = {}

    with p.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter=delimiter)
        for row in reader:
            norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
            curie = norm.get("curie") or norm.get("id") or norm.get("term_id") or ""
            if not curie:
                continue
            label = norm.get("label") or norm.get("name") or norm.get("term") or ""
            definition = norm.get("definition") or norm.get("def") or norm.get("description") or ""
            parent_raw = norm.get("parent") or norm.get("parent_id") or norm.get("is_a") or ""
            parents = [x.strip() for x in re.split(r"[|;,]", parent_raw) if x.strip()]
            syn_raw = norm.get("synonyms") or norm.get("synonym") or ""
            syns = [x.strip() for x in re.split(r"[|;]", syn_raw) if x.strip()]
            terms[curie] = OntologyTerm(
                curie=curie,
                iri=norm.get("iri") or f"urn:local:{curie}",
                label=label,
                definition=definition,
                synonyms=syns,
                parent_curies=parents,
            )

    oid = ontology_id or p.stem
    return OntologyGraph(
        ontology_id=oid,
        title=oid,
        source_uri=str(p),
        source_format="tsv",
        preferred_prefix=oid.upper(),
        content_sha256=sha,
        terms=terms,
    )


def load_ontology(source: Path | str) -> OntologyGraph:
    """Universal loader dispatching directory (OLS4 snapshot), .obo, .owl, or .tsv/.csv."""
    p = Path(source).expanduser()
    if p.is_dir():
        return load_ols4_snapshot_dir(p)
    ext = p.suffix.lower()
    if ext == ".obo":
        return load_obo_file(p)
    if ext in {".owl", ".rdf", ".xml"}:
        return load_owl_file(p)
    if ext in {".tsv", ".csv"}:
        return load_term_tsv(p)
    raise ValueError(f"Unsupported ontology source: {source}")


def audit_ontology_hygiene(graph: OntologyGraph) -> OntologyHygieneReport:
    """Run an automatic pre-ingestion hygiene check on a loaded ontology."""
    issues: list[HygieneIssue] = []
    label_to_curies: dict[str, list[str]] = defaultdict(list)
    with_def = 0
    with_syn = 0
    missing_label = 0

    for term in graph.terms.values():
        if term.definition.strip():
            with_def += 1
        if term.synonyms:
            with_syn += 1

        lbl = term.label.strip()
        if not lbl or lbl == term.curie or lbl == term.curie.replace(":", "_"):
            missing_label += 1
            issues.append(
                HygieneIssue(
                    code="missing_label",
                    severity="warning",
                    curies=[term.curie],
                    message=f"Class {term.curie} has missing or ID-only label ({term.label!r}).",
                )
            )
        else:
            label_to_curies[lbl.lower()].append(term.curie)
            if lbl.endswith((",", ";", ".")) or "  " in lbl or "indivudual" in lbl.lower():
                issues.append(
                    HygieneIssue(
                        code="label_punctuation",
                        severity="warning",
                        curies=[term.curie],
                        message=f"Suspicious punctuation or typo in label for {term.curie}: {lbl!r}.",
                    )
                )

    dup_count = 0
    for lbl_lower, curies in sorted(label_to_curies.items()):
        if len(curies) > 1:
            dup_count += 1
            issues.append(
                HygieneIssue(
                    code="duplicate_label",
                    severity="error",
                    curies=sorted(curies),
                    message=(
                        f"Duplicate label {lbl_lower!r} shared by {sorted(curies)} — "
                        "TraitTrawler will key strictly by CURIE/IRI."
                    ),
                )
            )

    total = len(graph.terms)
    if total > 0 and with_def / total < 0.5:
        issues.append(
            HygieneIssue(
                code="sparse_definitions",
                severity="info",
                message=(
                    f"Only {with_def}/{total} classes ({with_def / total:.0%}) have definitions; "
                    "enrich extraction cues via the versioned Rulebook."
                ),
            )
        )

    if total > 0 and with_syn == 0:
        issues.append(
            HygieneIssue(
                code="no_synonyms",
                severity="info",
                message=(
                    f"0/{total} classes have ontology synonyms; seed domain synonyms in the Rulebook."
                ),
            )
        )

    # Check declared baseUri vs actual class IRIs
    if graph.declared_base_uris and graph.terms:
        sample_iris = [t.iri for t in graph.terms.values() if t.curie.startswith(f"{graph.preferred_prefix}:")]
        if sample_iris and not any(
            any(iri.startswith(base) for base in graph.declared_base_uris) for iri in sample_iris
        ):
            issues.append(
                HygieneIssue(
                    code="namespace_mismatch",
                    severity="warning",
                    message=(
                        f"Declared baseUri {graph.declared_base_uris} does not match actual "
                        f"{graph.preferred_prefix} class IRIs (e.g. {sample_iris[0]})."
                    ),
                )
            )

    return OntologyHygieneReport(
        total_classes=total,
        with_definitions=with_def,
        with_synonyms=with_syn,
        duplicate_label_count=dup_count,
        missing_label_count=missing_label,
        issues=issues,
    )

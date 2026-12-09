"""Deterministic taxonomy resolver preserving verbatim printed_name + live cached GBIF v2 & NCBI TaxID."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from traittrawler.core.models import CanonicalRecord
from traittrawler.core.types import TaxonIdentityInput

GBIF_V2_MATCH_URL = "https://api.gbif.org/v2/species/match"
NCBI_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
UA = "TraitTrawler/2.0 (mailto:blackmonlab@tamu.edu)"


@dataclass
class BatchTaxonomySummary:
    records_scanned: int
    records_updated: int
    resolved_with_ncbi: int
    resolved_with_gbif: int
    unresolved: int


def parse_printed_binomial(printed_name: str) -> tuple[str | None, str | None]:
    """Extract (binomial, subspecies_epithet) without mutating printed_name."""
    cleaned = re.sub(r"\s+", " ", (printed_name or "").strip())
    cleaned = re.sub(r"\([^)]*\)", "", cleaned).strip()
    parts = [p for p in cleaned.split(" ") if p]
    if len(parts) >= 3 and parts[1].islower() and parts[2].islower() and not parts[2].startswith("sp"):
        return f"{parts[0]} {parts[1]}", parts[2]
    if len(parts) >= 2 and parts[1].islower():
        return f"{parts[0]} {parts[1]}", None
    return None, None


class TaxonomyResolver:
    """Resolves printed taxon names deterministically against a pinned local cache + GBIF v2 + NCBI Taxonomy."""

    def __init__(
        self,
        *,
        snapshot_id: str = "gbif-v2+ncbi-cached",
        cache_path: Path | str | None = None,
        offline: bool = True,
        rate_limit_delay: float = 0.25,
    ) -> None:
        self.snapshot_id = snapshot_id
        self.offline = offline
        self.rate_limit_delay = rate_limit_delay
        self.cache_path = Path(cache_path) if cache_path else None
        self._cache: dict[str, dict[str, Any]] = {}
        if self.cache_path and self.cache_path.exists():
            try:
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._cache = {}

    def register_pinned_entry(
        self,
        printed_or_canonical: str,
        *,
        canonical_species: str,
        ncbi_taxid: int | None = None,
        gbif_usage_key: int | None = None,
        otl_ott_id: int | None = None,
        taxon_rank: str = "SPECIES",
        resolution_status: str = "exact",
    ) -> None:
        key = printed_or_canonical.strip().lower()
        self._cache[key] = {
            "canonical_species": canonical_species,
            "ncbi_taxid": ncbi_taxid,
            "gbif_usage_key": gbif_usage_key,
            "otl_ott_id": otl_ott_id,
            "taxon_rank": taxon_rank,
            "resolution_status": resolution_status,
        }
        self._save_cache()

    def _save_cache(self) -> None:
        if self.cache_path:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(json.dumps(self._cache, indent=2, sort_keys=True), encoding="utf-8")

    def _lookup_ncbi_taxid(self, client: httpx.Client, scientific_name: str) -> int | None:
        if not scientific_name:
            return None
        try:
            r = client.get(
                NCBI_ESEARCH_URL,
                params={
                    "db": "taxonomy",
                    "term": f"{scientific_name}[Scientific Name]",
                    "retmode": "json",
                    "retmax": "3",
                },
            )
            r.raise_for_status()
            idlist = (r.json().get("esearchresult") or {}).get("idlist") or []
            if idlist:
                return int(idlist[0])
        except Exception:
            return None
        return None

    def resolve(self, printed_name: str, *, kingdom: str | None = None) -> TaxonIdentityInput:
        """Always preserve printed_name verbatim; attach subspecies + pinned GBIF v2 & NCBI TaxIDs."""
        raw = (printed_name or "").strip()
        binomial, subspecies = parse_printed_binomial(raw)

        # 1. Pinned local cache lookup
        for candidate_key in filter(None, [raw.lower(), (binomial or "").lower()]):
            if candidate_key in self._cache:
                entry = self._cache[candidate_key]
                return TaxonIdentityInput(
                    printed_name=raw,
                    canonical_species=entry.get("canonical_species"),
                    subspecies=subspecies,
                    taxon_rank=entry.get("taxon_rank", "SUBSPECIES" if subspecies else "SPECIES"),
                    ncbi_taxid=entry.get("ncbi_taxid"),
                    gbif_usage_key=entry.get("gbif_usage_key"),
                    otl_ott_id=entry.get("otl_ott_id"),
                    resolution_status=entry.get("resolution_status", "exact"),
                    taxonomy_snapshot_id=self.snapshot_id,
                )

        if self.offline:
            return TaxonIdentityInput(
                printed_name=raw,
                canonical_species=binomial,
                subspecies=subspecies,
                taxon_rank="SUBSPECIES" if subspecies else ("SPECIES" if binomial else "UNPARSED"),
                resolution_status="deferred_offline",
                taxonomy_snapshot_id=self.snapshot_id,
            )

        # 2. Live GBIF v2 Species Match + NCBI E-utilities TaxID lookup
        query_name = binomial or raw
        params: dict[str, str] = {"scientificName": query_name}
        if kingdom:
            params["kingdom"] = kingdom

        canonical = binomial
        gbif_key: int | None = None
        rank = "SUBSPECIES" if subspecies else "SPECIES"
        res_status = "unresolved"

        with httpx.Client(timeout=15.0, headers={"User-Agent": UA}) as client:
            try:
                if self.rate_limit_delay > 0:
                    time.sleep(self.rate_limit_delay)
                resp = client.get(GBIF_V2_MATCH_URL, params=params)
                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage") or {}
                match_type = (data.get("diagnostics") or {}).get("matchType") or data.get("matchType") or "NONE"
                canonical = usage.get("canonicalName") or data.get("canonicalName") or binomial
                raw_key = usage.get("key") or data.get("usageKey")
                gbif_key = int(raw_key) if raw_key is not None else None
                rank = str(usage.get("rank") or rank)
                status_map = {
                    "EXACT": "exact",
                    "VARIANT": "synonym",
                    "FUZZY": "fuzzy_needs_review",
                    "HIGHERRANK": "higher_rank",
                }
                res_status = status_map.get(str(match_type).upper(), "unresolved")
            except Exception:
                res_status = "lookup_error"

            # Lookup NCBI TaxID using resolved canonical species (or printed binomial)
            ncbi_taxid = self._lookup_ncbi_taxid(client, canonical or query_name)
            if ncbi_taxid is not None and res_status in {"unresolved", "lookup_error"}:
                res_status = "ncbi_matched"

        if (canonical or ncbi_taxid is not None) and res_status in {"exact", "synonym", "ncbi_matched"}:
            self.register_pinned_entry(
                query_name,
                canonical_species=canonical or query_name,
                ncbi_taxid=ncbi_taxid,
                gbif_usage_key=gbif_key,
                taxon_rank=rank,
                resolution_status=res_status,
            )

        return TaxonIdentityInput(
            printed_name=raw,
            canonical_species=canonical,
            subspecies=subspecies,
            taxon_rank=rank,
            ncbi_taxid=ncbi_taxid,
            gbif_usage_key=gbif_key,
            resolution_status=res_status,
            taxonomy_snapshot_id=self.snapshot_id,
        )


def resolve_project_records_taxonomy(
    session: Session,
    *,
    project_id: str,
    resolver: TaxonomyResolver,
    kingdom: str | None = None,
    limit: int = 200,
) -> BatchTaxonomySummary:
    """Resolve GBIF v2 + NCBI TaxIDs for unresolved records in a project without touching printed_name."""
    recs = session.execute(
        select(CanonicalRecord)
        .where(CanonicalRecord.project_id == project_id)
        .order_by(CanonicalRecord.created_at)
        .limit(limit)
    ).scalars().all()

    updated = 0
    with_ncbi = 0
    with_gbif = 0
    unresolved = 0

    for rec in recs:
        if rec.ncbi_taxid is not None and rec.gbif_usage_key is not None:
            with_ncbi += 1
            with_gbif += 1
            continue
        res = resolver.resolve(rec.printed_name, kingdom=kingdom)
        rec.canonical_species = res.canonical_species or rec.canonical_species
        rec.subspecies = res.subspecies or rec.subspecies
        rec.taxon_rank = res.taxon_rank or rec.taxon_rank
        rec.ncbi_taxid = res.ncbi_taxid if res.ncbi_taxid is not None else rec.ncbi_taxid
        rec.gbif_usage_key = res.gbif_usage_key if res.gbif_usage_key is not None else rec.gbif_usage_key
        rec.taxon_resolution_status = res.resolution_status
        rec.taxonomy_snapshot_id = res.taxonomy_snapshot_id
        updated += 1
        if rec.ncbi_taxid is not None:
            with_ncbi += 1
        if rec.gbif_usage_key is not None:
            with_gbif += 1
        if rec.ncbi_taxid is None and rec.gbif_usage_key is None:
            unresolved += 1

    session.flush()
    return BatchTaxonomySummary(
        records_scanned=len(recs),
        records_updated=updated,
        resolved_with_ncbi=with_ncbi,
        resolved_with_gbif=with_gbif,
        unresolved=unresolved,
    )

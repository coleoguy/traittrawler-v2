"""Deterministic taxonomy resolver preserving verbatim printed_name + pinned snapshots."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

from traittrawler.core.types import TaxonIdentityInput

GBIF_V2_MATCH_URL = "https://api.gbif.org/v2/species/match"


def parse_printed_binomial(printed_name: str) -> tuple[str | None, str | None]:
    """Extract (binomial, subspecies_epithet) without mutating printed_name."""
    cleaned = re.sub(r"\s+", " ", (printed_name or "").strip())
    # Strip parenthetical authority/notes if present
    cleaned = re.sub(r"\([^)]*\)", "", cleaned).strip()
    parts = [p for p in cleaned.split(" ") if p]
    if len(parts) >= 3 and parts[1].islower() and parts[2].islower() and not parts[2].startswith("sp"):
        return f"{parts[0]} {parts[1]}", parts[2]
    if len(parts) >= 2 and parts[1].islower():
        return f"{parts[0]} {parts[1]}", None
    return None, None


class TaxonomyResolver:
    """Resolves printed taxon names deterministically against a local pinned snapshot or GBIF v2."""

    def __init__(
        self,
        *,
        snapshot_id: str = "local-pinned-v1",
        cache_path: Path | str | None = None,
        offline: bool = True,
    ) -> None:
        self.snapshot_id = snapshot_id
        self.offline = offline
        self.cache_path = Path(cache_path) if cache_path else None
        self._cache: dict[str, dict[str, Any]] = {}
        if self.cache_path and self.cache_path.exists():
            self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))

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
            self.cache_path.write_text(json.dumps(self._cache, indent=2), encoding="utf-8")

    def resolve(self, printed_name: str, *, kingdom: str | None = None) -> TaxonIdentityInput:
        """Always preserve printed_name verbatim; attach subspecies + pinned IDs."""
        raw = (printed_name or "").strip()
        binomial, subspecies = parse_printed_binomial(raw)

        # 1. Exact or binomial lookup in pinned local snapshot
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

        # 2. Live GBIF v2 Species Match (replaces stale 2023 GBIF v1 endpoint)
        params: dict[str, str] = {"scientificName": binomial or raw}
        if kingdom:
            params["kingdom"] = kingdom
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(GBIF_V2_MATCH_URL, params=params)
                resp.raise_for_status()
                data = resp.json()
        except Exception:
            return TaxonIdentityInput(
                printed_name=raw,
                canonical_species=binomial,
                subspecies=subspecies,
                resolution_status="lookup_error",
                taxonomy_snapshot_id=self.snapshot_id,
            )

        usage = data.get("usage") or {}
        match_type = (data.get("diagnostics") or {}).get("matchType") or data.get("matchType") or "NONE"
        canonical = usage.get("canonicalName") or data.get("canonicalName") or binomial
        gbif_key = usage.get("key") or data.get("usageKey")
        status_map = {
            "EXACT": "exact",
            "VARIANT": "synonym",
            "FUZZY": "fuzzy_needs_review",
            "HIGHERRANK": "higher_rank",
        }
        res_status = status_map.get(str(match_type).upper(), "unresolved")

        if canonical and res_status in {"exact", "synonym"}:
            self.register_pinned_entry(
                raw,
                canonical_species=canonical,
                gbif_usage_key=int(gbif_key) if gbif_key else None,
                taxon_rank=str(usage.get("rank") or "SPECIES"),
                resolution_status=res_status,
            )

        return TaxonIdentityInput(
            printed_name=raw,
            canonical_species=canonical,
            subspecies=subspecies,
            taxon_rank=str(usage.get("rank") or ("SUBSPECIES" if subspecies else "SPECIES")),
            gbif_usage_key=int(gbif_key) if gbif_key else None,
            resolution_status=res_status,
            taxonomy_snapshot_id=self.snapshot_id,
        )

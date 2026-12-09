"""Literature search, 5-source OA PDF cascade, and Deep Research lead ingestion."""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

UA = "TraitTrawler/2.0 (mailto:blackmonlab@tamu.edu)"


class LiteratureCandidate(BaseModel):
    doi: str | None = None
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    journal: str | None = None
    abstract: str | None = None
    source: str = "manual"
    oa_pdf_url: str | None = None


def normalize_doi(doi: str | None) -> str | None:
    if not doi:
        return None
    clean = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi.strip(), flags=re.I)
    clean = clean.strip().rstrip(".")
    return clean if clean.startswith("10.") else None


def extract_dois_from_text(text: str) -> list[str]:
    """Parse DOIs from Deep Research Markdown/text reports or plain citation lists."""
    raw = re.findall(r"\b(10\.\d{4,9}/[^\s\"'<>)\]},;]+)", text or "")
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        cleaned = item.rstrip(".,;:)")
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def import_deep_research_report(text: str, *, source_label: str = "deep_research") -> list[LiteratureCandidate]:
    """Extract candidate papers from a pasted Deep Research report (ChatGPT/Claude/Gemini/Edison)."""
    dois = extract_dois_from_text(text)
    return [
        LiteratureCandidate(doi=d, title=f"Lead from {source_label} ({d})", source=source_label)
        for d in dois
    ]


def search_openalex(query: str, *, max_results: int = 25, timeout: float = 20.0) -> list[LiteratureCandidate]:
    """Search OpenAlex works API cleanly without an API key."""
    url = "https://api.openalex.org/works"
    params = {"search": query, "per-page": min(max_results, 100)}
    with httpx.Client(timeout=timeout, headers={"User-Agent": UA}) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        data = r.json()

    out: list[LiteratureCandidate] = []
    for w in data.get("results", []):
        doi = normalize_doi(w.get("doi"))
        title = (w.get("title") or "").strip()
        if not title:
            continue
        authors = [
            a.get("author", {}).get("display_name", "")
            for a in (w.get("authorships") or [])[:8]
            if a.get("author", {}).get("display_name")
        ]
        boa = w.get("best_oa_location") or {}
        loc_src = (w.get("primary_location") or {}).get("source") or {}
        out.append(
            LiteratureCandidate(
                doi=doi,
                title=title,
                authors=authors,
                year=w.get("publication_year"),
                journal=loc_src.get("display_name"),
                source="openalex",
                oa_pdf_url=boa.get("pdf_url"),
            )
        )
    return out


def fetch_oa_pdf_cascade(
    candidate: LiteratureCandidate,
    *,
    email: str = "blackmonlab@tamu.edu",
    timeout: float = 25.0,
) -> tuple[bytes | None, str | None, list[str]]:
    """5-source OA PDF fetch cascade: direct OA -> OpenAlex -> Unpaywall -> EuropePMC -> bioRxiv -> CrossRef."""
    errors: list[str] = []
    doi = normalize_doi(candidate.doi)

    def _try_pdf(url: str, label: str) -> bytes | None:
        try:
            with httpx.Client(
                timeout=timeout,
                follow_redirects=True,
                headers={"User-Agent": UA, "Accept": "application/pdf"},
            ) as client:
                r = client.get(url)
                ct = (r.headers.get("content-type") or "").lower()
                if r.status_code == 200 and (b"%PDF" in r.content[:1024] or "pdf" in ct):
                    return r.content
                errors.append(f"{label}:HTTP_{r.status_code}")
        except Exception as exc:
            errors.append(f"{label}:{exc.__class__.__name__}")
        return None

    # 0. Pre-discovered OA URL
    if candidate.oa_pdf_url:
        pdf = _try_pdf(candidate.oa_pdf_url, "direct_oa")
        if pdf:
            return pdf, "direct_oa", errors

    if not doi:
        return None, None, errors

    # 1. OpenAlex
    try:
        with httpx.Client(timeout=15.0, headers={"User-Agent": UA}) as client:
            r = client.get(f"https://api.openalex.org/works/doi:{quote(doi, safe='')}")
            if r.status_code == 200:
                data = r.json()
                for loc in [data.get("best_oa_location") or {}, *(data.get("locations") or [])]:
                    pdf_url = loc.get("pdf_url")
                    if pdf_url:
                        pdf = _try_pdf(pdf_url, "openalex")
                        if pdf:
                            return pdf, "openalex", errors
    except Exception as exc:
        errors.append(f"openalex:{exc.__class__.__name__}")

    # 2. Unpaywall
    try:
        with httpx.Client(timeout=15.0, headers={"User-Agent": UA}) as client:
            r = client.get(f"https://api.unpaywall.org/v2/{quote(doi, safe='')}", params={"email": email})
            if r.status_code == 200:
                data = r.json()
                for loc in [data.get("best_oa_location") or {}, *(data.get("oa_locations") or [])]:
                    pdf_url = loc.get("url_for_pdf")
                    if pdf_url:
                        pdf = _try_pdf(pdf_url, "unpaywall")
                        if pdf:
                            return pdf, "unpaywall", errors
    except Exception as exc:
        errors.append(f"unpaywall:{exc.__class__.__name__}")

    # 3. EuropePMC / PMC
    try:
        with httpx.Client(timeout=15.0, headers={"User-Agent": UA}) as client:
            r = client.get(
                "https://www.ncbi.nlm.nih.gov/pmc/utils/idconv/v1.0/",
                params={"ids": doi, "format": "json"},
            )
            if r.status_code == 200:
                recs = r.json().get("records") or []
                if recs and recs[0].get("pmcid"):
                    pmcid = recs[0]["pmcid"]
                    pdf = _try_pdf(f"https://europepmc.org/articles/{pmcid}?pdf=render", "europepmc")
                    if pdf:
                        return pdf, "europepmc", errors
    except Exception as exc:
        errors.append(f"europepmc:{exc.__class__.__name__}")

    # 4. bioRxiv (both legacy 10.1101 and newer 10.64898 prefixes!)
    if doi.startswith(("10.1101/", "10.64898/")):
        pdf = _try_pdf(f"https://www.biorxiv.org/content/{doi}.full.pdf", "biorxiv")
        if pdf:
            return pdf, "biorxiv", errors

    # 5. CrossRef TDM PDF links
    try:
        with httpx.Client(timeout=15.0, headers={"User-Agent": UA}) as client:
            r = client.get(f"https://api.crossref.org/works/{quote(doi, safe='')}")
            if r.status_code == 200:
                for link in (r.json().get("message") or {}).get("link") or []:
                    u = link.get("URL") or ""
                    if "pdf" in (link.get("content-type") or "").lower() or "pdf" in u.lower():
                        pdf = _try_pdf(u, "crossref")
                        if pdf:
                            return pdf, "crossref", errors
    except Exception as exc:
        errors.append(f"crossref:{exc.__class__.__name__}")

    return None, None, errors


def save_candidates_jsonl(candidates: list[LiteratureCandidate], path: Path | str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8") as fh:
        for c in candidates:
            fh.write(json.dumps(c.model_dump()) + "\n")

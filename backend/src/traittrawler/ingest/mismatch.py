"""Pre-extraction PDF-vs-metadata mismatch verifier (catches mislabeled downloads)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_STOP = {
    "with", "from", "that", "this", "into", "upon", "using", "based",
    "study", "studies", "analysis", "evolution", "between", "during", "across",
}


@dataclass(frozen=True)
class MismatchResult:
    status: str  # matched, mismatch, unchecked
    score: float
    reason: str


def _title_tokens(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z]{4,}", (text or "").lower())
        if w not in _STOP
    }


def _norm_doi(doi: str) -> str:
    s = (doi or "").strip().lower()
    s = re.sub(r"^https?://(dx\.)?doi\.org/", "", s)
    return s.strip()


def check_pdf_metadata_mismatch(
    first_pages_text: str,
    *,
    expected_title: str | None = None,
    expected_doi: str | None = None,
) -> MismatchResult:
    """Verify that the PDF's first pages plausibly match its expected DOI or title."""
    if not expected_title and not expected_doi:
        return MismatchResult(status="unchecked", score=1.0, reason="No expected DOI or title provided.")

    page_lower = (first_pages_text or "").lower()
    if not page_lower.strip():
        return MismatchResult(
            status="mismatch",
            score=0.0,
            reason="PDF first pages contain no extractable text (OCR may be required).",
        )

    # 1. Exact DOI match is decisive
    if expected_doi:
        clean_doi = _norm_doi(expected_doi)
        if clean_doi and clean_doi in page_lower:
            return MismatchResult(status="matched", score=1.0, reason=f"Exact DOI {clean_doi} found.")

    # 2. Title token overlap
    if expected_title:
        exp_tokens = _title_tokens(expected_title)
        if len(exp_tokens) < 2:
            return MismatchResult(status="unchecked", score=1.0, reason="Expected title too short.")
        pdf_tokens = _title_tokens(page_lower[:6000])
        overlap = len(exp_tokens & pdf_tokens) / len(exp_tokens)
        if overlap >= 0.45:
            return MismatchResult(
                status="matched",
                score=round(overlap, 3),
                reason=f"Title token overlap {overlap:.0%} meets threshold.",
            )
        return MismatchResult(
            status="mismatch",
            score=round(overlap, 3),
            reason=f"Low title overlap ({overlap:.0%}) and expected DOI not found — likely mislabeled PDF.",
        )

    return MismatchResult(
        status="mismatch",
        score=0.0,
        reason=f"Expected DOI {expected_doi!r} not found in first pages.",
    )

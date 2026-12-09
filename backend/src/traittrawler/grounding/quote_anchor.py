"""Deterministic verbatim quote & bounding-box grounding (outside any LLM)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from traittrawler.core.types import GroundingMode
from traittrawler.ingest.pdf_parser import sanitize_pdf_text

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "in", "to", "for", "with", "on", "at",
    "by", "from", "is", "was", "were", "are", "be", "been", "as", "that", "this",
    "these", "those", "we", "it", "its", "their", "our", "not", "no", "but",
    "if", "than", "then", "also", "such", "all", "any", "each", "see", "fig",
    "figure", "table", "study", "data",
}


@dataclass(frozen=True)
class QuoteGroundingResult:
    mode: GroundingMode
    score: float
    context_before_10w: str | None = None
    context_after_10w: str | None = None
    matched_bboxes: list[list[float]] | None = None


def _fold(text: str) -> str:
    clean = sanitize_pdf_text(text)
    return re.sub(r"\s+", " ", clean).strip().lower()


def _content_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", _fold(text)) if w not in _STOPWORDS}


def _extract_surrounding_words(page_text: str, start_idx: int, end_idx: int) -> tuple[str, str]:
    before = page_text[:start_idx].strip().split()
    after = page_text[end_idx:].strip().split()
    return " ".join(before[-10:]), " ".join(after[:10])


def _locate_bboxes(quote: str, blocks: list[dict[str, Any]] | None) -> list[list[float]] | None:
    if not blocks:
        return None
    q_fold = _fold(quote)
    q_tokens = _content_tokens(quote)
    matched: list[list[float]] = []

    for blk in blocks:
        b_text = _fold(blk.get("text", ""))
        bbox = blk.get("bbox")
        if not b_text or not bbox:
            continue
        if q_fold in b_text or (len(q_fold) >= 24 and q_fold[:24] in b_text):
            matched.append(bbox)
        elif q_tokens:
            b_tokens = _content_tokens(b_text)
            if b_tokens and len(q_tokens & b_tokens) / len(q_tokens) >= 0.6:
                matched.append(bbox)
    return matched or None


def verify_quote_against_page(
    quote: str,
    page_clean_text: str,
    *,
    page_blocks: list[dict[str, Any]] | None = None,
    token_overlap_threshold: float = 0.70,
) -> QuoteGroundingResult:
    """Deterministically verify that a quote exists in the cached page text."""
    q_fold = _fold(quote)
    p_fold = _fold(page_clean_text)

    if len(q_fold) < 5 or not p_fold:
        return QuoteGroundingResult(mode=GroundingMode.FAILED, score=0.0)

    # 1. Exact normalized substring
    idx = p_fold.find(q_fold)
    if idx != -1:
        before, after = _extract_surrounding_words(p_fold, idx, idx + len(q_fold))
        return QuoteGroundingResult(
            mode=GroundingMode.STRICT_SUBSTRING,
            score=1.0,
            context_before_10w=before,
            context_after_10w=after,
            matched_bboxes=_locate_bboxes(quote, page_blocks),
        )

    # 2. Punctuation-stripped substring
    q_alnum = re.sub(r"[^a-z0-9 ]+", " ", q_fold)
    q_alnum = re.sub(r"\s+", " ", q_alnum).strip()
    p_alnum = re.sub(r"[^a-z0-9 ]+", " ", p_fold)
    p_alnum = re.sub(r"\s+", " ", p_alnum).strip()
    idx2 = p_alnum.find(q_alnum)
    if idx2 != -1 and len(q_alnum) >= 8:
        before, after = _extract_surrounding_words(p_alnum, idx2, idx2 + len(q_alnum))
        return QuoteGroundingResult(
            mode=GroundingMode.NORMALIZED_SUBSTRING,
            score=0.95,
            context_before_10w=before,
            context_after_10w=after,
            matched_bboxes=_locate_bboxes(quote, page_blocks),
        )

    # 3. Content-token overlap (for reconstructed table cells)
    q_tokens = _content_tokens(q_fold)
    p_tokens = _content_tokens(p_fold)
    if q_tokens:
        overlap = len(q_tokens & p_tokens) / len(q_tokens)
        if overlap >= token_overlap_threshold:
            return QuoteGroundingResult(
                mode=GroundingMode.TOKEN_OVERLAP,
                score=round(overlap, 3),
                matched_bboxes=_locate_bboxes(quote, page_blocks),
            )
        return QuoteGroundingResult(mode=GroundingMode.FAILED, score=round(overlap, 3))

    return QuoteGroundingResult(mode=GroundingMode.FAILED, score=0.0)

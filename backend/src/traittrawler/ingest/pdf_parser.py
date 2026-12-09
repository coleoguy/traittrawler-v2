"""Layout-aware PDF text, bounding-box, table, and figure extraction with ligature hygiene."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf
from sqlalchemy.orm import Session

from traittrawler.core.blobs import BlobStore
from traittrawler.core.models import Document, DocumentPage
from traittrawler.ingest.mismatch import check_pdf_metadata_mismatch

_LIGATURE_MAP = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u2013": "-",
    "\u2014": "-",
    "\u2212": "-",
    "\u00a0": " ",
}


def sanitize_pdf_text(text: str) -> str:
    """Fix NUL-byte ligatures, soft hyphens, smart quotes, and line-wrap hyphens."""
    if not text:
        return ""
    # Strip NUL bytes (fixes Yoshida 173-NUL fi-ligature corruption)
    t = text.replace("\x00", "")
    # Strip soft hyphens (U+00AD)
    t = t.replace("\u00ad", "")
    for src, dst in _LIGATURE_MAP.items():
        t = t.replace(src, dst)
    t = unicodedata.normalize("NFKC", t)
    # Dehyphenate line breaks: chromo-\nsome -> chromosome
    t = re.sub(r"-\s*\n\s*", "", t)
    # Normalize runs of spaces/tabs while keeping paragraph breaks
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


@dataclass
class ParsedPage:
    page_number: int
    raw_text: str
    clean_text: str
    blocks: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    figures: list[dict[str, Any]] = field(default_factory=list)
    needs_ocr: bool = False


@dataclass
class ParsedDocument:
    page_count: int
    extracted_title: str | None
    ocr_required: bool
    pages: list[ParsedPage]


def parse_pdf(path: Path | str, *, min_chars_per_page: int = 40) -> ParsedDocument:
    """Extract sanitized text, block bounding boxes, tables, and figure regions via PyMuPDF."""
    p = Path(path).expanduser().resolve()
    doc = pymupdf.open(p)
    pages: list[ParsedPage] = []
    ocr_pages = 0
    extracted_title = (doc.metadata or {}).get("title") or None

    try:
        for idx in range(len(doc)):
            page = doc[idx]
            raw_text = page.get_text("text") or ""
            clean_text = sanitize_pdf_text(raw_text)

            # Text blocks with bounding boxes for pdf.js highlighting
            blocks: list[dict[str, Any]] = []
            for b in page.get_text("blocks"):
                if len(b) >= 5 and isinstance(b[4], str) and b[4].strip():
                    blocks.append(
                        {
                            "bbox": [round(float(b[0]), 2), round(float(b[1]), 2), round(float(b[2]), 2), round(float(b[3]), 2)],
                            "text": sanitize_pdf_text(b[4]),
                        }
                    )

            # Detected tables
            tables: list[dict[str, Any]] = []
            try:
                finder = page.find_tables()
                for t_idx, tbl in enumerate(finder.tables):
                    tables.append(
                        {
                            "table_index": t_idx,
                            "bbox": [round(float(v), 2) for v in tbl.bbox],
                            "row_count": len(tbl.extract()),
                            "rows": tbl.extract()[:50],
                        }
                    )
            except Exception:
                pass

            # Detected embedded images (figure candidates)
            figures: list[dict[str, Any]] = []
            for img_idx, img_info in enumerate(page.get_image_info(xrefs=True)):
                bbox = img_info.get("bbox")
                if bbox:
                    w = bbox[2] - bbox[0]
                    h = bbox[3] - bbox[1]
                    if w >= 60 and h >= 60:
                        figures.append(
                            {
                                "figure_index": img_idx,
                                "bbox": [round(float(v), 2) for v in bbox],
                                "width": round(float(w), 2),
                                "height": round(float(h), 2),
                            }
                        )

            needs_ocr = len(clean_text) < min_chars_per_page
            if needs_ocr:
                ocr_pages += 1

            pages.append(
                ParsedPage(
                    page_number=idx + 1,
                    raw_text=raw_text,
                    clean_text=clean_text,
                    blocks=blocks,
                    tables=tables,
                    figures=figures,
                    needs_ocr=needs_ocr,
                )
            )

        if not extracted_title and pages and pages[0].blocks:
            extracted_title = pages[0].blocks[0]["text"][:200]
    finally:
        doc.close()

    ocr_required = bool(pages) and (ocr_pages / len(pages) >= 0.5)
    return ParsedDocument(
        page_count=len(pages),
        extracted_title=extracted_title,
        ocr_required=ocr_required,
        pages=pages,
    )


def render_region_crop(
    pdf_path: Path | str,
    *,
    page_number: int,
    bbox: list[float],
    blob_store: BlobStore,
    dpi: int = 220,
) -> str:
    """Render a figure or table bounding box to PNG and store in BlobStore; return relpath."""
    doc = pymupdf.open(Path(pdf_path))
    try:
        page = doc[page_number - 1]
        clip = pymupdf.Rect(*bbox)
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        png_bytes = pix.tobytes("png")
    finally:
        doc.close()
    stored = blob_store.put_bytes(png_bytes, suffix=".png")
    return stored.relpath


def ingest_pdf_into_db(
    session: Session,
    *,
    blob_store: BlobStore,
    project_id: str,
    pdf_path: Path | str,
    expected_doi: str | None = None,
    expected_title: str | None = None,
) -> Document:
    """Content-address, parse, mismatch-check, and persist a PDF into the database."""
    src = Path(pdf_path).expanduser().resolve()
    stored = blob_store.put_file(src, suffix=".pdf")

    existing = session.get(Document, stored.sha256)
    if existing is not None:
        return existing

    parsed = parse_pdf(stored.abspath)
    first_two = "\n".join(pg.clean_text for pg in parsed.pages[:2])
    mm = check_pdf_metadata_mismatch(
        first_two,
        expected_title=expected_title,
        expected_doi=expected_doi,
    )

    doc_row = Document(
        sha256=stored.sha256,
        project_id=project_id,
        original_filename=src.name,
        blob_relpath=stored.relpath,
        page_count=parsed.page_count,
        doi=expected_doi,
        expected_title=expected_title,
        extracted_title=parsed.extracted_title,
        mismatch_status=mm.status,
        mismatch_score=mm.score,
        ocr_required=parsed.ocr_required,
    )
    session.add(doc_row)
    session.flush()

    for pg in parsed.pages:
        session.add(
            DocumentPage(
                document_sha256=stored.sha256,
                page_number=pg.page_number,
                raw_text=pg.raw_text,
                clean_text=pg.clean_text,
                ocr_applied=False,
                blocks_json=pg.blocks,
                tables_json=pg.tables,
                figures_json=pg.figures,
            )
        )
    session.flush()
    return doc_row

"""Native macOS Apple Vision OCR (Neural Engine, zero external deps) with PDF coordinate bboxes."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from traittrawler.core.blobs import BlobStore
from traittrawler.core.models import Document, DocumentPage
from traittrawler.ingest.pdf_parser import sanitize_pdf_text

_SWIFT_OCR_SOURCE = r"""
import Foundation
import Vision
import ImageIO

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: tt_vision_ocr <image_path>\n", stderr)
    exit(2)
}

let imgPath = CommandLine.arguments[1]
let url = URL(fileURLWithPath: imgPath)
guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
      let cgImg = CGImageSourceCreateImageAtIndex(src, 0, nil) else {
    fputs("Failed to load image: \(imgPath)\n", stderr)
    exit(1)
}

let req = VNRecognizeTextRequest()
req.recognitionLevel = .accurate
req.usesLanguageCorrection = true

let handler = VNImageRequestHandler(cgImage: cgImg, options: [:])
do {
    try handler.perform([req])
    var out: [[String: Any]] = []
    for obs in (req.results ?? []) {
        guard let cand = obs.topCandidates(1).first else { continue }
        let bb = obs.boundingBox
        out.append([
            "text": cand.string,
            "confidence": Double(cand.confidence),
            "norm_bbox": [Double(bb.origin.x), Double(bb.origin.y), Double(bb.size.width), Double(bb.size.height)]
        ])
    }
    let data = try JSONSerialization.data(withJSONObject: out, options: [])
    FileHandle.standardOutput.write(data)
} catch {
    fputs("Vision OCR error: \(error)\n", stderr)
    exit(1)
}
"""


@dataclass
class PageOCRResult:
    page_number: int
    clean_text: str
    blocks: list[dict[str, Any]]
    engine: str


class AppleVisionOCR:
    """Compiles a tiny native Swift Vision helper once and runs OCR on Apple Silicon ANE."""

    def __init__(self, cache_dir: Path | str | None = None) -> None:
        base = Path(cache_dir).expanduser().resolve() if cache_dir else Path(tempfile.gettempdir()) / "traittrawler_bin"
        base.mkdir(parents=True, exist_ok=True)
        self.bin_path = base / "tt_vision_ocr"
        self.src_path = base / "tt_vision_ocr.swift"

    @staticmethod
    def is_available() -> bool:
        return platform.system() == "Darwin" and shutil.which("swiftc") is not None

    def ensure_compiled(self) -> Path:
        if self.bin_path.exists() and os.access(self.bin_path, os.X_OK):
            return self.bin_path
        self.src_path.write_text(_SWIFT_OCR_SOURCE, encoding="utf-8")
        env = dict(os.environ)
        env.setdefault("CLANG_MODULE_CACHE_PATH", str(self.bin_path.parent / "clang_cache"))
        proc = subprocess.run(
            ["swiftc", "-O", str(self.src_path), "-o", str(self.bin_path)],
            capture_output=True,
            text=True,
            env=env,
            timeout=90,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to compile Apple Vision OCR helper: {proc.stderr[:400]}")
        return self.bin_path

    def ocr_image(self, image_path: Path | str, *, page_width: float, page_height: float) -> tuple[str, list[dict[str, Any]]]:
        """Run Vision OCR on a rendered page PNG and convert normalized bboxes to PDF coordinates."""
        binary = self.ensure_compiled()
        proc = subprocess.run(
            [str(binary), str(image_path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Vision OCR failed: {proc.stderr[:300]}")

        items = json.loads(proc.stdout or "[]")
        blocks: list[dict[str, Any]] = []
        lines: list[str] = []
        for item in items:
            txt = sanitize_pdf_text(str(item.get("text", "")))
            if not txt:
                continue
            lines.append(txt)
            # Vision origin is bottom-left [x, y, w, h] in [0,1]; PyMuPDF origin is top-left [x0, y0, x1, y1]
            nx, ny, nw, nh = item.get("norm_bbox", [0, 0, 0, 0])
            x0 = round(nx * page_width, 2)
            x1 = round((nx + nw) * page_width, 2)
            y1 = round((1.0 - ny) * page_height, 2)
            y0 = round((1.0 - (ny + nh)) * page_height, 2)
            blocks.append({"bbox": [x0, y0, x1, y1], "text": txt, "ocr": True})

        return sanitize_pdf_text("\n".join(lines)), blocks


def run_ocr_on_document(
    session: Session,
    *,
    blob_store: BlobStore,
    document_sha256: str,
    dpi: int = 200,
    only_low_text_pages: bool = True,
    min_chars: int = 50,
    cache_dir: Path | str | None = None,
) -> list[PageOCRResult]:
    """Run native Apple Vision OCR on scanned pages of an ingested PDF and persist clean_text + bboxes."""
    doc_row = session.get(Document, document_sha256)
    if doc_row is None:
        raise ValueError(f"Document {document_sha256} not found.")
    pdf_path = blob_store.resolve(doc_row.blob_relpath)

    pages = session.execute(
        select(DocumentPage)
        .where(DocumentPage.document_sha256 == document_sha256)
        .order_by(DocumentPage.page_number)
    ).scalars().all()

    if not AppleVisionOCR.is_available():
        raise RuntimeError("Native Apple Vision OCR requires macOS with swiftc installed.")

    ocr = AppleVisionOCR(cache_dir=cache_dir)
    results: list[PageOCRResult] = []

    pdf = pymupdf.open(pdf_path)
    try:
        with tempfile.TemporaryDirectory() as tmpd:
            for pg_row in pages:
                if only_low_text_pages and len(pg_row.clean_text.strip()) >= min_chars:
                    continue
                pdf_page = pdf[pg_row.page_number - 1]
                pix = pdf_page.get_pixmap(dpi=dpi)
                img_path = Path(tmpd) / f"page_{pg_row.page_number}.png"
                pix.save(str(img_path))

                clean_text, blocks = ocr.ocr_image(
                    img_path,
                    page_width=float(pdf_page.rect.width),
                    page_height=float(pdf_page.rect.height),
                )
                pg_row.clean_text = clean_text
                pg_row.blocks_json = blocks
                pg_row.ocr_applied = True
                results.append(
                    PageOCRResult(
                        page_number=pg_row.page_number,
                        clean_text=clean_text,
                        blocks=blocks,
                        engine="apple_vision",
                    )
                )
    finally:
        pdf.close()

    if results:
        doc_row.ocr_required = False
        if not doc_row.extracted_title and results[0].blocks:
            doc_row.extracted_title = results[0].blocks[0]["text"][:200]
    session.flush()
    return results

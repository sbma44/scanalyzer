"""
PDF processing: extract text and/or render pages as images.

Strategy
--------
1. Try to extract text with PyMuPDF (fast, free).
2. If the text is too sparse (scanned image PDF), render pages as PNG images
   instead so the LLM can read them visually.
3. Return a PDFContent object that the classifier can consume directly.
"""
from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF

from .config import settings

log = logging.getLogger(__name__)

# Minimum characters of extracted text before we consider a page "text-based"
_MIN_TEXT_CHARS = 100

# Anthropic (and most providers) cap individual images at 5 MB
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_RENDER_DPI = 150


@dataclass
class PDFContent:
    """Holds whichever representation we ended up with."""
    # Extracted text (may be empty if image-based)
    text: str = ""
    # List of base64-encoded PNG data URIs, one per page (populated for image PDFs)
    page_images_b64: list[str] = field(default_factory=list)

    @property
    def is_image_based(self) -> bool:
        return bool(self.page_images_b64)

    @property
    def has_content(self) -> bool:
        return bool(self.text.strip()) or bool(self.page_images_b64)


def extract(pdf_path: str | Path) -> PDFContent:
    """
    Extract content from a PDF file.

    Returns a PDFContent with either text or base64 page images (or both,
    in the case of a partially scanned document).
    """
    path = Path(pdf_path)
    log.debug("Processing PDF: %s", path.name)

    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        raise ValueError(f"Cannot open PDF '{path.name}': {exc}") from exc

    try:
        return _extract_content(doc, path.name)
    finally:
        doc.close()


def _extract_content(doc: fitz.Document, name: str) -> PDFContent:
    total_pages = len(doc)
    all_text_parts: list[str] = []
    scanned_pages: list[int] = []   # page indices that look image-only

    for page_idx in range(total_pages):
        page = doc[page_idx]
        text = page.get_text().strip()
        if len(text) >= _MIN_TEXT_CHARS:
            all_text_parts.append(text)
        else:
            scanned_pages.append(page_idx)
            # Still collect any small amount of text found
            if text:
                all_text_parts.append(text)

    full_text = "\n\n".join(all_text_parts).strip()

    if not scanned_pages:
        # Fully text-based – no images needed
        log.debug("'%s': text-based (%d chars)", name, len(full_text))
        return PDFContent(text=full_text)

    # At least some pages are scanned → render those pages as images
    max_pages = settings.llm_max_image_pages
    pages_to_render = scanned_pages[:max_pages]
    log.debug(
        "'%s': %d scanned page(s), rendering %d as image(s)",
        name,
        len(scanned_pages),
        len(pages_to_render),
    )

    images_b64: list[str] = []
    for page_idx in pages_to_render:
        page = doc[page_idx]
        # Render as JPEG (far smaller than PNG for scanned images).
        # If the result still exceeds the API's 5 MB limit, reduce DPI and retry.
        dpi = _RENDER_DPI
        while True:
            mat = fitz.Matrix(dpi / 72, dpi / 72)
            pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB)
            jpeg_bytes = pix.tobytes("jpeg", jpg_quality=85)
            if len(jpeg_bytes) <= _MAX_IMAGE_BYTES or dpi <= 50:
                break
            dpi = int(dpi * 0.7)
            log.debug("'%s': page %d too large at %d DPI, retrying at %d DPI", name, page_idx, int(dpi / 0.7), dpi)
        b64 = base64.standard_b64encode(jpeg_bytes).decode()
        images_b64.append(b64)

    return PDFContent(text=full_text, page_images_b64=images_b64)


def compute_hash(pdf_path: str | Path) -> str:
    """Return SHA-256 hex digest of the file contents."""
    import hashlib

    h = hashlib.sha256()
    with open(pdf_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

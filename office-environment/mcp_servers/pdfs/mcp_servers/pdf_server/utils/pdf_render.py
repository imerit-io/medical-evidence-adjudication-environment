"""Rendering PDF pages to images with PDFium (via pypdfium2).

PDFium is not thread-safe, so every call into it goes through ``PDFIUM_LOCK``.
Callers hand it plain (already decrypted) bytes: decryption stays in pypdf,
see ``utils.pdf_protection``.
"""

import threading

import pypdfium2 as pdfium
from PIL import Image

PDFIUM_LOCK = threading.Lock()

# 2x of PDF's 72 points per inch: 144 DPI.
RENDER_SCALE = 2


def open_document(pdf_bytes: bytes) -> pdfium.PdfDocument:
    """Open plain PDF bytes for rendering. Caller holds PDFIUM_LOCK.

    The form environment is initialised before any page is loaded, so filled
    form fields are drawn with their values; without it PDFium renders widgets
    blank.
    """
    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        doc.init_forms()
    except Exception:
        pass  # a document without forms still renders
    return doc


def render_page(doc: pdfium.PdfDocument, page_number: int) -> Image.Image:
    """Render one 1-indexed page of an open document. Caller holds PDFIUM_LOCK."""
    page = doc[page_number - 1]
    try:
        bitmap = page.render(scale=RENDER_SCALE)
        try:
            return bitmap.to_pil().copy()
        finally:
            bitmap.close()
    finally:
        page.close()

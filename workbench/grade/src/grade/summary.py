"""The delivered summary file as plain text: docx when attached, else PDF.

Table rows come out as one line, cells joined by " | ", so an Inconsistencies row reads as one row.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.etree import ElementTree as ET

from pypdf import PdfReader

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MIN_CHARS = 1000


def _para(p: ET.Element) -> str:
    parts = []
    for el in p.iter():
        if el.tag == W + "t" and el.text:
            parts.append(el.text)
        elif el.tag in (W + "tab", W + "br", W + "cr"):
            parts.append(" ")
    return "".join(parts)


def _walk(el: ET.Element, out: list[str]) -> None:
    for child in el:
        if child.tag == W + "p":
            out.append(_para(child))
        elif child.tag == W + "tbl":
            for tr in child.iter(W + "tr"):
                cells = [" ".join(_para(p) for p in tc.iter(W + "p")) for tc in tr.findall(W + "tc")]
                out.append(" | ".join(c.strip() for c in cells))
        else:
            _walk(child, out)


def docx_text(raw: bytes) -> str:
    """FRAGILE: relies on the docx XML structure (w:p, w:tbl/w:tr/w:tc)."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    out: list[str] = []
    _walk(root.find(W + "body"), out)
    return normalise("\n".join(out))


def pdf_pages(raw: bytes, layout: bool = True) -> list[str]:
    """Page texts. Layout mode keeps table columns side by side; runs of 3+ spaces become " | ".

    FRAGILE: PDF table text; wrapped cells can interleave.
    """
    pages = []
    for page in PdfReader(io.BytesIO(raw)).pages:
        try:
            text = page.extract_text(extraction_mode="layout") if layout else page.extract_text()
        except Exception:  # noqa: BLE001 - a page whose layout fails falls back to plain text
            text = page.extract_text() or ""
        pages.append(normalise(re.sub(r" {3,}", " | ", text or "")))
    return pages


def pdf_text(raw: bytes) -> str:
    return "\n".join(pdf_pages(raw))


def normalise(text: str) -> str:
    lines = (re.sub(r"[ \t ]+", " ", line).strip(" |") for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def delivered_text(renders: list[dict], read) -> tuple[dict, str, list[str]]:
    """(the render read, its text, warnings). `read(path)` returns a file's bytes or None."""
    warnings = []
    docx = next((r for r in reversed(renders) if r.get("format") == "docx"), None)
    pdf = next((r for r in reversed(renders) if r.get("format") == "pdf"), None)
    chosen = docx or pdf
    raw = read(chosen["file"])
    if raw is None:
        raise FileNotFoundError(f"{chosen['file']} is not in after.tar.gz")
    text = docx_text(raw) if chosen is docx else pdf_text(raw)
    if len(text) < MIN_CHARS:
        warnings.append(f"summary text is only {len(text)} characters")
    if chosen is docx and pdf and (praw := read(pdf["file"])):
        ptext = pdf_text(praw)
        if len(text) < 0.2 * len(ptext):
            warnings.append(f"docx text ({len(text)}) is under 20% of the PDF's ({len(ptext)})")
    return chosen, text, warnings

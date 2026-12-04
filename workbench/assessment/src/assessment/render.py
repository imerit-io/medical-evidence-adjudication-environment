"""The claim summary (04 §6): one layout from the state, two file formats (R9-4).

`layout(state, render_no)` is a pure function of the state and the render
number: a list of blocks (`heading`, `para`, `table`). `docx` and `pdf` turn the
same blocks into bytes, so the two formats carry the same content. Both are
deterministic: no wall clock, only the case's dates and the render's version and
number, so the same state renders byte-identically (04 §6, 08 G-2, R9-5).

Entry text renders as written, citations included; nothing is added to it.
"""

import hashlib
import io
import zipfile
from datetime import datetime

from assessment import rules

FORMATS = {"docx": "docx", "pdf": "pdf"}
NONE = "None documented."
FIXED_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_name(case_id: str, version: int, render_no: int, fmt: str) -> str:
    return f"{case_id}_Claim_Summary_v{version}_r{render_no:02d}.{FORMATS[fmt]}"


# The parts get_summary also returns (04 §5.2) ---------------------------------------

def _entry_key(e: dict):
    return (e.get("position") is None, e.get("position") or 0,
            e.get("date") is not None, e.get("date") or "", e["entry_id"])


def section_entries(state: dict, section: str) -> list[dict]:
    """A section's entries in render order: by position, else undated first, then by date."""
    return sorted((e for e in state["entries"] if e["section"] == section), key=_entry_key)


def _dates(a: str | None, b: str | None) -> str:
    if a and b and b != a:
        return f"{a} to {b}"
    return a or ""


def record_index(state: dict) -> list[dict]:
    """Appendix A's rows: one per index entry, by date then file."""
    rows = []
    for e in sorted(state["index"], key=lambda e: (e.get("date_start") is None,
                                                   e.get("date_start") or "",
                                                   e["file_path"], e["page_from"])):
        notes = []
        if e.get("duplicate_of"):
            notes.append(f"duplicate of {e['duplicate_of']}")
        if e.get("partial"):
            notes.append(f"partial: {e['partial']}")
        if e.get("whose") == "other":
            notes.append("another person's record")
        pages = (f"p. {e['page_from']}" if e["page_from"] == e["page_to"]
                 else f"pp. {e['page_from']}-{e['page_to']}")
        rows.append({
            "entry_id": e["entry_id"], "dates": _dates(e.get("date_start"), e.get("date_end")),
            "document_type": e["document_type"],
            "provider_facility": ", ".join(x for x in (e.get("provider"), e.get("facility")) if x),
            "kind": e["kind"], "file_pages": f"{e['file_path'].rsplit('/', 1)[-1]} {pages}",
            "notes": "; ".join(notes)})
    return rows


def billing_summary(state: dict) -> dict:
    """Appendix B's figures, from Billing Line fields and bill links."""
    linked = {t for link in state["links"] for t in link["billing_line_tag_ids"]}
    lines = [t for t in state["tags"] if t["type"] == "Billing Line"]
    bills = []
    for e in sorted((e for e in state["index"] if e["kind"] == "bill"),
                    key=lambda e: (e.get("date_start") or "", e["file_path"], e["page_from"])):
        mine = [t for t in lines if t.get("entry_id") == e["entry_id"]]
        if not mine:
            continue
        s = {k: round(sum(t["fields"].get(k) or 0 for t in mine), 2)
             for k in ("charge", "payment", "adjustment")}
        unrelated = round(sum(t["fields"].get("charge") or 0 for t in mine
                              if t["tag_id"] in linked), 2)
        bills.append({"entry_id": e["entry_id"],
                      "provider": ", ".join(x for x in (e.get("provider"), e.get("facility"))
                                            if x),
                      "date": _dates(e.get("date_start"), e.get("date_end")),
                      "charges": s["charge"], "payments": s["payment"],
                      "adjustments": s["adjustment"], "unrelated": unrelated,
                      "net": round(s["charge"] - s["payment"] - s["adjustment"] - unrelated, 2)})
    totals = {k: round(sum(b[k] for b in bills), 2)
              for k in ("charges", "payments", "adjustments", "unrelated", "net")}
    return {"bills": bills, "totals": totals if bills else None}


# The layout --------------------------------------------------------------------

def _money(x: float) -> str:
    return f"{x:,.2f}"


def layout(state: dict, render_no: int) -> list[tuple]:
    case = state["case"]
    v = rules.vocab()
    blocks: list[tuple] = [
        ("title", "Claim Summary"),
        ("para", f"Claim: {case['case_id']}"),
        ("para", f"Claimant: {(case.get('claimant') or {}).get('name', '')}"),
        ("para", f"Date of loss: {case.get('date_of_loss') or ''}"),
        ("para", "Prepared by: reviewer"),
        ("para", f"Version {case['version']}, render {render_no:02d}"),
    ]
    for section in v["section_order"]:
        blocks.append(("heading", 1, section))
        entries = section_entries(state, section)
        if section == "Inconsistencies":
            if entries:
                blocks.append(("table", ["Statement A", "Statement B", "Nature", "Class",
                                         "Recommendation"],
                               [[e["row"]["statement_a"], e["row"]["statement_b"],
                                 e["row"]["nature"], e["row"]["class"].replace("_", " "),
                                 e["row"]["recommendation"]] for e in entries]))
            else:
                blocks.append(("para", NONE))
        elif section == "Claim Chronology":
            if entries:
                chron = sorted(entries, key=lambda e: (e.get("date") is not None,
                                                       e.get("date") or "",
                                                       e.get("position") or 0, e["entry_id"]))
                blocks.append(("table", ["Date", "Event"],
                               [[e.get("date_label") or _dates(e.get("date"), e.get("date_end")),
                                 e["text"]] for e in chron]))
            else:
                blocks.append(("para", NONE))
        elif v["sections"][section]:
            if not entries:
                blocks.append(("para", NONE))
            for sub in v["sections"][section]:
                mine = [e for e in entries if e.get("subsection") == sub]
                if mine:
                    blocks.append(("heading", 2, sub))
                    blocks += [("para", e["text"]) for e in mine]
        else:
            blocks += [("para", e["text"]) for e in entries] or [("para", NONE)]

    blocks.append(("heading", 1, "Appendix A: Record Index"))
    rows = record_index(state)
    if rows:
        blocks.append(("table", ["Dates", "Document type", "Provider and facility", "Kind",
                                 "File and pages", "Notes"],
                       [[r["dates"], r["document_type"], r["provider_facility"],
                         r["kind"].replace("_", " "), r["file_pages"], r["notes"]]
                        for r in rows]))
    else:
        blocks.append(("para", NONE))

    blocks.append(("heading", 1, "Appendix B: Billing Summary"))
    bs = billing_summary(state)
    if bs["bills"]:
        body = [[b["provider"], b["date"], _money(b["charges"]), _money(b["payments"]),
                 _money(b["adjustments"]), _money(b["unrelated"]), _money(b["net"])]
                for b in bs["bills"]]
        t = bs["totals"]
        body.append(["Totals", "", _money(t["charges"]), _money(t["payments"]),
                     _money(t["adjustments"]), _money(t["unrelated"]), _money(t["net"])])
        blocks.append(("table", ["Provider", "Date", "Charges", "Payments", "Adjustments",
                                 "Unrelated", "Net"], body))
    else:
        blocks.append(("para", NONE))
    return blocks


# The formats --------------------------------------------------------------------

def _fixed_time(case: dict) -> datetime:
    try:
        return datetime.fromisoformat(case.get("date_of_loss") or "2000-01-01")
    except ValueError:
        return datetime(2000, 1, 1)


def to_docx(blocks: list[tuple], case: dict) -> bytes:
    from docx import Document

    doc = Document()
    for b in blocks:
        if b[0] == "title":
            doc.add_heading(b[1], level=0)
        elif b[0] == "heading":
            doc.add_heading(b[2], level=b[1])
        elif b[0] == "para":
            doc.add_paragraph(b[1])
        elif b[0] == "table":
            headers, rows = b[1], b[2]
            table = doc.add_table(rows=1 + len(rows), cols=len(headers))
            table.style = "Table Grid"
            for j, h in enumerate(headers):
                table.cell(0, j).text = h
            for i, row in enumerate(rows, 1):
                for j, value in enumerate(row):
                    table.cell(i, j).text = str(value)
    cp = doc.core_properties
    when = _fixed_time(case)
    cp.author = cp.last_modified_by = "reviewer"
    cp.title = f"Claim Summary {case['case_id']}"
    cp.created = cp.modified = when
    cp.last_printed = when
    cp.revision = 1
    raw = io.BytesIO()
    doc.save(raw)
    return _normalise_zip(raw.getvalue())


def _normalise_zip(data: bytes) -> bytes:
    """The same parts in the same order, with fixed times and modes."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            z = zipfile.ZipInfo(info.filename, date_time=FIXED_ZIP_TIME)
            z.compress_type = zipfile.ZIP_DEFLATED
            z.external_attr = 0o644 << 16
            z.create_system = 3
            dst.writestr(z, src.read(info.filename))
    return out.getvalue()


def to_pdf(blocks: list[tuple], case: dict) -> tuple[bytes, int]:
    from xml.sax.saxutils import escape

    from pypdf import PdfReader
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    cell = styles["BodyText"].clone("cell", fontSize=8, leading=10)
    story = []
    for b in blocks:
        if b[0] == "title":
            story.append(Paragraph(escape(b[1]), styles["Title"]))
        elif b[0] == "heading":
            story.append(Paragraph(escape(b[2]), styles["Heading1" if b[1] == 1 else "Heading2"]))
        elif b[0] == "para":
            story.append(Paragraph(escape(b[1]), styles["BodyText"]))
        elif b[0] == "table":
            data = [[Paragraph(f"<b>{escape(h)}</b>", cell) for h in b[1]]]
            data += [[Paragraph(escape(str(v)), cell) for v in row] for row in b[2]]
            width = (letter[0] - 2 * inch) / len(b[1])
            t = Table(data, colWidths=[width] * len(b[1]), repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            story += [t, Spacer(1, 6)]
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=letter, invariant=1, author="reviewer",
                            title=f"Claim Summary {case['case_id']}", creator="assessment",
                            subject="", keywords="")
    doc.build(story)
    data = out.getvalue()
    return data, len(PdfReader(io.BytesIO(data)).pages)


def render(state: dict, render_no: int, fmt: str) -> tuple[bytes, int | None]:
    """The file's bytes and its page count (None for a docx, which has none until laid out)."""
    blocks = layout(state, render_no)
    if fmt == "pdf":
        return to_pdf(blocks, state["case"])
    return to_docx(blocks, state["case"]), None

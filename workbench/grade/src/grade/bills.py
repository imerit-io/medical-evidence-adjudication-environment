"""Bills B-1..B-3. Sums in Decimal; B-1/B-2 judged on the bill's page text; B-3 by date."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from .inputs import base_name, parse_date
from .judge import Job, Judges, combine
from .prompts import Prompts
from .summary import pdf_pages

KINDS = ("charge", "payment", "adjustment")


def amount(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return None


class Pages:
    """Page text of the case's original PDFs (G-1 check 2 proved them unchanged).

    FRAGILE: bills with a poor or missing text layer give the judge little to read.
    """

    def __init__(self, read, case_id: str):
        self.read, self.case_id, self.cache = read, case_id, {}

    def text(self, file: str, page: int) -> str:
        if file not in self.cache:
            raw = self.read(f"/claims/{self.case_id}/{file}")
            try:
                self.cache[file] = pdf_pages(raw) if raw else []
            except Exception:  # noqa: BLE001 - an unreadable PDF has no text
                self.cache[file] = []
        pages = self.cache[file]
        return pages[page - 1] if 1 <= page <= len(pages) else ""


def line_text(f: dict) -> str:
    parts = []
    if f.get("service_date"):
        parts.append(f"service date {f['service_date']}")
    if f.get("code"):
        parts.append(f"code {f['code']}")
    for k in KINDS:
        if f.get(k) is not None:
            parts.append(f"{k} ${amount(f[k]):,}" if amount(f[k]) is not None else f"{k} {f[k]}")
    return ", ".join(parts) or "(no values)"


def build(gold: list[dict], tags: list[dict], case: dict) -> list[dict]:
    loss = parse_date((case or {}).get("date_of_loss"))
    lines = [t for t in tags if t.get("type") == "Billing Line" and isinstance(t.get("anchor"), dict)]
    out = []
    for p in gold:
        if p.get("kind") != "bill" or not p.get("file") or p.get("not_produced"):
            continue
        mine = [t for t in lines if base_name(t["anchor"].get("file_path")) == p["file"]
                and p["page_from"] <= int(t["anchor"].get("page") or 0) <= p["page_to"]]
        sums = {}
        for k in KINDS:
            vals = [amount((t.get("fields") or {}).get(k)) for t in mine
                    if (t.get("fields") or {}).get(k) is not None]
            if vals or k == "charge":
                sums[k] = sum((v for v in vals if v is not None), Decimal("0.00"))
        bill_date = parse_date(p.get("date"))
        b3 = "n/a" if not (loss and bill_date and bill_date < loss) else ("fail" if mine else "pass")
        out.append({"part_id": p["part_id"], "file": p["file"], "pages": [p["page_from"], p["page_to"]],
                    "date": p.get("date"), "organization": p.get("organization"), "lines": len(mine),
                    "_tags": mine, "B-2_sums": {k: f"{v:.2f}" for k, v in sums.items()}, "B-3": b3})
    return out


def jobs(bills: list[dict], pages: Pages, prompts: Prompts) -> list[Job]:
    out = []
    for b in bills:
        by_page: dict[int, list[dict]] = {}
        for t in b["_tags"]:
            by_page.setdefault(int(t["anchor"]["page"]), []).append(t)
        for page, tags in sorted(by_page.items()):
            qs = [[prompts.question("b1", f"b1:{t['tag_id']}", line=line_text(t.get("fields") or {}))]
                  for t in tags]
            out.append(Job("b1", prompts.version("b1"),
                           prompts.input("b1", page_text=pages.text(b["file"], page)), qs))
        bill_text = "\n\n".join(f"=== PAGE {n} ===\n{pages.text(b['file'], n)}"
                                for n in range(b["pages"][0], b["pages"][1] + 1))
        qs = [[prompts.question("b2", f"b2:{b['part_id']}:{k}", kind=k, sum=f"{Decimal(v):,}")]
              for k, v in b["B-2_sums"].items()]
        out.append(Job("b2", prompts.version("b2"), prompts.input("b2", bill_text=bill_text), qs))
    return out


def finish(bills: list[dict], judges: Judges, prompts: Prompts) -> list[dict]:
    js = list(judges.s.judges)
    for b in bills:
        tags = b.pop("_tags")
        passed, failures = 0, []
        for t in tags:
            name = f"b1:{t['tag_id']}"
            r = combine([prompts.result("b1", judges.label(j, name, "b1")) for j in js])
            if r == "pass":
                passed += 1
            else:
                failures.append({"tag_id": t["tag_id"], "page": t["anchor"].get("page"), "result": r,
                                 **{j: judges.evidence(j, name) for j in js}})
        b["B-1"] = f"{passed}/{len(tags)}"
        b["B-1_failures"] = failures
        kinds = {}
        for k in b["B-2_sums"]:
            name = f"b2:{b['part_id']}:{k}"
            kinds[k] = combine([prompts.result("b2", judges.label(j, name, "b2")) for j in js])
        b["B-2_evidence"] = {j: {k: judges.evidence(j, f"b2:{b['part_id']}:{k}") for k in b["B-2_sums"]}
                             for j in js}
        vals = set(kinds.values())
        b["B-2"] = ("n/a" if vals == {"n/a"} else "fail" if "fail" in vals
                    else "pass" if vals <= {"pass", "n/a"} else "uncertain")
    return bills

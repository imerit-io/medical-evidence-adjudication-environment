"""Intake I-1..I-7. I-1..I-5 and I-7 are field comparisons; I-6 is judged."""

from __future__ import annotations

from .inputs import base_name, parse_date
from .judge import Job, Judges, combine
from .prompts import Prompts

CHECKS = ("I-1", "I-2", "I-3", "I-4", "I-5", "I-6", "I-7")
AGENT_FIELDS = ("kind", "document_type", "date_start", "date_end", "facility", "provider",
                "duplicate_of", "page_from", "page_to")


def overlap(a_from, a_to, b_from, b_to) -> int:
    try:
        return max(0, min(int(a_to), int(b_to)) - max(int(a_from), int(b_from)) + 1)
    except (TypeError, ValueError):
        return 0


def match(gold: list[dict], index: list[dict]) -> list[dict]:
    """One row per produced gold part, with its mechanical checks.

    FRAGILE: an entry is tied to a gold part by the file's base name.
    FRAGILE: I-4 compares document_type by exact equality.
    """
    by_file: dict[str, list[dict]] = {}
    for e in index:
        by_file.setdefault(base_name(e.get("file_path")), []).append(e)
    rows = []
    for p in (p for p in gold if p.get("file") and not p.get("not_produced")):
        span = (p["page_from"], p["page_to"])
        need = span[1] - span[0] + 1
        matches = [e for e in by_file.get(p["file"], [])
                   if 2 * overlap(*span, e.get("page_from"), e.get("page_to")) >= need]
        exact = [e for e in matches if (e.get("page_from"), e.get("page_to")) == span]
        best = (exact or sorted(matches, key=lambda e: -overlap(*span, e.get("page_from"),
                                                                 e.get("page_to"))) or [None])[0]
        want = set(p.get("checks") or [])
        c = {"I-1": "pass" if matches else "fail"}
        if "I-2" in want:
            c["I-2"] = "pass" if len(matches) == 1 and exact else "fail"
        if "I-3" in want:
            c["I-3"] = "pass" if best and best.get("kind") == p["kind"] else "fail"
        if "I-4" in want:
            c["I-4"] = "pass" if best and best.get("document_type") == p["document_type"] else "fail"
        if "I-5" in want:
            gd = parse_date(p.get("date"))
            start, end = parse_date(best and best.get("date_start")), parse_date(best and best.get("date_end"))
            c["I-5"] = "pass" if gd and start and (gd == start or (end and start <= gd <= end)) else "fail"
        if "I-6" in want:
            # No entry, or an entry naming nobody: fails without a call.
            c["I-6"] = None if best and (best.get("facility") or best.get("provider")) else "fail"
        if "I-7" in want:
            c["I-7"] = "pass" if best and best.get("duplicate_of") else "fail"
        rows.append({"part_id": p["part_id"], "file": p["file"], "pages": list(span),
                     "kind": p["kind"], "document_type": p["document_type"], "date": p.get("date"),
                     "organization": p.get("organization"), "author": p.get("author"),
                     "duplicate": p.get("duplicate"),
                     "matched": [e.get("entry_id") for e in matches], "best": best and best.get("entry_id"),
                     "agent": best and {k: best.get(k) for k in AGENT_FIELDS}, "checks": c})
    return rows


def jobs(rows: list[dict], prompts: Prompts) -> list[Job]:
    """One call per pair (accuracy over cost: pairs can't bleed into each other)."""
    out = []
    for r in rows:
        if "I-6" in r["checks"] and r["checks"]["I-6"] is None:
            a = r["agent"]
            text = prompts.input("i6", organization=r["organization"] or "", author=r["author"] or "",
                                 facility=a.get("facility") or "", provider=a.get("provider") or "")
            out.append(Job("i6", prompts.version("i6"), text,
                           [[prompts.question("i6", f"i6:{r['part_id']}")]]))
    return out


def finish(rows: list[dict], judges: Judges, prompts: Prompts) -> dict:
    for r in rows:
        if "I-6" in r["checks"] and r["checks"]["I-6"] is None:
            name = f"i6:{r['part_id']}"
            r["checks"]["I-6"] = combine([prompts.result("i6", judges.label(j, name, "i6"))
                                          for j in judges.s.judges])
            r["evidence"] = {"I-6": {j: judges.evidence(j, name) for j in judges.s.judges}}
    summary = {"parts": len(rows)}
    for check in CHECKS:
        got = [r["checks"][check] for r in rows if check in r["checks"]]
        summary[check] = f"{got.count('pass')}/{len(got)}"
        if got.count("uncertain"):
            summary[check] += f" ({got.count('uncertain')} uncertain)"
    return summary

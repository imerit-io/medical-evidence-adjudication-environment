"""S-1, wrong section and S-3, judged on the delivered summary's text."""

from __future__ import annotations

from .judge import Job, Judges, combine
from .prompts import Prompts

CHRONOLOGY = "Claim Chronology"


def fact(u: dict, prompts: Prompts) -> str:
    head = f"Section: {u['section']}" + (f": {u['subsection']}" if u.get("subsection") else "")
    lines = [head]
    if u.get("context"):
        lines.append("Context: " + " > ".join(u["context"]))
    inc = u.get("inconsistency")
    if inc:
        lines.append(f"Fact: Statement A: {inc.get('statement_a')} / Statement B: {inc.get('statement_b')}")
    else:
        lines.append(f"Fact: {u['text']}")
    note = prompts.note(u["section"], u.get("subsection"))
    if note:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def target_date(u: dict) -> str | None:
    if not u.get("date"):
        return None
    return f"{u['date']} to {u['date_end']}" if u.get("date_end") else u["date"]


def dated(u: dict) -> bool:
    return u["section"] == CHRONOLOGY and bool(u.get("date"))


def job(units: list[dict], summary: str, headings: list[str], prompts: Prompts) -> Job:
    """One job over the shared summary input; a unit's questions stay in one batch."""
    groups = []
    for u in units:
        if u.get("verdict"):
            continue
        f, uid = fact(u, prompts), u["unit_id"]
        g = [prompts.question("s1", f"s1:{uid}", fact=f),
             prompts.question("sec", f"sec:{uid}", headings=headings, fact=f)]
        if dated(u):
            g.append(prompts.question("s3", f"s3:{uid}", fact=f, date=target_date(u)))
        groups.append(g)
    version = "+".join(prompts.version(c) for c in ("s1", "sec", "s3"))
    return Job("summary", version, prompts.summary_input(summary), groups)


def finish(units: list[dict], judges: Judges, prompts: Prompts) -> tuple[list[dict], list[dict]]:
    """(unit rows, inconsistencies). Rows are one per scored unit."""
    js, ns = list(judges.s.judges), prompts.not_stated()
    rows, inconsistent = [], []
    for u in units:
        uid = u["unit_id"]
        row = {"unit_id": uid, "section": u["section"], "subsection": u.get("subsection"),
               "text": u["text"], "verdict_unit": bool(u.get("verdict"))}
        if u.get("verdict"):
            row["checks"] = {"S-1": "pending", "S-2": "pending"}  # judgment units: Release 2
            rows.append(row)
            continue
        s1, sec, s3 = {}, {}, {}
        for j in js:
            s1[j] = judges.label(j, f"s1:{uid}", "s1")
            sec[j] = judges.label(j, f"sec:{uid}", "sec")
            s3[j] = judges.label(j, f"s3:{uid}", "s3") if dated(u) else None
            # A judge that says conveyed but then not stated / event not stated contradicts itself.
            if prompts.result("s1", s1[j]) == "pass" and (
                    sec[j] == ns or (dated(u) and prompts.result("s3", s3[j]) == "n/a")):
                    inconsistent.append({"judge": j, "unit_id": uid, "s1": s1[j], "section": sec[j],
                                         "s3": s3[j]})
                    s1[j] = None
        r1 = combine([prompts.result("s1", s1[j]) for j in js])
        checks = {"S-1": r1, "S-2": "pending"}
        fails = [s1[j] for j in js if prompts.result("s1", s1[j]) == "fail"]
        if r1 == "fail":
            row["failure"] = fails
        if r1 == "pass":
            # True only when every judge named a heading and none named the unit's own; a missing
            # heading (refusal, error, under the minimum confidence) leaves it uncertain (None).
            if any(sec[j] == u["section"] for j in js):
                row["wrong_section"] = False
            elif all(sec[j] not in (None, ns) for j in js):
                row["wrong_section"] = True
            else:
                row["wrong_section"] = None
        if dated(u):
            checks["S-3"] = combine([prompts.result("s3", s3[j]) for j in js]) if r1 == "pass" else "n/a"
            if checks["S-3"] == "n/a" and r1 == "pass":
                checks["S-3"] = "uncertain"
        row["checks"] = checks
        row["evidence"] = {j: {k: judges.evidence(j, f"{k}:{uid}")
                               for k in (("s1", "sec", "s3") if dated(u) else ("s1", "sec"))}
                           for j in js}
        rows.append(row)
    return rows, inconsistent

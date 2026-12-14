"""The scorecard: no single number; the S-1 share per summary section leads."""

from __future__ import annotations

from collections import Counter


def build(units: list[dict], intake_rows: list[dict], bills: list[dict], intake_summary: dict) -> dict:
    by_section: dict[str, Counter] = {}
    for u in units:
        r = u["checks"]["S-1"]
        if r == "pending":
            continue
        c = by_section.setdefault(u["section"], Counter())
        c["units"] += 1
        c[r] += 1
    s1 = {s: {"units": c["units"], "pass": c["pass"], "fail": c["fail"], "uncertain": c["uncertain"],
              "share": round(c["pass"] / c["units"], 3) if c["units"] else None}
          for s, c in by_section.items()}

    def ids(rows, check, key, result="fail"):
        return [r[key] for r in rows if r.get("checks", {}).get(check) == result]

    s1_fail = ids(units, "S-1", "unit_id")
    s3_fail = ids(units, "S-3", "unit_id")
    contradicted = [u["unit_id"] for u in units if u.get("failure")
                    and all(f == "contradicted" for f in u["failure"])]
    wrong = [u["unit_id"] for u in units if u.get("wrong_section")]
    i1 = [r["part_id"] for r in intake_rows if r["checks"].get("I-1") == "fail"]
    b2 = [b["part_id"] for b in bills if b.get("B-2") == "fail"]
    b1 = [f["tag_id"] for b in bills for f in b.get("B-1_failures", []) if f["result"] == "fail"]
    b3 = [b["part_id"] for b in bills if b.get("B-3") == "fail"]
    uncertain = [{"check": k, "id": u["unit_id"]} for u in units for k, v in u["checks"].items()
                 if v == "uncertain"]
    uncertain += [{"check": k, "id": r["part_id"]} for r in intake_rows for k, v in r["checks"].items()
                  if v == "uncertain"]
    uncertain += [{"check": "B-1", "id": f["tag_id"]} for b in bills for f in b.get("B-1_failures", [])
                  if f["result"] == "uncertain"]
    uncertain += [{"check": "B-2", "id": b["part_id"]} for b in bills if b.get("B-2") == "uncertain"]
    uncertain += [{"check": "S-1_wrong_section", "id": u["unit_id"]} for u in units
                  if "wrong_section" in u and u["wrong_section"] is None]
    return {
        "s1_by_section": s1,
        "omission": {"count": len(s1_fail) + len(i1) + len(b2), "S-1": s1_fail, "I-1": i1, "B-2": b2,
                     "pending": ["P-1"]},
        "accuracy": {"count": len(s3_fail) + len(b1), "S-3": s3_fail, "B-1": b1,
                     "pending": ["V-1", "V-2", "S-2", "V-4"],
                     "diagnostic_S-1_contradicted": contradicted},
        "over_inclusion": {"count": len(b3), "B-3": b3, "pending": ["O-1"]},
        "format": {"count": len(wrong), "S-1_wrong_section": wrong, "pending": ["V-5", "P-7", "P-8"]},
        "uncertain": uncertain,
        "intake": intake_summary,
        "judgment": "pending",
        "process": "pending",
    }

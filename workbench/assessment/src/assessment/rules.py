"""The structural rules (04 §4), read from the taxonomy, never from the content.

Each check raises `AppError` naming the rule it applies. Nothing here judges the
work: whether a section is empty, bills reconcile or a tag duplicates another is
the agent's job and evaluation's (04 §4, last paragraph).
"""

from datetime import date
from functools import cache
from pathlib import PurePosixPath

import taxonomy

from assessment.store import AppError, fs_root


@cache
def vocab() -> dict:
    t = taxonomy.load()
    return {
        "kinds": {k["id"] for k in t["kinds"]},
        "doc_kind": {d["name"]: d["kind"] for d in t["document_types"]},
        "types": {x["name"]: x for x in t["tag_types"]},
        "sections": {s["name"]: s["subsections"] for s in t["sections"]},
        "section_order": [s["name"] for s in t["sections"]],
        "indicators": {i["id"] for i in t["indicators"]},
        "delete_reasons": set(t["delete_reasons"]),
    }


def iso(value, what: str) -> str | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise AppError(f"{what}: {value!r} is not a date (YYYY-MM-DD)") from None


def delete_reason(reason: str) -> str:
    if reason not in vocab()["delete_reasons"]:
        raise AppError(f"reason {reason!r} is not one of {sorted(vocab()['delete_reasons'])}")
    return reason


# Rule 1: index entries --------------------------------------------------------

def claim_file(case_id: str, file_path: str) -> str:
    """A PDF at the top of the claim folder, as `/claims/<id>/<name>.pdf`."""
    p = "/" + (file_path or "").strip().lstrip("/")
    if p.startswith("/filesystem/"):
        p = p[len("/filesystem"):]
    pure = PurePosixPath(p)
    if pure.parent != PurePosixPath(f"/claims/{case_id}") or pure.suffix.lower() != ".pdf":
        raise AppError(f"rule 1: {file_path} is not a PDF at the top of /claims/{case_id}/")
    if not (fs_root() / pure.relative_to("/")).is_file():
        raise AppError(f"rule 1: no file {p}")
    return str(pure)


@cache
def _pages(path: str, mtime: float) -> int:
    from pypdf import PdfReader

    return len(PdfReader(path).pages)


def page_count(file_path: str) -> int:
    real = fs_root() / file_path.lstrip("/")
    try:
        return _pages(str(real), real.stat().st_mtime)
    except Exception as exc:  # noqa: BLE001 - an unreadable PDF is the caller's error
        raise AppError(f"rule 1: can't read the pages of {file_path}: {exc}") from None


def index_entry(case_id: str, item: dict, others: list[dict]) -> dict:
    """Validate one index entry against rule 1; `others` are the file's other entries."""
    v = vocab()
    e = dict(item)
    e["file_path"] = claim_file(case_id, e["file_path"])
    if e["kind"] not in v["kinds"]:
        raise AppError(f"rule 1: kind {e['kind']!r} is not one of {sorted(v['kinds'])}")
    if v["doc_kind"].get(e["document_type"]) != e["kind"]:
        kind = v["doc_kind"].get(e["document_type"])
        raise AppError(f"rule 1: document_type {e['document_type']!r} " + (
            "is not in the taxonomy" if kind is None else f"belongs to {kind}, not {e['kind']}"))
    pages = page_count(e["file_path"])
    if not 1 <= e["page_from"] <= e["page_to"] <= pages:
        raise AppError(f"rule 1: pages {e['page_from']}-{e['page_to']} are not within "
                       f"1-{pages} of {e['file_path']}")
    for o in others:
        if o["file_path"] == e["file_path"] and not (
                e["page_to"] < o["page_from"] or e["page_from"] > o["page_to"]):
            raise AppError(f"rule 1: pages {e['page_from']}-{e['page_to']} overlap "
                           f"{o['entry_id']} ({o['page_from']}-{o['page_to']})")
    e["date_start"] = iso(e.get("date_start"), "date_start")
    e["date_end"] = iso(e.get("date_end"), "date_end")
    if e["date_end"] and not e["date_start"]:
        raise AppError("rule 1: date_end without date_start")
    if e["date_end"] and e["date_end"] < e["date_start"]:
        raise AppError("rule 1: date_end is before date_start")
    if e.get("whose") not in ("claimant", "other"):
        raise AppError("rule 1: whose must be claimant or other")
    return e


# Rules 2 and 3: tags ----------------------------------------------------------

def covering_entry(case_id: str, anchor: dict, index: list[dict]) -> tuple[dict, dict]:
    """Rule 2: the index entry the anchor's page falls in, and the clean anchor."""
    a = {k: v for k, v in anchor.items() if v is not None}
    a["file_path"] = claim_file(case_id, a.get("file_path", ""))
    page = a.get("page")
    for e in index:
        if e["file_path"] == a["file_path"] and e["page_from"] <= page <= e["page_to"]:
            return e, a
    raise AppError(f"rule 2: page {page} of {a['file_path']} is in no index entry: "
                   "index it before tagging")


def stamp(entry: dict) -> dict:
    return {"entry_id": entry["entry_id"], "document_type": entry["document_type"],
            "provider": entry.get("provider"), "entry_date": entry.get("date_start")}


def fits(type_name: str, entry: dict) -> None:
    """Rule 3: the tag type may sit on the entry's kind, and not on another person's record."""
    t = vocab()["types"][type_name]
    if entry["kind"] not in t["allowed_kinds"]:
        raise AppError(f"rule 3: {type_name} isn't allowed on a {entry['kind']} "
                       f"({entry['entry_id']}); allowed on {', '.join(t['allowed_kinds'])}")
    if entry["whose"] == "other":
        raise AppError(f"rule 3: {entry['entry_id']} is another person's record (whose: other)")


def type_and_subtype(type_name: str, subtype: str | None) -> dict:
    t = vocab()["types"].get(type_name)
    if t is None:
        raise AppError(f"rule 3: tag type {type_name!r} is not in the taxonomy")
    names = [s["name"] for s in t["subtypes"]]
    if names and subtype not in names:
        raise AppError(f"rule 3: subtype {subtype!r} is not a subtype of {type_name}")
    return t


def _applies(f: dict, subtype: str | None) -> bool:
    return f["subtypes"] is None or subtype in f["subtypes"]


def _required(f: dict, subtype: str | None) -> bool:
    r = f["required"]
    if isinstance(r, dict):
        if "except_subtypes" in r:
            return subtype not in r["except_subtypes"]
        return subtype in r.get("subtypes", [])
    return bool(r)


def _value(f: dict, value, type_name: str):
    name, kind = f"{type_name}.{f['name']}", f["type"]
    if kind == "date":
        return iso(value, name)
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise AppError(f"rule 3: {name} must be a number")
        return value
    if kind == "string":
        if not isinstance(value, str) or not value.strip():
            raise AppError(f"rule 3: {name} must be a non-empty string")
        return value
    if kind == "string[]":
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise AppError(f"rule 3: {name} must be a list of strings")
        if len(value) < f.get("min_items", 0):
            raise AppError(f"rule 3: {name} needs at least {f['min_items']}")
        return value
    if kind == "enum":
        if value not in f["values"]:
            raise AppError(f"rule 3: {name} must be one of {f['values']}")
        return value
    if kind == "indicator":
        if value not in vocab()["indicators"]:
            raise AppError(f"rule 4: indicator {value!r} is not one of "
                           f"{sorted(vocab()['indicators'])}")
        return value
    raise AppError(f"{name}: unknown field type {kind}")


def fields(type_name: str, subtype: str | None, given: dict | None, *,
           allow_server: bool = False) -> dict:
    """Rule 3: the type's fields, required ones present, each of its type."""
    t = vocab()["types"][type_name]
    given = dict(given or {})
    known = {f["name"]: f for f in t["fields"]}
    out = {}
    for name in sorted(given):
        f = known.get(name)
        if f is None or (f["set_by"] == "server" and not allow_server):
            raise AppError(f"rule 3: {type_name} has no field {name!r}"
                           + (f"; its fields: {', '.join(known)}" if known else ""))
        if not _applies(f, subtype):
            raise AppError(f"rule 3: {name} doesn't apply to {type_name} ({subtype})")
        if given[name] is not None:
            out[name] = _value(f, given[name], type_name)
    for f in t["fields"]:
        if (f["set_by"] == "agent" and _applies(f, subtype) and _required(f, subtype)
                and f["name"] not in out):
            raise AppError(f"rule 3: {type_name} ({subtype}) needs {f['name']}")
    return out


def tag_date(type_name: str, value) -> str | None:
    d = iso(value, "date")
    if d is None and vocab()["types"][type_name]["date_required"]:
        raise AppError(f"rule 3: {type_name} needs its date")
    return d


# Rule 7: referential integrity -----------------------------------------------

def citations(state: dict, tag_id: str) -> list[str]:
    """What cites a tag: summary entries, bill links and Red Flag Notes."""
    out = []
    for e in state["entries"]:
        if tag_id in e["tag_ids"]:
            out.append(e["entry_id"])
    for link in state["links"]:
        if tag_id == link["unrelated_tag_id"] or tag_id in link["billing_line_tag_ids"]:
            out.append(link["link_id"])
    for t in state["tags"]:
        if t["type"] == "Red Flag Note" and tag_id in t["fields"].get("supporting_tag_ids", []):
            out.append(t["tag_id"])
    return out

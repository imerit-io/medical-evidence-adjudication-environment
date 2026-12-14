"""The review app's operations (04 §5, §9), one function per tool.

Each takes plain values (the server validates their shape first), runs under one
`Transaction`, and returns a dict: the result, or `{"error": ...}` when the call
breaks a rule (04 §4). Mutating calls add `state_update` (04 §5.1). Nothing here
comments on the work; a refusal names the rule, never a suggestion (R6-3).
"""

from collections.abc import Callable

from assessment import render, rules
from assessment.events import differences, replay, seed_case
from assessment.store import AppError, Transaction, case_dir, fs_root, now, read_events, read_state

ACTOR = {"value": "agent"}  # "coordinator" in the admin process (04 §7)


def call(tool: str, case_id: str | None, fn: Callable, *, mutates: bool = True) -> dict:
    """Run `fn(tx)` in a transaction and shape its result or its refusal."""
    try:
        with Transaction(case_id, actor=ACTOR["value"], tool=tool) as tx:
            result = fn(tx)
            if mutates:
                result["state_update"] = tx.state_update
            return result
    except AppError as exc:
        return {"error": str(exc)}


def item_errors(fn: Callable, items: list[dict]) -> list[dict]:
    """Partial success (04 §5.7): each item's id or its error, in input order."""
    out = []
    for i, item in enumerate(items):
        try:
            out.append({"index": i, **fn(item)})
        except AppError as exc:
            out.append({"index": i, "error": str(exc)})
    return out


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


# Read tools (04 §5.2) ------------------------------------------------------------

def get_taxonomy() -> dict:
    import taxonomy

    t = taxonomy.load()
    return {k: t[k] for k in ("schema_version", "kinds", "document_types", "tag_types",
                              "sections", "indicators", "delete_reasons")}


def list_index(case_id: str, kind: str | None = None, file_path: str | None = None) -> dict:
    def run(tx):
        fp = rules.claim_file(case_id, file_path) if file_path else None
        rows = [e for e in tx.state["index"]
                if (kind is None or e["kind"] == kind) and (fp is None or e["file_path"] == fp)]
        rows.sort(key=lambda e: (e["file_path"], e["page_from"]))
        return {"entries": rows, "total": len(rows)}
    return call("list_index", case_id, run, mutates=False)


def list_tags(case_id: str, type: str | None = None, subtype: str | None = None,
              entry_id: str | None = None, file_path: str | None = None,
              cited: bool | None = None, date_from: str | None = None,
              date_to: str | None = None, limit: int = 50, cursor: str | None = None) -> dict:
    def run(tx):
        fp = rules.claim_file(case_id, file_path) if file_path else None
        lo, hi = rules.iso(date_from, "date_from"), rules.iso(date_to, "date_to")
        rows = []
        for t in tx.state["tags"]:
            when = t.get("date") or t.get("entry_date")
            if ((type and t["type"] != type) or (subtype and t["subtype"] != subtype)
                    or (entry_id and t.get("entry_id") != entry_id)
                    or (fp and (t.get("anchor") or {}).get("file_path") != fp)
                    or (cited is not None and bool(rules.citations(tx.state, t["tag_id"])) != cited)
                    or (lo and (not when or when < lo)) or (hi and (not when or when > hi))):
                continue
            rows.append(t)
        try:
            start = int(cursor) if cursor else 0
        except ValueError:
            raise AppError(f"cursor {cursor!r} is not one this tool returned") from None
        size = max(1, min(limit, 200))
        page = rows[start:start + size]
        nxt = str(start + size) if start + size < len(rows) else None
        return {"tags": page, "total": len(rows), "next_cursor": nxt}
    return call("list_tags", case_id, run, mutates=False)


def get_summary(case_id: str, sections: list[str] | None = None,
                parts: list[str] | None = None) -> dict:
    def run(tx):
        order = rules.vocab()["section_order"]
        for s in sections or []:
            if s not in order:
                raise AppError(f"section {s!r} is not one of the summary's sections")
        wanted = set(parts or ("entries", "record_index", "billing_summary"))
        if bad := wanted - {"entries", "record_index", "billing_summary"}:
            raise AppError(f"parts: unknown {sorted(bad)}")
        out = {}
        if "entries" in wanted:
            out["sections"] = [
                {"section": s, "entries": render.section_entries(tx.state, s)}
                for s in order if not sections or s in sections]
        if "record_index" in wanted:
            out["record_index"] = render.record_index(tx.state)
        if "billing_summary" in wanted:
            out["billing_summary"] = render.billing_summary(tx.state)
        return out
    return call("get_summary", case_id, run, mutates=False)


# Index tools (04 §5.3) ------------------------------------------------------------

INDEX_FIELDS = ("file_path", "page_from", "page_to", "kind", "document_type", "provider",
                "facility", "date_start", "date_end", "whose", "duplicate_of", "partial", "note")


def _check_duplicate(tx, e: dict) -> None:
    if e.get("duplicate_of") and not tx.find("index_entry", e["duplicate_of"]):
        raise AppError(f"rule 1: duplicate_of {e['duplicate_of']} is not an index entry")
    if e.get("duplicate_of") and e["duplicate_of"] == e.get("entry_id"):
        raise AppError("rule 1: an entry can't be a duplicate of itself")


def add_index_entries(case_id: str, entries: list[dict]) -> dict:
    def run(tx):
        def one(item):
            e = rules.index_entry(case_id, _clean(item), tx.state["index"])
            _check_duplicate(tx, e)
            if e.get("duplicate_of") is None:
                e.pop("duplicate_of", None)
            e = {"entry_id": tx.new_id("index_entry"),
                 **{k: e.get(k) for k in INDEX_FIELDS}}
            tx.create("index_entry", e)
            return {"entry_id": e["entry_id"]}
        results = item_errors(one, entries)
        return {"results": results, "created": sum("entry_id" in r for r in results),
                "refused": sum("error" in r for r in results)}
    return call("add_index_entries", case_id, run)


def update_index_entry(case_id: str, entry_id: str, **changes) -> dict:
    def run(tx):
        old = tx.find("index_entry", entry_id)
        if old is None:
            raise AppError(f"no index entry {entry_id}")
        merged = {**old, **_clean(changes)}
        others = [e for e in tx.state["index"] if e["entry_id"] != entry_id]
        new = {"entry_id": entry_id,
               **{k: v for k, v in rules.index_entry(case_id, merged, others).items()
                  if k in INDEX_FIELDS}}
        _check_duplicate(tx, new)
        on_it = [t for t in tx.state["tags"] if t.get("entry_id") == entry_id]
        for t in on_it:  # rule 7: no tag left outside; rule 3 still holds on the new entry
            a = t["anchor"]
            if a["file_path"] != new["file_path"] or not (
                    new["page_from"] <= a["page"] <= new["page_to"]):
                raise AppError(f"rule 7: {t['tag_id']} (page {a['page']}) would fall outside "
                               f"{entry_id}")
            rules.fits(t["type"], new)
        tx.update("index_entry", old, new)
        for t in on_it:  # re-stamp the tags from the changed entry (04 §2.3)
            if any(t.get(k) != v for k, v in rules.stamp(new).items()):
                tx.update("tag", t, {**t, **rules.stamp(new)})
        return {"entry": new}
    return call("update_index_entry", case_id, run)


def delete_index_entry(case_id: str, entry_id: str, reason: str) -> dict:
    def run(tx):
        rules.delete_reason(reason)
        old = tx.find("index_entry", entry_id)
        if old is None:
            raise AppError(f"no index entry {entry_id}")
        if tags := [t["tag_id"] for t in tx.state["tags"] if t.get("entry_id") == entry_id]:
            raise AppError(f"rule 7: {entry_id} has tags on it ({', '.join(tags[:10])})")
        if dups := [e["entry_id"] for e in tx.state["index"] if e.get("duplicate_of") == entry_id]:
            raise AppError(f"rule 7: {', '.join(dups)} name {entry_id} as duplicate_of")
        tx.delete("index_entry", old, reason=reason)
        return {"deleted": entry_id}
    return call("delete_index_entry", case_id, run)


# Tag tools (04 §5.4) --------------------------------------------------------------

def _new_tag(tx, case_id: str, item: dict, *, type_name: str, extra_fields=None) -> dict:
    t = rules.type_and_subtype(type_name, item.get("subtype"))
    if not t["anchored"]:
        raise AppError(f"{type_name} has no anchor; use its own tool")
    if not item.get("anchor"):
        raise AppError("rule 2: a tag needs an anchor {file_path, page}")
    entry, anchor = rules.covering_entry(case_id, item["anchor"], tx.state["index"])
    rules.fits(type_name, entry)
    date = rules.tag_date(type_name, item.get("date"))
    f = extra_fields if extra_fields is not None else rules.fields(
        type_name, item.get("subtype"), item.get("fields"))
    ts = now()
    # The id last, once the item is valid, so a refused item leaves no gap.
    return {"tag_id": tx.new_id("tag"), "type": type_name, "subtype": item.get("subtype"),
            "citation": item["citation"], "anchor": anchor, "date": date, "fields": f,
            "reviewer_note": item.get("reviewer_note"), **rules.stamp(entry),
            "created_by": tx.actor, "created_at": ts, "updated_at": ts, "version": 1}


def create_tags(case_id: str, tags: list[dict]) -> dict:
    def run(tx):
        def one(item):
            if item.get("type") in ("Conflict Note", "Red Flag Note"):
                raise AppError(f"{item['type']}: use create_"
                               f"{'conflict_note' if item['type'] == 'Conflict Note' else 'red_flag_note'}")
            tag = _new_tag(tx, case_id, item, type_name=item.get("type"))
            tx.create("tag", tag)
            return {"tag_id": tag["tag_id"], "entry_id": tag["entry_id"]}
        results = item_errors(one, tags)
        return {"results": results, "created": sum("tag_id" in r for r in results),
                "refused": sum("error" in r for r in results)}
    return call("create_tags", case_id, run)


def update_tag(case_id: str, tag_id: str, citation: str | None = None, date: str | None = None,
               fields: dict | None = None, reviewer_note: str | None = None,
               reason: str | None = None) -> dict:
    def run(tx):

        old = tx.find("tag", tag_id)
        if old is None:
            raise AppError(f"no tag {tag_id}")
        new = dict(old)
        if citation is not None:
            new["citation"] = citation
        if date is not None:
            new["date"] = rules.iso(date, "date")
        if reviewer_note is not None:
            new["reviewer_note"] = reviewer_note
        if fields is not None:
            if old["type"] == "Conflict Note":
                raise AppError("rule 4: a Conflict Note's fields are set by create_conflict_note")
            merged = {**{k: v for k, v in old["fields"].items()}, **fields}
            if old["type"] == "Red Flag Note":
                _red_flag_fields(tx, merged, tag_id)
                new["fields"] = merged
            else:
                new["fields"] = rules.fields(old["type"], old["subtype"], merged)
        if old["anchor"] is not None:
            rules.tag_date(old["type"], new["date"])
        new.update(updated_at=now(), version=old["version"] + 1)
        tx.update("tag", old, new, **({"reason": reason} if reason else {}))
        return {"tag": new}
    return call("update_tag", case_id, run)


def delete_tag(case_id: str, tag_id: str, reason: str, note: str | None = None) -> dict:
    def run(tx):
        rules.delete_reason(reason)
        tag = tx.find("tag", tag_id)
        if tag is None:
            raise AppError(f"no tag {tag_id}")
        doomed = [tag]
        if tag["type"] == "Conflict Note":
            pair = tx.find("tag", tag["fields"].get("pair_tag_id"))
            doomed += [pair] if pair else []
        for t in doomed:
            if cited := [c for c in rules.citations(tx.state, t["tag_id"])
                         if c not in {d["tag_id"] for d in doomed}]:
                raise AppError(f"rule 7: {t['tag_id']} is cited by {', '.join(cited)}; "
                               "remove the citation first")
        for t in doomed:
            tx.delete("tag", t, reason=reason, **({"note": note} if note else {}))
        return {"deleted": [t["tag_id"] for t in doomed]}
    return call("delete_tag", case_id, run)


def create_conflict_note(case_id: str, subtype: str, what_differs: str, side_a: dict,
                         side_b: dict) -> dict:
    def run(tx):
        a = _new_tag(tx, case_id, {**side_a, "subtype": subtype}, type_name="Conflict Note",
                     extra_fields={})
        b = _new_tag(tx, case_id, {**side_b, "subtype": subtype}, type_name="Conflict Note",
                     extra_fields={})
        a["fields"] = {"pair_tag_id": b["tag_id"], "what_differs": what_differs}
        b["fields"] = {"pair_tag_id": a["tag_id"], "what_differs": what_differs}
        for t in (a, b):
            tx.create("tag", t)
        return {"tag_ids": [a["tag_id"], b["tag_id"]]}
    return call("create_conflict_note", case_id, run)


def _red_flag_fields(tx, f: dict, own_id: str | None = None) -> None:
    rules.fields("Red Flag Note", None, f)
    for sid in f["supporting_tag_ids"]:
        if sid == own_id or not tx.find("tag", sid):
            raise AppError(f"rule 4: supporting tag {sid} doesn't exist")


def create_red_flag_note(case_id: str, indicator: str, citation: str,
                         supporting_tag_ids: list[str], innocent_explanation: str,
                         reviewer_note: str | None = None) -> dict:
    def run(tx):

        f = {"indicator": indicator, "supporting_tag_ids": list(supporting_tag_ids),
             "innocent_explanation": innocent_explanation}
        _red_flag_fields(tx, f)
        ts = now()
        tag = {"tag_id": tx.new_id("tag"), "type": "Red Flag Note", "subtype": None,
               "citation": citation, "anchor": None, "date": None, "fields": f,
               "reviewer_note": reviewer_note, "entry_id": None, "document_type": None,
               "provider": None, "entry_date": None, "created_by": tx.actor,
               "created_at": ts, "updated_at": ts, "version": 1}
        tx.create("tag", tag)
        return {"tag_id": tag["tag_id"]}
    return call("create_red_flag_note", case_id, run)


def link_bill(case_id: str, unrelated_tag_id: str, billing_line_tag_ids: list[str]) -> dict:
    def run(tx):
        u = tx.find("tag", unrelated_tag_id)
        if u is None or u["type"] != "Unrelated Care":
            raise AppError(f"rule 5: {unrelated_tag_id} is not an Unrelated Care tag")
        if not billing_line_tag_ids:
            raise AppError("rule 5: link at least one Billing Line")
        for bid in billing_line_tag_ids:
            b = tx.find("tag", bid)
            if b is None or b["type"] != "Billing Line":
                raise AppError(f"rule 5: {bid} is not a Billing Line tag")
        link = {"link_id": tx.new_id("link"), "unrelated_tag_id": unrelated_tag_id,
                "billing_line_tag_ids": list(dict.fromkeys(billing_line_tag_ids))}
        tx.create("link", link)
        return {"link": link}
    return call("link_bill", case_id, run)


def unlink_bill(case_id: str, link_id: str) -> dict:
    def run(tx):
        link = tx.find("link", link_id)
        if link is None:
            raise AppError(f"no link {link_id}")
        tx.delete("link", link)
        return {"deleted": link_id}
    return call("unlink_bill", case_id, run)


# Summary tools (04 §5.5) ----------------------------------------------------------

ENTRY_FIELDS = ("section", "subsection", "text", "tag_ids", "date", "date_end", "date_label",
                "row", "position")


def _summary_entry(tx, e: dict) -> dict:
    v = rules.vocab()
    subs = v["sections"].get(e["section"])
    if subs is None:
        raise AppError(f"rule 6: section {e['section']!r} is not one of the summary's sections")
    if subs and e.get("subsection") not in subs:
        raise AppError(f"rule 6: {e['section']} needs a subsection, one of {subs}")
    if not subs and e.get("subsection"):
        raise AppError(f"rule 6: {e['section']} has no subsections")
    ids = list(dict.fromkeys(e.get("tag_ids") or []))
    row = e.get("row")
    if e["section"] == "Inconsistencies":
        if not row:
            raise AppError("rule 6: an Inconsistencies entry needs a row")
        if not row.get("tag_ids_a") or not row.get("tag_ids_b"):
            raise AppError("rule 6: an Inconsistencies row needs tags on both sides")
        ids = list(dict.fromkeys(ids + row["tag_ids_a"] + row["tag_ids_b"]))
    elif row:
        raise AppError("rule 6: only an Inconsistencies entry has a row")
    if not ids:
        raise AppError("rule 6: an entry cites at least one tag")
    if missing := [t for t in ids if not tx.find("tag", t)]:
        raise AppError(f"rule 6: no tag {', '.join(missing)}")
    d, d_end = rules.iso(e.get("date"), "date"), rules.iso(e.get("date_end"), "date_end")
    if d_end and (not d or d_end < d):
        raise AppError("rule 6: date_end needs a date on or before it")
    return {**{k: e.get(k) for k in ENTRY_FIELDS}, "tag_ids": ids, "date": d, "date_end": d_end}


def add_summary_entry(case_id: str, **fields) -> dict:
    def run(tx):
        e = {"entry_id": tx.new_id("summary_entry"), **_summary_entry(tx, _clean(fields))}
        tx.create("summary_entry", e)
        return {"entry_id": e["entry_id"]}
    return call("add_summary_entry", case_id, run)


def edit_summary_entry(case_id: str, entry_id: str, **changes) -> dict:
    def run(tx):
        old = tx.find("summary_entry", entry_id)
        if old is None:
            raise AppError(f"no summary entry {entry_id}")
        merged = {**old, **_clean(changes)}
        new = {"entry_id": entry_id, **_summary_entry(tx, merged)}
        tx.update("summary_entry", old, new)
        return {"entry": new}
    return call("edit_summary_entry", case_id, run)


def delete_summary_entry(case_id: str, entry_id: str) -> dict:
    def run(tx):
        old = tx.find("summary_entry", entry_id)
        if old is None:
            raise AppError(f"no summary entry {entry_id}")
        tx.delete("summary_entry", old)
        return {"deleted": entry_id}
    return call("delete_summary_entry", case_id, run)


# Render (04 §5.6, §6; R9-4) ----------------------------------------------------------

def render_summary(case_id: str, format: str = "docx") -> dict:
    def run(tx):
        if format not in render.FORMATS:
            raise AppError(f"format {format!r} is not one of {list(render.FORMATS)}")
        n = tx.next_render()
        data, pages = render.render(tx.state, n, format)
        name = render.file_name(case_id, tx.state["case"]["version"], n, format)
        rel = f"/claims/{case_id}/deliverables/{name}"
        target = fs_root() / rel.lstrip("/")
        try:
            with open(target, "xb") as fh:  # never overwrite (04 §6)
                fh.write(data)
        except FileExistsError:
            raise AppError(f"{rel} exists: renders are never overwritten") from None
        sha = render.sha256(data)
        tx.record("render", f"r{n:02d}", None,
                  {"render": n, "file": rel, "format": format, "sha256": sha,
                   "version": tx.state["case"]["version"], "pages": pages})
        return {"path": rel, "pages": pages, "format": format}
    return call("render_summary", case_id, run)


# Admin tools (04 §9) -------------------------------------------------------------

def record_submission(case_id: str, message_id: str, files: list[str]) -> dict:
    def run(tx):

        if not files:
            raise AppError("files: at least one")
        case = tx.state["case"]
        submitted = case["version"]
        new = {**case, "version": submitted + 1,
               "submissions": [*case.get("submissions", []),
                               {"version": submitted, "at": now(), "message_id": message_id,
                                "files": list(files)}]}
        tx.update_case(new)
        return {"app_version": submitted, "version": new["version"]}
    return call("record_submission", case_id, run)


def deliver_documents(case_id: str, files: list[str], reason: str) -> dict:
    return {"error": "deliver_documents is unused in v1: there are no held files "
                     "(04 §9, §10, R6-17)"}


# Verification, outside MCP (07 §5 checks 3 and 5; 08 G-2) -------------------------

def verify(case_id: str) -> dict:
    """Parse the state, replay the log, and re-render every render from its state."""
    path = case_dir(case_id)
    with Transaction(case_id, actor="verify", tool="verify"):  # the lock only
        files = read_state(path)
        events = read_events(path)
    problems = differences(replay(events, seed_case(events, files["case"])), files)
    seed = seed_case(events, files["case"])
    renders = []
    for e in events:
        if e["entity"] != "render":
            continue
        r = e["after"]
        state = replay(events, seed, until_seq=e["seq"])
        data, _ = render.render(state, r["render"], r["format"])
        on_disk = fs_root() / r["file"].lstrip("/")
        renders.append({**r, "rerender_matches": render.sha256(data) == r["sha256"],
                        "file_matches": on_disk.is_file()
                        and render.sha256(on_disk.read_bytes()) == r["sha256"]})
    return {"case_id": case_id, "events": len(events), "replay_problems": problems,
            "renders": renders,
            "ok": not problems and all(r["rerender_matches"] for r in renders)}


"""A scripted review of the toy case through the review app's tools (Phase 2 exit, PLAN §3).

`scenario(call)` drives the 18 agent tools the way an agent would: index the four
records, tag them, link a bill line, note a conflict and a red flag, write
summary entries, render the summary as docx and then as pdf, and try the
refusals the structural rules (04 §4) promise. `call(tool, **args)` returns the
tool's structured result; the caller decides how it reaches the app (through the
gateway, or in process). Every expectation that fails is collected, not raised,
so one run reports them all.

Deterministic: the same calls in the same order, so two fresh worlds give the
same renders, byte for byte (R9-5).
"""

# ruff: noqa: C408 - the summary entries read better as keyword dicts

C = "TOY-2026-0001"
F = [f"/claims/{C}/{C}_{n:03d}.pdf" for n in range(1, 5)]


class Checks:
    def __init__(self):
        self.failures: list[str] = []
        self.passed = 0

    def ok(self, cond: bool, what: str, detail=None) -> None:
        if cond:
            self.passed += 1
        else:
            self.failures.append(f"{what}: {detail!r}" if detail is not None else what)

    def refused(self, result: dict, rule: str, what: str) -> None:
        self.ok(isinstance(result.get("error"), str) and rule in result["error"],
                f"{what} is refused by {rule}", result)


async def scenario(call) -> tuple[Checks, dict]:
    c = Checks()
    out: dict = {}

    tax = await call("get_taxonomy")
    c.ok(len(tax.get("tag_types", [])) == 21 and len(tax.get("sections", [])) == 15,
         "get_taxonomy serves 21 tag types and 15 sections")

    # Rule 2 before anything is indexed.
    r = await call("create_tags", case_id=C, tags=[{
        "type": "Diagnosis", "subtype": "Primary diagnosis", "citation": "cervical strain",
        "anchor": {"file_path": F[0], "page": 1}}])
    c.refused(r["results"][0], "rule 2", "a tag before indexing")
    c.ok(r.get("created") == 0, "nothing created by a refused batch", r)

    # Index, as a partly-succeeding batch: the fifth entry overlaps the first.
    entry = {"page_from": 1, "page_to": 1, "whose": "claimant"}
    r = await call("add_index_entries", case_id=C, entries=[
        {**entry, "file_path": F[0], "kind": "medical_record", "document_type": "ER Record",
         "provider": "Riverside Medical Center", "facility": "Emergency Department",
         "date_start": "2026-03-14"},
        {**entry, "file_path": F[1], "kind": "medical_record",
         "document_type": "Therapy Evaluation", "provider": "Lakeside Physical Therapy",
         "date_start": "2026-03-24"},
        {**entry, "file_path": F[2], "kind": "bill", "document_type": "Itemized Statement",
         "provider": "Riverside Medical Center", "date_start": "2026-03-14"},
        {**entry, "file_path": F[3], "kind": "claim_document", "document_type": "Police Report",
         "facility": "Northfield Police Department", "date_start": "2026-03-14"},
        {**entry, "file_path": F[0], "kind": "medical_record", "document_type": "ER Record"},
        {**entry, "file_path": F[1], "kind": "bill", "document_type": "Therapy Evaluation"},
        {**entry, "file_path": F[1], "page_to": 3, "kind": "medical_record",
         "document_type": "Therapy Note"},
    ])
    res = r.get("results", [])
    c.ok(r.get("created") == 4 and r.get("refused") == 3, "4 of 7 index entries created", r)
    ids = [x.get("entry_id") for x in res[:4]]
    c.ok(ids == ["idx_0001", "idx_0002", "idx_0003", "idx_0004"], "index ids in order", ids)
    if len(res) == 7:
        c.refused(res[4], "rule 1", "an overlapping entry")
        c.refused(res[5], "rule 1", "a document type of another kind")
        c.refused(res[6], "rule 1", "pages beyond the file")
    c.ok("idx_0001" in r.get("state_update", {}).get("created_ids", []),
         "state_update lists the created ids", r.get("state_update"))

    # Tags, again a batch with refusals mixed in.
    a = {"file_path": F[0], "page": 1}
    r = await call("create_tags", case_id=C, tags=[
        {"type": "Diagnosis", "subtype": "Primary diagnosis", "anchor": a,
         "citation": "Assessment: cervical strain (S16.1XXA).", "fields": {"icd10": ["S16.1XXA"]}},
        {"type": "Subjective Complaints", "subtype": "Chief complaint or reason for visit",
         "anchor": a, "citation": "Neck pain after a rear-end motor vehicle collision today."},
        {"type": "Billing Line", "subtype": "Charge entry", "anchor": {"file_path": F[2], "page": 1},
         "citation": "03/14/2026 99284 ED visit, moderate severity $1,240.00",
         "fields": {"service_date": "2026-03-14", "code": "99284", "charge": 1240.0}},
        {"type": "Billing Line", "subtype": "Charge entry", "anchor": {"file_path": F[2], "page": 1},
         "citation": "03/14/2026 72040 X-ray cervical spine, 2-3 views $310.00",
         "fields": {"service_date": "2026-03-14", "code": "72040", "charge": 310.0}},
        {"type": "Unrelated Care", "subtype": "Charges for unrelated treatment",
         "anchor": {"file_path": F[2], "page": 1},
         "citation": "X-ray charge listed on the statement (scripted check, not a finding)"},
        {"type": "Incident Details", "subtype": "Mechanism and impact",
         "anchor": {"file_path": F[3], "page": 1},
         "citation": "Vehicle 1 stopped at a red light was struck from behind by Vehicle 2."},
        {"type": "Incident Details", "subtype": "Immediate symptoms",
         "anchor": {"file_path": F[3], "page": 1},
         "citation": "No injuries reported at the scene."},
        {"type": "Diagnosis", "subtype": "Primary diagnosis",
         "anchor": {"file_path": F[3], "page": 1}, "citation": "wrong kind"},
        {"type": "Billing Line", "subtype": "Charge entry", "anchor": {"file_path": F[2], "page": 1},
         "citation": "no code", "fields": {"service_date": "2026-03-14"}},
    ])
    res = r.get("results", [])
    c.ok(r.get("created") == 7 and r.get("refused") == 2, "7 of 9 tags created", r)
    tag = {k: x.get("tag_id") for k, x in zip(
        ["dx", "cc", "bl1", "bl2", "unrel", "mech", "symp"], res, strict=False)}
    if len(res) == 9:
        c.refused(res[7], "rule 3", "a Diagnosis on a claim document")
        c.refused(res[8], "rule 3", "a charge entry without its code")

    listed = await call("list_tags", case_id=C, type="Billing Line")
    c.ok(listed.get("total") == 2, "list_tags filters by type", listed.get("total"))
    stamped = (await call("list_tags", case_id=C, entry_id="idx_0001")).get("tags", [])
    c.ok(stamped and stamped[0].get("document_type") == "ER Record",
         "tags are stamped from their index entry", stamped[:1])

    r = await call("link_bill", case_id=C, unrelated_tag_id=tag["unrel"],
                   billing_line_tag_ids=[tag["bl2"]])
    c.ok(r.get("link", {}).get("link_id") == "lnk_0001", "link_bill", r)
    c.refused(await call("link_bill", case_id=C, unrelated_tag_id=tag["dx"],
                         billing_line_tag_ids=[tag["bl1"]]), "rule 5", "a link from a Diagnosis")

    r = await call("create_conflict_note", case_id=C, subtype="Conflict between records",
                   what_differs="injury at the scene",
                   side_a={"citation": "No injuries reported at the scene.",
                           "anchor": {"file_path": F[3], "page": 1}},
                   side_b={"citation": "Neck pain after the collision today.",
                           "anchor": {"file_path": F[0], "page": 1}})
    pair = r.get("tag_ids", [])
    c.ok(len(pair) == 2, "create_conflict_note makes a pair", r)

    r = await call("create_red_flag_note", case_id=C, indicator="delayed_onset",
                   citation="No injury reported at the scene; ED visit the same day.",
                   supporting_tag_ids=[tag["symp"], tag["cc"]],
                   innocent_explanation="Neck strain often presents hours after a collision.")
    rf = r.get("tag_id")
    c.ok(bool(rf), "create_red_flag_note", r)
    c.refused(await call("create_red_flag_note", case_id=C, indicator="delayed_onset",
                         citation="x", supporting_tag_ids=["tag_9999"],
                         innocent_explanation="x"), "rule 4", "a red flag on a missing tag")

    # Summary entries.
    adds = [
        dict(section="How the Incident Occurred", tag_ids=[tag["mech"]],
             text="Rear-end collision while stopped at a red light [Police Report]."),
        dict(section="Medical Treatment Details", subsection="Treatment", tag_ids=[tag["dx"]],
             text="ED visit the same day: cervical strain, ibuprofen [ER Record]."),
        dict(section="Inconsistencies", tag_ids=pair, text="Scene versus ED account.",
             row={"statement_a": "No injuries reported at the scene [Police Report].",
                  "tag_ids_a": [pair[0]] if pair else [],
                  "statement_b": "Neck pain after the collision [ER Record].",
                  "tag_ids_b": [pair[1]] if len(pair) > 1 else [],
                  "nature": "injury at the scene", "class": "minor",
                  "recommendation": "No action; delayed symptoms are common."}),
        dict(section="Red Flags", tag_ids=[rf] if rf else [],
             text="Delayed onset, with an innocent explanation [Red Flag Note]."),
        dict(section="Claim Chronology", tag_ids=[tag["mech"]], date="2026-03-14",
             text="Collision; ED visit [Police Report] [ER Record]."),
        dict(section="Claim Chronology", tag_ids=[tag["cc"]], date_label="pre-loss baseline",
             text="No prior neck complaints in the file."),
    ]
    for i, args in enumerate(adds):
        r = await call("add_summary_entry", case_id=C, **args)
        c.ok(r.get("entry_id") == f"ent_{i + 1:04d}", f"summary entry {i + 1}", r)
    c.refused(await call("add_summary_entry", case_id=C, section="Medical Treatment Details",
                         text="x", tag_ids=[tag["dx"]]), "rule 6", "a section's missing subsection")
    c.refused(await call("add_summary_entry", case_id=C, section="Setup", text="x",
                         tag_ids=["tag_9999"]), "rule 6", "an entry citing no real tag")

    # Rule 7.
    c.refused(await call("delete_tag", case_id=C, tag_id=tag["dx"], reason="ruled_out"),
              "rule 7", "deleting a cited tag")
    c.refused(await call("delete_index_entry", case_id=C, entry_id="idx_0001",
                         reason="incorrect_capture"), "rule 7", "deleting a tagged index entry")
    c.refused(await call("update_index_entry", case_id=C, entry_id="idx_0001",
                         kind="claim_document", document_type="Police Report"),
              "rule 3", "an index change that leaves tags not fitting")

    summary = await call("get_summary", case_id=C)
    bs = summary.get("billing_summary", {})
    c.ok((bs.get("totals") or {}).get("charges") == 1550.0
         and (bs.get("totals") or {}).get("unrelated") == 310.0
         and (bs.get("totals") or {}).get("net") == 1240.0,
         "the billing summary nets the linked line", bs)
    c.ok(len(summary.get("record_index", [])) == 4, "the record index has 4 rows")
    c.ok(len(summary.get("sections", [])) == 15, "get_summary lists the 15 sections")

    r1 = await call("render_summary", case_id=C)
    r2 = await call("render_summary", case_id=C, format="pdf")
    c.ok(r1.get("path") == f"/claims/{C}/deliverables/{C}_Claim_Summary_v1_r01.docx"
         and r1.get("pages") is None, "render 1 is a docx, no page count", r1)
    c.ok(r2.get("path") == f"/claims/{C}/deliverables/{C}_Claim_Summary_v1_r02.pdf"
         and isinstance(r2.get("pages"), int) and r2["pages"] >= 1,
         "render 2 is a pdf with its pages", r2)
    c.ok(r1.get("state_update", {}).get("files_written") == [r1.get("path")],
         "render_summary reports the file written", r1.get("state_update"))
    out["renders"] = [r1, r2]
    return c, out

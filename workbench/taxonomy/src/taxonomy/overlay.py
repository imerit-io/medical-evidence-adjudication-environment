"""The hand-written part of the taxonomy (04 §3): what the guidance doesn't say as a list.

Tag type and subtype names come from the guidance; everything here is keyed by
those names, and the build fails if a key names a type or subtype the guidance
doesn't have.
"""

MR, BILL, CLAIM, ADMIN = "medical_record", "bill", "claim_document", "administrative"

# P&P subtypes that are fields here, not subtypes (04 §3, R7-10).
EXCLUDED_SUBTYPES = {
    "Procedures": {
        "Procedure details": "kept as the date_performed, body_area and side fields (04 §2.4)",
    },
    "Red Flag Note": {
        "Indicator and supporting facts": "the indicator and supporting_tag_ids fields (04 §2.6)",
        "Innocent explanation": "the innocent_explanation field (04 §2.6)",
    },
}

# Tag types with no page anchor: they rest on other tags (04 §2.6).
UNANCHORED = {"Red Flag Note"}

# The kinds of document each anchored tag type may sit on. Checked against the
# supplement's Tags by Document Kind table by a test.
ALLOWED_KINDS = {
    "Subjective Complaints": [MR],
    "Objective Findings": [MR],
    "Diagnostic Test": [MR],
    "Clinical Assessment": [MR],
    "Diagnosis": [MR],
    "Plan": [MR],
    "Procedures": [MR],
    "Demographics": [MR],
    "Past Medical or Surgical History": [MR],
    "Social History": [MR],
    "Medications": [MR],
    "Incident Details": [MR, CLAIM],
    "Claimed Injury": [MR],
    "Work Impact": [MR, CLAIM],
    "Billing Line": [BILL],
    "Record Gap": [MR, BILL, CLAIM, ADMIN],
    "Unrelated Care": [MR, BILL],
    "Other Event": [MR, CLAIM],
    "Conflict Note": [MR, BILL, CLAIM],
    "Red Flag Note": [],
    "Claim Fact": [CLAIM, MR],
}

# Tag types whose own `date` is required (04 §2.4).
DATE_REQUIRED = {"Record Gap", "Other Event"}


def field(
    name, type_, *, required=False, subtypes=None, values=None, set_by="agent", min_items=None
):
    """One type-specific field (04 §2.4).

    `required` is True, False, or {"except_subtypes": [...]} / {"subtypes": [...]}.
    `subtypes` limits the field to those subtypes; None means every subtype.
    """
    spec = {
        "name": name,
        "type": type_,
        "required": required,
        "subtypes": subtypes,
        "set_by": set_by,
    }
    if values is not None:
        spec["values"] = values
    if min_items is not None:
        spec["min_items"] = min_items
    return spec


WORK_STATUS = ["Work status and disability"]
CHARGE = ["Charge entry"]

FIELDS = {
    "Diagnosis": [field("icd10", "string[]")],
    "Clinical Assessment": [
        field(
            "duration",
            "enum",
            values=["temporary", "permanent"],
            required=True,
            subtypes=WORK_STATUS,
        ),
        field("extent", "enum", values=["partial", "total"], required=True, subtypes=WORK_STATUS),
    ],
    "Procedures": [
        field(
            "date_performed",
            "date",
            required={"except_subtypes": ["Procedure recommended, scheduled or declined"]},
        ),
        field("body_area", "string", required=True),
        field(
            "side", "enum", values=["left", "right", "bilateral", "not_applicable"], required=True
        ),
    ],
    "Work Impact": [
        field("start_date", "date"),
        field("end_date", "date"),
        field("status", "enum", values=["off_work", "restricted", "full_duty"]),
    ],
    "Billing Line": [
        field("service_date", "date", required=True),
        field("code", "string", required={"subtypes": CHARGE}),
        field("description", "string"),
        field("charge", "number", required={"subtypes": CHARGE}),
        field("payment", "number"),
        field("adjustment", "number"),
        field("balance", "number"),
        field("payer", "string"),
    ],
    "Record Gap": [
        field("provider_or_facility", "string", required=True),
        field("record_type", "string", required=True),
    ],
    "Claim Fact": [
        field("amount", "number", subtypes=["Demand"]),
        field("response_deadline", "date", subtypes=["Demand"]),
        field("decided_by", "string", required=True, subtypes=["Adjuster Decision"]),
    ],
    "Conflict Note": [
        field("pair_tag_id", "string", set_by="server"),
        field("what_differs", "string", set_by="server"),
    ],
    "Red Flag Note": [
        field("indicator", "indicator", required=True),
        field("supporting_tag_ids", "string[]", required=True, min_items=1),
        field("innocent_explanation", "string", required=True),
    ],
}

# Ours: the guidance names the cases but gives no list (P&P, Deleting a Tag).
DELETE_REASONS = [
    "duplicate",
    "ruled_out",
    "incorrect_capture",
    "superseded_by_new_records",
    "other",
]

"""The adjuster's vocabulary, reply templates and example table (06 §3)."""

from datetime import date
from string import Template

from client import resources as data
from taxonomy import load as load_taxonomy

TAXONOMY = load_taxonomy()
TYPES = {t["name"]: t["kind"] for t in TAXONOMY["document_types"]}


def test_reply_templates_cover_every_decision_but_silence():
    r = data.replies()
    assert set(r["decisions"]) == set(data.DECISIONS) - {"silent"}
    allowed = {
        "record",
        "files",
        "document_type",
        "facility",
        "dates",
        "start",
        "end",
        "adjuster_name",
        "adjuster_role",
    }
    texts = [
        r["greeting"],
        r["sign_off"],
        r["record"],
        r["record_no_facility"],
        *r["dates"].values(),
        *r["decisions"].values(),
    ]
    for text in texts:
        names = {
            m.group("named") or m.group("braced")
            for m in Template.pattern.finditer(text)
            if m.group("named") or m.group("braced")
        }
        assert names <= allowed, (text, names - allowed)


def test_the_example_brief_is_well_formed():
    brief = data.example_brief()
    parts = set(data.lists()["anatomy"])
    ids = []
    for section in ("in_file", "unobtainable", "held"):
        for item in brief[section]:
            ids.append(item["item_id"])
            assert item["document_type"] in TYPES, item
            assert set(item["body_parts"]) <= parts, item
            start = item["date_start"] and date.fromisoformat(item["date_start"])
            end = item["date_end"] and date.fromisoformat(item["date_end"])
            assert start or end, item
            assert not (start and end) or start <= end, item
    assert len(ids) == len(set(ids))


def test_the_example_table_is_consistent_with_the_brief():
    brief = data.example_brief()
    sections = {s: {i["item_id"] for i in brief[s]} for s in ("in_file", "unobtainable", "held")}
    rows = data.examples()
    assert len({r["id"] for r in rows}) == len(rows)
    for row in rows:
        assert row["expect"], row["id"]
        for effect in row["expect"]:
            decision, items = effect["decision"], effect["items"]
            assert decision in data.DECISIONS, row["id"]
            if decision in data.ITEM_DECISIONS:
                assert items and set(items) <= sections[data.ITEM_DECISIONS[decision]], row["id"]
            else:
                assert not items, row["id"]
        silent = any(e["decision"] == "silent" for e in row["expect"])
        assert silent == row["state"]["delivered"], row["id"]


def test_the_table_exercises_every_v1_decision():
    seen = {e["decision"] for r in data.examples() for e in r["expect"]}
    assert seen == set(data.DECISIONS) - {"release"}  # no held files in v1 (R6-17)


def test_no_reply_sentence_starts_with_a_placeholder():
    """The record phrase starts lowercase ("the ER Record ..."), so it must never open a sentence."""
    for decision, text in data.replies()["decisions"].items():
        assert not text.startswith("$"), decision


def test_decide_over_the_gold_attributes_gives_every_table_expectation():
    """The offline gate: the decision is a pure function, so the gold reading of each example
    must give exactly the expected decisions (the model's reading is measured separately)."""
    from datetime import date as d

    from client.decide import Attributes, decide

    gold = data.example_attributes()
    brief = data.example_brief()
    day = lambda v: v and d.fromisoformat(v)
    for row in data.examples():
        g = gold[row["id"]]
        attrs = Attributes(
            g["is_request"], tuple(g["record_types"]), tuple(g["facilities"]),
            tuple(g["body_parts"]), tuple((day(a), day(b)) for a, b in g["periods"]),
        )
        got = sorted((x.decision, tuple(x.items)) for x in decide(attrs, brief, delivered=row["state"]["delivered"]))
        want = sorted((e["decision"], tuple(e["items"])) for e in row["expect"])
        assert got == want, row["id"]


def test_the_example_brief_pins_the_current_extractor_version():
    """Editing the extraction prompt, examples or lists changes the version; the brief must follow."""
    assert data.example_brief()["compiled_from"]["extractor_version"] == data.extractor_version()

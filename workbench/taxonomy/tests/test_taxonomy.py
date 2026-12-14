"""The taxonomy against the guidance it's built from (04 §3, 03 §2.1)."""

import re
from pathlib import Path

import pytest

from taxonomy import build, guidance, load, overlay

WORKBENCH = Path(__file__).resolve().parents[2]
DATA = WORKBENCH / "data"


@pytest.fixture(scope="module")
def texts():
    return build.read_sources(DATA)


@pytest.fixture(scope="module")
def taxonomy():
    return build.build(DATA)


def test_shipped_taxonomy_is_current(taxonomy):
    """Rebuilding from the guidance gives the checked-in file (run the build if this fails)."""
    assert build.render(taxonomy) == build.OUTPUT.read_text(encoding="utf-8")
    assert load() == taxonomy


def test_document_types_are_unique_and_each_has_one_kind(taxonomy):
    names = [t["name"] for t in taxonomy["document_types"]]
    assert len(names) == len(set(names))
    kinds = {k["id"] for k in taxonomy["kinds"]}
    assert {t["kind"] for t in taxonomy["document_types"]} == kinds
    assert [k["id"] for k in taxonomy["kinds"]] == [
        "medical_record",
        "bill",
        "claim_document",
        "administrative",
    ]


def test_every_kind_has_an_other_type(taxonomy):
    """Unknown generator types fall back to their kind's Other type (01 §4.1)."""
    others = {t["kind"] for t in taxonomy["document_types"] if t["name"].startswith("Other ")}
    assert others == {k["id"] for k in taxonomy["kinds"]}


def _mentioned(text: str, names: list[str]) -> set[str]:
    return {n for n in names if re.search(rf"\b{re.escape(n)}\b", text)}


def test_allowed_kinds_match_the_supplement(texts, taxonomy):
    """ALLOWED_KINDS says what the supplement's Tags by Document Kind table says."""
    pp_names = [t["name"] for t in guidance.read_pp_tag_types(texts["pp"])]
    all_names = [t["name"] for t in taxonomy["tag_types"]]
    kind_by_label = {k["label"]: k["id"] for k in taxonomy["kinds"]}
    expected = {name: set() for name in all_names}
    for label, cell in guidance.read_tags_by_kind(texts["supplement"]).items():
        if label not in kind_by_label:  # "Another person's record": no tags at all
            assert cell.rstrip(".") == "None"
            continue
        first, _, rest = cell.partition(". ")
        if first.startswith("Every P&P tag type"):
            excepted = _mentioned(first.partition("except")[2], all_names)
            allowed = (set(pp_names) - excepted) | _mentioned(rest, all_names)
        else:
            allowed = _mentioned(cell, all_names)
        for name in allowed:
            expected[name].add(kind_by_label[label])
    for tag in taxonomy["tag_types"]:
        if tag["anchored"]:
            assert set(tag["allowed_kinds"]) == expected[tag["name"]], tag["name"]


def test_exceptions_are_the_only_subtypes_left_out(texts, taxonomy):
    source = {t["name"]: t for t in guidance.read_pp_tag_types(texts["pp"])}
    source["Claim Fact"] = guidance.read_claim_fact(texts["supplement"])
    for tag in taxonomy["tag_types"]:
        left_out = {s["name"] for s in source[tag["name"]]["subtypes"]} - {
            s["name"] for s in tag["subtypes"]
        }
        assert left_out == set(overlay.EXCLUDED_SUBTYPES.get(tag["name"], {})), tag["name"]


def test_procedures_carry_findings(taxonomy):
    """R7-10: Findings, outcome and complications is a subtype; Procedure details is fields."""
    procedures = next(t for t in taxonomy["tag_types"] if t["name"] == "Procedures")
    names = [s["name"] for s in procedures["subtypes"]]
    assert "Findings, outcome and complications" in names
    assert "Procedure details" not in names


def test_sections_put_deadlines_first_then_the_schema(texts, taxonomy):
    schema = [s["name"] for s in guidance.read_schema_sections(texts["schema"])]
    names = [s["name"] for s in taxonomy["sections"]]
    assert names == ["Deadlines and Exposure", *schema]


def test_split_detail_keeps_parentheticals_as_detail():
    assert guidance.split_detail("Pain description (location, level, quality)") == (
        "Pain description",
        "location, level, quality",
    )
    assert guidance.split_detail("Prior injury") == ("Prior injury", None)


def test_a_missing_list_fails_loudly(texts):
    reworded = texts["pp"].replace("## Types of Tags", "## Tag Types")
    with pytest.raises(guidance.GuidanceFormatError):
        guidance.read_pp_tag_types(reworded)


def test_a_stale_overlay_fails_the_build(texts, monkeypatch):
    monkeypatch.setitem(overlay.ALLOWED_KINDS, "Retired Tag", [overlay.MR])
    kinds = guidance.read_kinds(texts["reference"])
    with pytest.raises(guidance.GuidanceFormatError, match="Retired Tag"):
        build.build_tag_types(texts["pp"], texts["supplement"], kinds)


def test_a_reordered_overview_fails_the_build(texts):
    overview = texts["overview"]
    setup = next(line for line in overview.splitlines() if line.startswith("| **Setup**"))
    injury = next(
        line for line in overview.splitlines() if line.startswith("| **Injury Information**")
    )
    swapped = overview.replace(setup, "\0").replace(injury, setup).replace("\0", injury)
    with pytest.raises(guidance.GuidanceFormatError, match="orders"):
        build.build_sections(texts["schema"], swapped)

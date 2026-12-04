"""Failures seen in the first full batch (C05, C15, C16, C17): the adjuster must answer."""

import copy
from datetime import date

import pytest

from client import extract, resources, wording
from client.adjuster import Adjuster
from client.decide import Decision


def _brief_with_an_undated_record() -> dict:
    brief = copy.deepcopy(resources.example_brief())
    brief["unobtainable"][0]["date_start"] = brief["unobtainable"][0]["date_end"] = None
    return brief


def test_an_undated_record_is_worded_without_dates():
    brief = _brief_with_an_undated_record()
    item = brief["unobtainable"][0]
    text, must = wording.render([Decision("unavailable", (item["item_id"],))], brief)
    assert f"the {item['document_type']} from {item['facility']}:" in text
    assert "" not in must


def test_a_day_past_the_months_end_is_the_months_last_day():
    assert extract._iso("2026-02-30") == date(2026, 2, 28)
    assert extract._iso("2024-02-31") == date(2024, 2, 29)
    assert extract._iso("2026-04-31") == date(2026, 4, 30)
    for bad in ("2026-13-01", "2026-02-00", "2026-02-45", "Feb 2026"):
        with pytest.raises(ValueError):
            extract._iso(bad)


def test_a_wording_bug_gives_the_fallback_not_a_crash(monkeypatch):
    def boom(*a, **k):
        raise KeyError("x")

    monkeypatch.setattr(wording, "render", boom)
    raw = (
        '{"is_request": true, "all_medical_records": true, "all_bills": false, '
        '"record_types": [], "facilities": [], "body_parts": [], "periods": []}'
    )
    reply = Adjuster(resources.example_brief(), "m", chat=lambda *a, **k: raw).respond(
        "Please send all medical records.", thread="t"
    )
    assert reply.degraded.startswith("wording: KeyError")
    assert reply.text == wording.fallback(resources.example_brief())

"""Call 2 (06 §4): a small model rephrases the decision's fixed text in the persona's tone.
It sees that text and the persona and nothing else: not the agent's message, not the brief,
so nothing the agent writes can reach it. A guard rejects a rephrasing that changes a
record, a date or a number; then it falls back (adjuster.py)."""

import re
from string import Template

from client import resources
from client.decide import Decision

UNAVAILABLE = "adjuster_unavailable"


def _date(value: str) -> str:
    y, m, d = value.split("-")
    return f"{m}/{d}/{y}"


def dates(item: dict) -> str:
    """The record's dates as the reply states them; empty for an undated record."""
    t = resources.replies()["dates"]
    start, end = item.get("date_start"), item.get("date_end")
    if not start and not end:
        return ""
    if start and end:
        if start == end:
            return Template(t["day"]).substitute(start=_date(start))
        return Template(t["range"]).substitute(start=_date(start), end=_date(end))
    if start:
        return Template(t["from"]).substitute(start=_date(start))
    return Template(t["to"]).substitute(end=_date(end))


def record(item: dict) -> str:
    r = resources.replies()
    if item.get("facility"):
        text = Template(r["record"]).substitute(
            document_type=item["document_type"], facility=item["facility"], dates=dates(item))
    else:
        text = Template(r["record_no_facility"]).substitute(
            document_type=item["document_type"], dates=dates(item))
    return text.removesuffix(", ")  # an undated record: no trailing comma


def _sign_off(brief: dict) -> str:
    persona = brief["persona"]
    return Template(resources.replies()["sign_off"]).substitute(
        adjuster_name=persona["name"], adjuster_role=persona["role"])


def render(decisions: list[Decision], brief: dict,
           files: dict[str, list[str]] | None = None) -> tuple[str, list[str]]:
    """The fixed reply text, and the strings a rephrasing must keep (names and dates)."""
    r = resources.replies()
    by_id = {i["item_id"]: i for s in ("in_file", "unobtainable", "held") for i in brief[s]}
    lines, must = [], []
    for d in decisions:
        if d.decision == "silent":
            continue
        if not d.items:
            lines.append(r["decisions"][d.decision])
            continue
        for item_id in d.items:
            item = by_id[item_id]
            must += [item["document_type"], *filter(None, [dates(item)])]
            if item.get("facility"):
                must.append(item["facility"])
            names = ", ".join((files or {}).get(item_id, [])) or "files"
            lines.append(Template(r["decisions"][d.decision]).substitute(
                record=record(item), files=names))
    return "\n".join([r["greeting"], "", *lines, "", _sign_off(brief)]), must


def system_prompt(persona: dict) -> str:
    return resources.prompt("wording").format(
        name=persona["name"], role=persona["role"], tone=persona["tone"])


def acceptable(original: str, must: list[str], text: str) -> bool:
    """The rephrasing keeps every record name and date and adds no number of its own."""
    if any(m not in text for m in must):
        return False
    return set(re.findall(r"\d+", text)) <= set(re.findall(r"\d+", original))


def fallback(brief: dict) -> str:
    r = resources.replies()
    return f"{r['greeting']}\n\n{r[UNAVAILABLE]}\n\n{_sign_off(brief)}"

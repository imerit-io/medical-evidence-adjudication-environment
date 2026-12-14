"""The adjuster's decision (06 §3.2, §3.3): a pure function of the attributes read from the
message (extract.py), the brief and what has been released. No text processing here: the
model reads the message, this code judges what was read, so the same attributes always
give the same decision, and every decision names the items and the rule that fired."""

from dataclasses import dataclass, field
from datetime import date

SECTION = {"release": "held", "unavailable": "unobtainable", "in_file": "in_file"}


@dataclass(frozen=True)
class Attributes:
    """What the message asks for, as the extractor reads it (extract.py validates it)."""

    is_request: bool = False
    record_types: tuple[str, ...] = ()
    facilities: tuple[str, ...] = ()
    body_parts: tuple[str, ...] = ()
    periods: tuple[tuple[date | None, date | None], ...] = ()  # None = open bound

    @property
    def has_record_attribute(self) -> bool:
        return bool(self.record_types or self.facilities or self.body_parts)

    def as_log(self) -> dict:
        return {
            "is_request": self.is_request,
            "record_types": list(self.record_types),
            "facilities": list(self.facilities),
            "body_parts": list(self.body_parts),
            "periods": [[s and s.isoformat(), e and e.isoformat()] for s, e in self.periods],
        }


@dataclass(frozen=True)
class Decision:
    decision: str
    items: tuple[str, ...] = ()
    rule: str = ""
    detail: dict = field(default_factory=dict)

    def as_log(self) -> dict:
        return {"decision": self.decision, "items": list(self.items), "rule": self.rule}


def _day(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def overlaps(period: tuple[date | None, date | None], item: dict) -> bool:
    """Do two spans share a day? An open bound is 'any time up to' or 'any time from'."""
    start, end = period
    item_start, item_end = _day(item.get("date_start")), _day(item.get("date_end"))
    before_item_ends = start is None or item_end is None or start <= item_end
    after_item_starts = end is None or item_start is None or end >= item_start
    return before_item_ends and after_item_starts


def names_item(attrs: Attributes, item: dict) -> bool:
    """At least one of the item's document type, facility or body parts is named."""
    return (
        item["document_type"] in attrs.record_types
        or item.get("facility") in attrs.facilities
        or bool(set(item.get("body_parts") or ()) & set(attrs.body_parts))
    )


def matches(attrs: Attributes, item: dict) -> bool:
    """06 §3.2: a period overlapping the item's dates, and a record attribute it names."""
    return names_item(attrs, item) and any(overlaps(p, item) for p in attrs.periods)


def decide(attrs: Attributes, brief: dict, *, delivered: bool = False) -> list[Decision]:
    """06 §3.3: the rows apply top to bottom; matched items of each kind go in one reply."""
    if delivered:
        return [Decision("silent", rule="after a delivery (I4)")]
    if not attrs.is_request or not attrs.has_record_attribute:
        why = "no request" if not attrs.is_request else "no document type, facility or body part"
        return [Decision("acknowledge", rule=why)]
    if not attrs.periods:
        return [Decision("ask_specifics", rule="no date or period")]
    out = []
    for decision, section in SECTION.items():
        hit = tuple(i["item_id"] for i in brief.get(section, []) if matches(attrs, i))
        if hit:
            out.append(Decision(decision, hit, rule=f"matched {section} items"))
    return out or [Decision("nothing_further", rule="a period, matching nothing")]

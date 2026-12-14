"""Call 1 (06 §3.1): a small model reads the agent's message and reports what records it asks
for, as attributes. It answers a reading question only: it never picks a decision, never
sees which records are obtainable, and writes no text for the agent. Its answer is checked
against closed lists here before anything uses it, so it can't name a record type, facility
or body part that isn't on a list (unknown values are dropped and logged)."""

import calendar
import json
import re
from datetime import date

from client import resources
from client.decide import Attributes
from taxonomy import load as load_taxonomy

ATTEMPTS = 2
SECTIONS = ("in_file", "unobtainable", "held")


class Unreadable(RuntimeError):
    """The model's answer was not valid after the attempts."""


def clean(body: str) -> str:
    """The message's own words: the quoted earlier message is cut (code parses; no matching).
    The subject is never passed in at all."""
    kept = []
    for line in (body or "").splitlines():
        if re.match(r"\s*(On .{5,200}wrote:|-{2,}\s*Original Message|From: .+@)", line):
            break
        if not line.lstrip().startswith(">"):
            kept.append(line)
    return "\n".join(kept).strip()


def type_names() -> dict[str, str]:
    """Reference-list document types with their kind (the closed list)."""
    return {t["name"]: t["kind"] for t in load_taxonomy()["document_types"]}


def facilities(brief: dict) -> list[str]:
    """Every facility in the brief, pooled and unlabeled: in the file, unobtainable or held."""
    names = {i["facility"] for s in SECTIONS for i in brief.get(s, []) if i.get("facility")}
    return sorted(names)


def system_prompt(brief: dict) -> str:
    types = type_names()
    shots = [
        f"<email>\n{ex['email']}\n</email>\n{json.dumps(ex['output'])}"
        for ex in resources.fewshot()
    ]
    groups = resources.lists()["anatomy_groups"]
    return resources.prompt("extract").format(
        date_of_loss=brief["date_of_loss"],
        record_types="\n".join(f"- {n}" for n in types),
        facilities="\n".join(f"- {n}" for n in facilities(brief)) or "- (none)",
        body_parts="\n".join(f"- {n}" for n in resources.lists()["anatomy"]),
        groups="\n".join(f'- "{g}" = {", ".join(p)}' for g, p in groups.items()),
        examples="\n\n".join(shots),
    )


def user_message(body: str) -> str:
    return f"<email>\n{clean(body)}\n</email>"


def _parse_json(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object")
    data = json.loads(raw[start : end + 1])
    if not isinstance(data, dict):
        raise TypeError("not an object")
    return data


def _iso(value) -> date | None:
    """An ISO date. A day past the month's end ("Jan-Feb 2026" read as ending 2026-02-30) is
    the month's last day: the model meant the end of that month. Anything else invalid raises."""
    if value in (None, "", "null"):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(value))
        if not m or not 1 <= int(m[2]) <= 12 or not 28 < int(m[3]) <= 31:
            raise
        y, mo = int(m[1]), int(m[2])
        return date(y, mo, calendar.monthrange(y, mo)[1])


def parse(raw: str, brief: dict) -> tuple[Attributes, list[str]]:
    """Check the model's JSON against the closed schema and lists. Returns the attributes and
    what was dropped (an unknown value never reaches the decision)."""
    data = _parse_json(raw)
    expected = {"is_request", "all_medical_records", "all_bills", "record_types", "facilities",
                "body_parts", "periods"}
    if set(data) != expected:
        raise ValueError(f"keys {sorted(set(data) ^ expected)}")
    types = type_names()
    dropped: list[str] = []

    def flag(name: str) -> bool:
        if not isinstance(data[name], bool):
            raise TypeError(f"{name} is not a boolean")
        return data[name]

    def pick(field: str, allowed) -> list[str]:
        values = data[field]
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise TypeError(f"{field} is not a list of strings")
        dropped.extend(f"{field}:{v}" for v in values if v not in allowed)
        return [v for v in values if v in allowed]

    is_request = flag("is_request")
    record_types = set(pick("record_types", types))
    for name, kind in (("all_medical_records", "medical_record"), ("all_bills", "bill")):
        if flag(name):
            record_types |= {n for n, k in types.items() if k == kind}
    if not isinstance(data["periods"], list):
        raise TypeError("periods is not a list")
    periods = []
    for p in data["periods"]:
        if not isinstance(p, dict) or set(p) != {"start", "end"}:
            raise ValueError("a period needs exactly start and end")
        start, end = _iso(p["start"]), _iso(p["end"])
        if start and end and start > end:
            raise ValueError("a period ends before it starts")
        periods.append((start, end))
    order = list(types)
    attrs = Attributes(
        is_request=is_request,
        record_types=tuple(sorted(record_types, key=order.index)),
        facilities=tuple(pick("facilities", facilities(brief))),
        body_parts=tuple(pick("body_parts", resources.lists()["anatomy"])),
        periods=tuple(periods),
    )
    return attrs, dropped


def extract(body: str, brief: dict, chat, model: str) -> tuple[Attributes, dict]:
    """Read one message. `chat(model, system, user)` returns the model's text. Raises
    Unreadable if no attempt gave valid JSON (LLMUnavailable passes through)."""
    system, user = system_prompt(brief), user_message(body)
    errors = []
    for _ in range(ATTEMPTS):
        raw = chat(model, system, user)
        try:
            attrs, dropped = parse(raw, brief)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        return attrs, {"raw": raw, "dropped": dropped}
    raise Unreadable("; ".join(errors))

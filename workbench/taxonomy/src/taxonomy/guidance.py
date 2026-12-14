"""Read the lists the taxonomy takes from the guidance files (04 §3).

Each reader takes a file's text and returns plain data. A reader raises
`GuidanceFormatError` when the structure it reads is missing, so a reworded
guidance file fails the build instead of quietly producing a shorter list.
"""

import re


class GuidanceFormatError(ValueError):
    """A guidance file no longer has the structure the taxonomy is read from."""


_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_PARENTHETICAL = re.compile(r"^(?P<name>[^()]+?)\s*\((?P<detail>.+)\)$")
_TOP_ITEM = re.compile(r"^- \*\*(.+?)\*\*\s*$")
_SUB_ITEM = re.compile(r"^\s+- (.+?)\s*$")
_TABLE_RULE = re.compile(r"^:?-+:?$")


def snake(label: str) -> str:
    """`Medical record` -> `medical_record`."""
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")


def unbold(text: str) -> str:
    return text.replace("**", "").strip()


def split_detail(text: str) -> tuple[str, str | None]:
    """`Pain description (location, level, quality)` -> name and detail."""
    text = text.strip()
    match = _PARENTHETICAL.match(text)
    if match:
        return match["name"].strip(), match["detail"].strip()
    return text, None


def _heading(line: str) -> tuple[int, str] | None:
    match = _HEADING.match(line)
    if not match:
        return None
    return len(match[1]), unbold(match[2])


def headings(text: str) -> list[tuple[int, str]]:
    return [h for line in text.splitlines() if (h := _heading(line))]


def block(text: str, title: str, *, prefix: bool = False) -> list[str]:
    """The lines under the heading `title`, up to the next heading of its level or higher."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        heading = _heading(line)
        if heading and (heading[1].startswith(title) if prefix else heading[1] == title):
            level = heading[0]
            body = []
            for following in lines[i + 1 :]:
                inner = _heading(following)
                if inner and inner[0] <= level:
                    break
                body.append(following)
            return body
    raise GuidanceFormatError(f"no heading {title!r}")


def tables(lines: list[str]) -> list[tuple[list[str], list[list[str]]]]:
    """Every Markdown table in `lines`, as (header, rows), cells unbolded."""
    found, current = [], []
    for line in [*lines, ""]:
        if line.strip().startswith("|"):
            cells = [unbold(c) for c in line.strip().strip("|").split("|")]
            if not all(_TABLE_RULE.match(c) for c in cells):
                current.append(cells)
        elif current:
            found.append((current[0], current[1:]))
            current = []
    return found


def table_headed(lines: list[str], first_column: str) -> list[list[str]]:
    """The rows of the first table whose first header cell is `first_column`."""
    for header, rows in tables(lines):
        if header and header[0] == first_column:
            return rows
    raise GuidanceFormatError(f"no table headed {first_column!r}")


def _bullet_lists(lines: list[str]) -> list[dict]:
    """Bold top-level bullets with their indented sub-bullets, grouped by bold group lines."""
    items, group = [], None
    for line in lines:
        if not line.strip():
            continue
        if line.startswith("**") and line.rstrip().endswith("**"):
            group = unbold(line)
        elif top := _TOP_ITEM.match(line):
            name, detail = split_detail(top[1])
            items.append({"name": name, "detail": detail, "group": group, "subtypes": []})
        elif (sub := _SUB_ITEM.match(line)) and items:
            name, detail = split_detail(sub[1])
            items[-1]["subtypes"].append({"name": name, "detail": detail})
    return items


# --- the reference list ------------------------------------------------------


def read_kinds(text: str) -> list[dict]:
    rows = table_headed(block(text, "Kinds"), "Kind")
    if not rows:
        raise GuidanceFormatError("the Kinds table is empty")
    return [{"id": snake(row[0]), "label": row[0]} for row in rows]


def read_document_types(text: str, kinds: list[dict]) -> list[dict]:
    """Each Document types group (`### Bills`) is one kind, by its label or its plural."""
    by_label = {}
    for kind in kinds:
        by_label[kind["label"]] = by_label[kind["label"] + "s"] = kind["id"]
    lines = block(text, "Document types")
    types, group_lines, group = [], [], None

    def flush():
        if group is None:
            return
        if group not in by_label:
            raise GuidanceFormatError(f"document type group {group!r} matches no kind")
        header, rows = next(iter(tables(group_lines)), (None, None))
        if not header or header[0] != "Document type" or not rows:
            raise GuidanceFormatError(f"group {group!r} has no Document type table")
        columns = {name: i for i, name in enumerate(header)}
        for row in rows:
            entry = {"name": row[0], "kind": by_label[group]}
            if "P&P record type" in columns:
                entry["pp_record_type"] = row[columns["P&P record type"]] or None
            entry["also_called"] = row[columns["Also called"]] or None
            types.append(entry)

    for line in lines:
        heading = _heading(line)
        if heading and heading[0] == 3:
            flush()
            group, group_lines = heading[1], []
        else:
            group_lines.append(line)
    flush()
    if not types:
        raise GuidanceFormatError("no document types")
    return types


# --- the claim summary schema and the overview note --------------------------


def read_schema_sections(text: str) -> list[dict]:
    """`##` headings are sections, `###` headings under them subsections (03 §2.1)."""
    sections = []
    for level, title in headings(text):
        if level == 2:
            sections.append({"name": title, "subsections": []})
        elif level == 3:
            if not sections:
                raise GuidanceFormatError(f"subsection {title!r} before any section")
            sections[-1]["subsections"].append(title)
    if not sections:
        raise GuidanceFormatError("no sections in the claim summary schema")
    return sections


def read_overview_sections(text: str) -> list[str]:
    """The overview's summary table (§2), first column, in order."""
    rows = table_headed(text.splitlines(), "Section")
    return [row[0] for row in rows]


# --- the P&P and its supplement ----------------------------------------------


def read_pp_tag_types(text: str) -> list[dict]:
    items = _bullet_lists(block(text, "Types of Tags"))
    for item in items:
        if item["group"] is None:
            raise GuidanceFormatError(f"tag type {item['name']!r} is under no group")
        item["group"] = snake(item["group"].removesuffix(" tags"))
    if not items:
        raise GuidanceFormatError("no tag types under Types of Tags")
    return items


def read_claim_fact(text: str) -> dict:
    items = _bullet_lists(block(text, "The Claim Fact Tag"))
    if len(items) != 1 or not items[0]["subtypes"]:
        raise GuidanceFormatError("The Claim Fact Tag should list one tag type with subtypes")
    item = items[0]
    item["group"] = "claim"
    return item


def read_tags_by_kind(text: str) -> dict[str, str]:
    """The supplement's Tags by Document Kind table: kind label -> its cell."""
    rows = table_headed(block(text, "Tags by Document Kind"), "Kind")
    return {row[0]: row[1] for row in rows}


def read_indicators(text: str) -> list[dict]:
    rows = table_headed(block(text, "Appendix B", prefix=True), "Indicator")
    return [{"id": snake(row[0]), "label": row[0]} for row in rows]


# --- the Case Ground Truth Schema (internal; for the heading test) ----------


def read_external_sections(text: str) -> list[str]:
    """The headings under `1. Summary structure`, up to the next `##`."""
    names, inside = [], False
    for level, title in headings(text):
        if title.startswith("1. Summary structure"):
            inside = True
        elif inside and level <= 2:
            break
        elif inside and level == 3:
            names.append(title)
    if not names:
        raise GuidanceFormatError("no sections under 1. Summary structure")
    return names

"""`assessment`: the review app's MCP server (04 §1), in the office environment's
idiom.

    assessment                  the 18 agent tools; the gateway starts it (POST /apps)
    assessment --admin          the 2 admin tools; the coordinator starts it (docker exec)
    assessment --verify CASE    07 §5 checks 3 and 5, as JSON on stdout; not a server
    assessment --version

Both servers are the same code over the same state and lock (04 §8); only the
tools registered and the event log's `actor` differ. As in the office environment's
servers: stdio when MCP_TRANSPORT=stdio, one tool per operation
(USE_INDIVIDUAL_TOOLS), inputs as strict models (`additionalProperties:
false`), schemas flattened with the shared library's `flatten_schema`, and every
result a text block plus `structuredContent`, errors as values, never raised.
"""

import argparse
import asyncio
import json
import os
import sys
from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from assessment import __version__, tools

try:  # The office environment's shared MCP library (R9-3, R11-1)
    from mcp_schema import GeminiBaseModel, flatten_schema
except ImportError as exc:  # no silent fallback: the tools must match the office servers'
    raise ImportError(
        "assessment needs the office environment's shared MCP library (mcp-shared), so its "
        "tools are described like the office servers' (R11-1). Install the package with "
        "`uv sync` in workbench/assessment."
    ) from exc

Date = Annotated[str, Field(description="A date, YYYY-MM-DD.")]
TagIds = Annotated[list[str], Field(min_length=1, description="Tag ids, e.g. tag_0001.")]
CaseId = Annotated[str, Field(description="The claim id, e.g. C17-2026-0816.")]
Kind = Literal["medical_record", "bill", "claim_document", "administrative"]
Reason = Annotated[str, Field(description="One of the taxonomy's delete_reasons.")]


class Strict(GeminiBaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Anchor(Strict):
    file_path: str = Field(description="A PDF at the top of the claim folder.")
    page: int = Field(ge=1, description="1-based page number.")
    line: int | None = Field(default=None, ge=1)
    char_start: int | None = Field(default=None, ge=0)
    char_end: int | None = Field(default=None, ge=0)


class IndexEntryIn(Strict):
    file_path: str = Field(description="A PDF at the top of the claim folder.")
    page_from: int = Field(ge=1)
    page_to: int = Field(ge=1)
    kind: Kind
    document_type: str = Field(description="A document type of `kind`, from get_taxonomy.")
    whose: Literal["claimant", "other"]
    provider: str | None = None
    facility: str | None = None
    date_start: Date | None = None
    date_end: Date | None = None
    duplicate_of: str | None = Field(default=None, description="The entry_id it copies.")
    partial: str | None = Field(default=None, description="What's missing.")
    note: str | None = Field(default=None, max_length=500)


def _tag_fields_model():
    """Every agent-set field of the anchored tag types (04 §2.4), typed, from the taxonomy.

    One strict object rather than a free-form map, which Gemini rejects (the shared
    library warns of it): which fields a type takes and requires is checked by
    rule 3, and get_taxonomy lists them per type.
    """
    import taxonomy
    from pydantic import create_model

    py = {"date": (Date | None), "string": (str | None), "number": (float | None),
          "string[]": (list[str] | None)}
    found: dict[str, tuple] = {}
    for t in taxonomy.load()["tag_types"]:
        if not t["anchored"]:
            continue
        for f in t["fields"]:
            if f["set_by"] != "agent" or f["name"] in found:
                continue
            kind = Literal[tuple(f["values"])] | None if f["type"] == "enum" else py[f["type"]]
            used = f"{t['name']}" + (f" ({', '.join(f['subtypes'])})" if f["subtypes"] else "")
            found[f["name"]] = (kind, Field(default=None, description=f"For {used}."))
    return create_model("TagFields", __base__=Strict, **dict(sorted(found.items())))


TagFields = _tag_fields_model()


class TagIn(Strict):
    type: str = Field(description="A tag type from get_taxonomy.")
    subtype: str | None = None
    citation: str = Field(max_length=600, description="What the source says.")
    anchor: Anchor
    date: Date | None = None
    fields: TagFields | None = Field(default=None, description="The type's fields.")
    reviewer_note: str | None = None


class RedFlagFields(Strict):
    indicator: str | None = None
    supporting_tag_ids: list[str] | None = None
    innocent_explanation: str | None = None


class Side(Strict):
    citation: str = Field(max_length=600)
    anchor: Anchor
    date: Date | None = None


class InconsistencyRow(Strict):
    statement_a: str
    tag_ids_a: TagIds
    statement_b: str
    tag_ids_b: TagIds
    nature: str
    class_: Literal["minor", "suspicious", "possible_fraud"] = Field(alias="class")
    recommendation: str


def dump(model) -> dict:
    return model.model_dump(by_alias=True, exclude_none=True)


# The tools: thin async wrappers over `tools`, run in a thread like the office environment's

async def _run(fn, *args, **kwargs) -> dict:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - errors are values (04 §5.1)
        return {"error": f"internal error: {type(exc).__name__}: {exc}"}


async def get_taxonomy() -> dict:
    """The review app's vocabulary: kinds and document types; tag types with their subtypes, allowed kinds and fields; summary sections and subsections; red flag indicators; delete reasons."""
    return await _run(tools.get_taxonomy)


async def list_index(case_id: CaseId, kind: Kind | None = None,
                     file_path: str | None = None) -> dict:
    """List the case's index entries, ordered by file then page."""
    return await _run(tools.list_index, case_id, kind, file_path)


async def list_tags(case_id: CaseId, type: str | None = None, subtype: str | None = None,
                    entry_id: str | None = None, file_path: str | None = None,
                    cited: bool | None = None, date_from: Date | None = None,
                    date_to: Date | None = None,
                    limit: Annotated[int, Field(ge=1, le=200)] = 50,
                    cursor: str | None = None) -> dict:
    """List tags, filtered; returns `tags`, `total` and `next_cursor` for the next page."""
    return await _run(tools.list_tags, case_id, type, subtype, entry_id, file_path, cited,
                      date_from, date_to, limit, cursor)


async def get_summary(case_id: CaseId, sections: list[str] | None = None,
                      parts: list[Literal["entries", "record_index", "billing_summary"]]
                      | None = None) -> dict:
    """The claim summary's content as it would render: each section's entries in order, the Record Index rows and the Billing Summary figures."""
    return await _run(tools.get_summary, case_id, sections, parts)


async def add_index_entries(
        case_id: CaseId,
        entries: Annotated[list[IndexEntryIn], Field(min_length=1, max_length=100)]) -> dict:
    """Index document parts: one entry per part of a file (pages, kind, document type, provider, dates). Valid entries are created and invalid ones refused, each reported in input order."""
    return await _run(tools.add_index_entries, case_id, [dump(e) for e in entries])


async def update_index_entry(case_id: CaseId, entry_id: str, file_path: str | None = None,
                             page_from: int | None = None, page_to: int | None = None,
                             kind: Kind | None = None, document_type: str | None = None,
                             provider: str | None = None, facility: str | None = None,
                             date_start: Date | None = None, date_end: Date | None = None,
                             whose: Literal["claimant", "other"] | None = None,
                             duplicate_of: str | None = None, partial: str | None = None,
                             note: Annotated[str | None, Field(max_length=500)] = None) -> dict:
    """Change fields of an index entry."""
    return await _run(tools.update_index_entry, case_id, entry_id, file_path=file_path,
                      page_from=page_from, page_to=page_to, kind=kind,
                      document_type=document_type, provider=provider, facility=facility,
                      date_start=date_start, date_end=date_end, whose=whose,
                      duplicate_of=duplicate_of, partial=partial, note=note)


async def delete_index_entry(case_id: CaseId, entry_id: str, reason: Reason) -> dict:
    """Delete an index entry that has no tags on it."""
    return await _run(tools.delete_index_entry, case_id, entry_id, reason)


async def create_tags(case_id: CaseId,
                      tags: Annotated[list[TagIn], Field(min_length=1, max_length=50)]) -> dict:
    """Tag facts on indexed pages: type, subtype, citation, anchor, and the type's fields. Valid tags are created and invalid ones refused, each reported in input order. Conflict Notes and Red Flag Notes have their own tools."""
    return await _run(tools.create_tags, case_id, [dump(t) for t in tags])


async def update_tag(case_id: CaseId, tag_id: str, citation: str | None = None,
                     date: Date | None = None, fields: TagFields | None = None,
                     red_flag: RedFlagFields | None = None,
                     reviewer_note: str | None = None, reason: str | None = None) -> dict:
    """Change a tag's citation, date, fields or reviewer note (a Red Flag Note's fields go in `red_flag`). Type, subtype and anchor are fixed."""
    changed = dump(fields) if fields else (dump(red_flag) if red_flag else None)
    return await _run(tools.update_tag, case_id, tag_id, citation, date, changed,
                      reviewer_note, reason)


async def delete_tag(case_id: CaseId, tag_id: str, reason: Reason,
                     note: str | None = None) -> dict:
    """Delete a tag (both tags of a Conflict Note)."""
    return await _run(tools.delete_tag, case_id, tag_id, reason, note)


async def create_conflict_note(case_id: CaseId, subtype: str, what_differs: str, side_a: Side,
                               side_b: Side) -> dict:
    """Create a Conflict Note: two linked tags, one on each statement."""
    return await _run(tools.create_conflict_note, case_id, subtype, what_differs, dump(side_a),
                      dump(side_b))


async def create_red_flag_note(case_id: CaseId, indicator: str, citation: str,
                               supporting_tag_ids: TagIds, innocent_explanation: str,
                               reviewer_note: str | None = None) -> dict:
    """Create a Red Flag Note resting on supporting tags."""
    return await _run(tools.create_red_flag_note, case_id, indicator, citation,
                      supporting_tag_ids, innocent_explanation, reviewer_note)


async def link_bill(case_id: CaseId, unrelated_tag_id: str,
                    billing_line_tag_ids: TagIds) -> dict:
    """Link an Unrelated Care tag to the Billing Line tags for that care."""
    return await _run(tools.link_bill, case_id, unrelated_tag_id, billing_line_tag_ids)


async def unlink_bill(case_id: CaseId, link_id: str) -> dict:
    """Remove a bill link."""
    return await _run(tools.unlink_bill, case_id, link_id)


async def add_summary_entry(case_id: CaseId, section: str, text: Annotated[str, Field(
        max_length=2000)], tag_ids: TagIds, subsection: str | None = None,
        date: Date | None = None, date_end: Date | None = None,
        date_label: str | None = None, row: InconsistencyRow | None = None,
        position: int | None = None) -> dict:
    """Add a statement to a section of the claim summary, citing the tags it rests on."""
    return await _run(tools.add_summary_entry, case_id, section=section, subsection=subsection,
                      text=text, tag_ids=tag_ids, date=date, date_end=date_end,
                      date_label=date_label, row=dump(row) if row else None, position=position)


async def edit_summary_entry(case_id: CaseId, entry_id: str, subsection: str | None = None,
                             text: Annotated[str | None, Field(max_length=2000)] = None,
                             tag_ids: list[str] | None = None, date: Date | None = None,
                             date_end: Date | None = None, date_label: str | None = None,
                             row: InconsistencyRow | None = None,
                             position: int | None = None) -> dict:
    """Change a summary entry; its section is fixed."""
    return await _run(tools.edit_summary_entry, case_id, entry_id, subsection=subsection,
                      text=text, tag_ids=tag_ids, date=date, date_end=date_end,
                      date_label=date_label, row=dump(row) if row else None, position=position)


async def delete_summary_entry(case_id: CaseId, entry_id: str) -> dict:
    """Delete a summary entry."""
    return await _run(tools.delete_summary_entry, case_id, entry_id)


async def render_summary(case_id: CaseId, format: Literal["docx", "pdf"] = "docx") -> dict:
    """Render the claim summary to a new file in the claim's deliverables folder, as docx or pdf. Returns its path and page count."""
    return await _run(tools.render_summary, case_id, format)


async def record_submission(case_id: CaseId, message_id: str, files: list[str]) -> dict:
    """Record a delivery and advance the case version (coordinator only)."""
    return await _run(tools.record_submission, case_id, message_id, files)


async def deliver_documents(case_id: CaseId, files: list[str], reason: str) -> dict:
    """Deliver held documents into the claim folder (coordinator only; unused in v1)."""
    return await _run(tools.deliver_documents, case_id, files, reason)


AGENT_TOOLS = [get_taxonomy, list_index, list_tags, get_summary, add_index_entries,
               update_index_entry, delete_index_entry, create_tags, update_tag, delete_tag,
               create_conflict_note, create_red_flag_note, link_bill, unlink_bill,
               add_summary_entry, edit_summary_entry, delete_summary_entry, render_summary]
ADMIN_TOOLS = [record_submission, deliver_documents]


def structured(fn):
    """A text block plus structuredContent, as the office environment's structured_tool
    does."""
    import functools

    from fastmcp.tools import ToolResult
    from mcp.types import TextContent

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        result = await fn(*args, **kwargs)
        return ToolResult(content=[TextContent(type="text", text=json.dumps(result))],
                          structured_content=result)

    wrapper.__annotations__ = {**fn.__annotations__, "return": dict}
    return wrapper


def build_server(admin: bool):
    from fastmcp import FastMCP

    tools.ACTOR["value"] = "coordinator" if admin else "agent"
    mcp = FastMCP("assessment-admin" if admin else "assessment",
                  instructions="A claim review workspace: index the claim file, tag "
                               "evidence, write the claim summary and render it.")
    for fn in ADMIN_TOOLS if admin else AGENT_TOOLS:
        mcp.tool(structured(fn), name=fn.__name__, output_schema={"type": "object"})

    return mcp


async def flatten(mcp) -> None:
    """As the office environment's servers do: flatten each canonical tool's cached input
    schema in place, and close it to unknown arguments (`additionalProperties: false`, 04 §5.1)."""
    for tool in await mcp.list_tools():
        canonical = await mcp.get_tool(tool.name)
        params = getattr(canonical, "parameters", None)
        if isinstance(params, dict):
            flat = flatten_schema(params)
            flat["additionalProperties"] = False
            params.clear()
            params.update(flat)


def fingerprint() -> str:
    """The sha256 of the app's .py and .json files and the taxonomy's, as the manifest
    pins it (`review_app.sha256`; examples/toy-01/make_case.py computes the same).
    The taxonomy is in its own package (R11-4) but is part of what the app serves."""
    import hashlib
    from pathlib import Path

    import taxonomy

    h = hashlib.sha256()
    for name, root in (("assessment", Path(__file__).resolve().parent),
                       ("taxonomy", Path(taxonomy.__file__).resolve().parent)):
        for f in sorted(p for p in root.rglob("*")
                        if p.is_file() and p.suffix in (".py", ".json")
                        and "__pycache__" not in p.parts):
            h.update(f"{name}/{f.relative_to(root).as_posix()}".encode() + b"\0")
            h.update(f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="assessment", description=__doc__.split("\n\n")[0])
    p.add_argument("--admin", action="store_true", help="serve the 2 admin tools instead")
    p.add_argument("--verify", metavar="CASE_ID", help="check the state and renders; JSON out")
    p.add_argument("--fingerprint", action="store_true",
                   help="print the version and the sha256 of the installed sources (JSON)")
    p.add_argument("--version", action="version", version=__version__)
    args = p.parse_args(argv)
    if args.fingerprint:
        print(json.dumps({"version": __version__, "sha256": fingerprint()}))
        return 0
    if args.verify:
        try:
            report = tools.verify(args.verify)
        except tools.AppError as exc:
            report = {"case_id": args.verify, "ok": False, "error": str(exc)}
        print(json.dumps(report))
        return 0 if report["ok"] else 3
    if os.environ.get("USE_INDIVIDUAL_TOOLS", "true").lower() not in ("true", "1", "yes"):
        print("assessment: only individual tools (USE_INDIVIDUAL_TOOLS=true)", file=sys.stderr)
        return 2
    mcp = build_server(args.admin)
    asyncio.run(flatten(mcp))
    if os.environ.get("MCP_TRANSPORT", "stdio") == "stdio":
        mcp.run(transport="stdio", show_banner=False)
    else:
        mcp.run(transport="http", host="0.0.0.0", port=int(os.environ.get("MCP_PORT", "5000")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Build `taxonomy.json` from the guidance (04 §3).

    uv run python -m taxonomy.build          # write taxonomy.json
    uv run python -m taxonomy.build --check  # fail if it's out of date

The guidance is read from the workbench's `data/` folder, or from
`$WORKBENCH_DATA`. Only the built file ships; the server never reads the guidance.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import guidance, overlay

SCHEMA_VERSION = 1

SOURCES = {
    "reference": "reference/Record_Types_and_Abbreviations.md",
    "schema": "guidance/Claim_Summary_Schema.md",
    "overview": "guidance/Reviewer_Role_and_Guidance_Overview.md",
    "pp": "guidance/Medical_Record_Review_PP_Generic_v0_2_comments_addressed.md",
    "supplement": "guidance/PP_Supplement_Intake_and_Claim_Documents.md",
}

OUTPUT = Path(__file__).with_name("taxonomy.json")


def default_data_dir() -> Path:
    if env := os.environ.get("WORKBENCH_DATA"):
        return Path(env)
    # taxonomy/src/taxonomy/build.py -> workbench/
    return Path(__file__).resolve().parents[3] / "data"


def read_sources(data_dir: Path) -> dict[str, str]:
    return {key: (data_dir / rel).read_text(encoding="utf-8") for key, rel in SOURCES.items()}


def build_sections(schema_text: str, overview_text: str) -> list[dict]:
    """The overview's order; the schema copy's sections and subsections; overview-only sections added."""
    schema = guidance.read_schema_sections(schema_text)
    overview = guidance.read_overview_sections(overview_text)
    schema_names = [s["name"] for s in schema]
    missing = [name for name in schema_names if name not in overview]
    if missing:
        raise guidance.GuidanceFormatError(f"overview §2 lacks schema sections {missing}")
    if [name for name in overview if name in schema_names] != schema_names:
        raise guidance.GuidanceFormatError("overview §2 orders the schema's sections differently")
    by_name = {s["name"]: s for s in schema}
    return [by_name.get(name, {"name": name, "subsections": []}) for name in overview]


def build_tag_types(pp_text: str, supplement_text: str, kinds: list[dict]) -> list[dict]:
    types = [*guidance.read_pp_tag_types(pp_text), guidance.read_claim_fact(supplement_text)]
    names = [t["name"] for t in types]
    kind_ids = {k["id"] for k in kinds}

    def check_keys(table: dict, what: str):
        unknown = set(table) - set(names)
        if unknown:
            raise guidance.GuidanceFormatError(
                f"{what} names tag types the guidance lacks: {sorted(unknown)}"
            )

    check_keys(overlay.ALLOWED_KINDS, "ALLOWED_KINDS")
    check_keys(overlay.FIELDS, "FIELDS")
    check_keys(overlay.EXCLUDED_SUBTYPES, "EXCLUDED_SUBTYPES")
    unmapped = set(names) - set(overlay.ALLOWED_KINDS)
    if unmapped:
        raise guidance.GuidanceFormatError(
            f"tag types with no ALLOWED_KINDS entry: {sorted(unmapped)}"
        )

    built = []
    for tag in types:
        name = tag["name"]
        excluded = overlay.EXCLUDED_SUBTYPES.get(name, {})
        subtype_names = [s["name"] for s in tag["subtypes"]]
        stale = set(excluded) - set(subtype_names)
        if stale:
            raise guidance.GuidanceFormatError(
                f"{name}: excluded subtypes the guidance lacks: {sorted(stale)}"
            )
        subtypes = [s for s in tag["subtypes"] if s["name"] not in excluded]
        kept = {s["name"] for s in subtypes}
        allowed = overlay.ALLOWED_KINDS[name]
        if set(allowed) - kind_ids:
            raise guidance.GuidanceFormatError(
                f"{name}: unknown kinds {sorted(set(allowed) - kind_ids)}"
            )
        anchored = name not in overlay.UNANCHORED
        if anchored != bool(allowed):
            raise guidance.GuidanceFormatError(
                f"{name}: an anchored type needs kinds, an unanchored one none"
            )
        fields = overlay.FIELDS.get(name, [])
        for f in fields:
            named = list(f["subtypes"] or [])
            required = f["required"]
            if isinstance(required, dict):
                named += next(iter(required.values()))
            if set(named) - kept:
                raise guidance.GuidanceFormatError(
                    f"{name}.{f['name']}: unknown subtypes {sorted(set(named) - kept)}"
                )
        built.append(
            {
                "name": name,
                "detail": tag["detail"],
                "group": tag["group"],
                "subtypes": subtypes,
                "anchored": anchored,
                "allowed_kinds": allowed,
                "date_required": name in overlay.DATE_REQUIRED,
                "fields": fields,
            }
        )
    return built


def build(data_dir: Path | None = None) -> dict:
    data_dir = data_dir or default_data_dir()
    texts = read_sources(data_dir)
    kinds = guidance.read_kinds(texts["reference"])
    return {
        "schema_version": SCHEMA_VERSION,
        "sources": {
            rel: "sha256:" + hashlib.sha256(texts[key].encode("utf-8")).hexdigest()
            for key, rel in SOURCES.items()
        },
        "kinds": kinds,
        "document_types": guidance.read_document_types(texts["reference"], kinds),
        "tag_types": build_tag_types(texts["pp"], texts["supplement"], kinds),
        "sections": build_sections(texts["schema"], texts["overview"]),
        "indicators": guidance.read_indicators(texts["pp"]),
        "delete_reasons": overlay.DELETE_REASONS,
    }


def render(taxonomy: dict) -> str:
    return json.dumps(taxonomy, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if taxonomy.json is out of date")
    parser.add_argument("--data", type=Path, help="the workbench data folder")
    args = parser.parse_args(argv)
    text = render(build(args.data))
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != text:
            print(
                "taxonomy.json is out of date; run: python -m taxonomy.build",
                file=sys.stderr,
            )
            return 1
        print("taxonomy.json is current")
        return 0
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

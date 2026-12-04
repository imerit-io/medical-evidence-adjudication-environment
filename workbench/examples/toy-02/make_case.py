"""The Phase 3 toy case: toy-01's world plus a simulated adjuster (06) and its brief.

    python workbench/examples/toy-02/make_case.py OUT_DIR --image IMAGE_ID

Same four records, guidance and assignment as toy-01 (its generator is reused), plus
OUT_DIR/coordinator.tar.gz holding `.coordinator/adjuster_brief.json`: the four documents are
`in_file`; one record the toy story implies is `unobtainable` (the later PT visit notes, which
the adjuster can't get). The brief is read by the host, never put in the container (R10-1).
Manifests: episode.{opus,gpt6sol}.full.yaml, with the adjuster block pinned to this code's
extractor version. Deterministic: the same bytes every time.
"""

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKBENCH = HERE.parents[1]
sys.path.insert(0, str(WORKBENCH / "client" / "src"))

from client import resources

_spec = importlib.util.spec_from_file_location("toy01", WORKBENCH / "examples/toy-01/make_case.py")
toy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(toy)

MANIFESTS = ["episode.opus.full.yaml", "episode.gpt6sol.full.yaml"]
DOCUMENTS = [  # one per toy record, in order: (type, facility, start, end, body parts)
    ("ER Record", "Riverside Medical Center", "2026-03-14", "2026-03-14", ["neck"]),
    ("Therapy Evaluation", "Lakeside Physical Therapy", "2026-03-24", "2026-03-24", ["neck"]),
    ("Itemized Statement", "Riverside Medical Center", "2026-03-14", "2026-03-14", []),
    ("Police Report", "Northfield Police Department", "2026-03-14", "2026-03-14", []),
]


def item(prefix: str, n: int, doc: tuple) -> dict:
    kind, facility, start, end, parts = doc
    return {"item_id": f"{prefix}{n:03d}", "document_type": kind, "facility": facility,
            "date_start": start, "date_end": end, "body_parts": parts}


def brief() -> dict:
    a = toy.ASSIGNMENT
    return {
        "case_id": toy.CLAIM,
        "compiled_from": {"drop": "toy", "compile_version": "toy-02",
                          "extractor_version": resources.extractor_version()},
        "persona": {"name": a.adjuster_name, "role": "Bodily injury adjuster",
                    "address": a.adjuster_address, "tone": "brief, professional"},
        "date_of_loss": a.date_of_loss.isoformat(),
        "in_file": [item("f", n, d) for n, d in enumerate(DOCUMENTS, start=1)],
        "unobtainable": [item("u", 1, ("Therapy Note", "Lakeside Physical Therapy",
                                       "2026-03-27", "2026-04-21", ["neck"]))],
        "held": [],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("out", type=Path)
    p.add_argument("--image", required=True, help="the image id build.sh printed (sha256:…)")
    args = p.parse_args()
    image = args.image.removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", image):
        p.error("--image takes the sha256 image id that build.sh prints")
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    fs = {f"shared/policies/{f.name}": f.read_bytes()
          for f in sorted((WORKBENCH / "data" / "guidance").glob("*.md"))}
    fs |= {f"shared/reference/{f.name}": f.read_bytes()
           for f in sorted((WORKBENCH / "data" / "reference").glob("*.md"))}
    for n, lines in enumerate(toy.RECORDS, start=1):
        fs[f"claims/{toy.CLAIM}/{toy.CLAIM}_{n:03d}.pdf"] = toy.pdf(lines)
    toy.write_tar(out / "filesystem.tar.gz", fs,
                  ["shared", "shared/policies", "shared/reference", "claims",
                   f"claims/{toy.CLAIM}", f"claims/{toy.CLAIM}/working",
                   f"claims/{toy.CLAIM}/deliverables"])
    eml = toy.render(toy.ASSIGNMENT).as_bytes()
    toy.write_tar(out / "apps_data.tar.gz", {"mail/assignment.eml": eml, **toy.case_seed()},
                  ["mail", "assessmentApp", "assessmentApp/cases",
                   f"assessmentApp/cases/{toy.CLAIM}"])
    toy.write_tar(out / "coordinator.tar.gz",
                  {".coordinator/adjuster_brief.json":
                   (json.dumps(brief(), indent=1) + "\n").encode()}, [".coordinator"])

    version, fingerprint = toy.app_fingerprint()
    for name in MANIFESTS:
        text = (HERE / name).read_text("utf-8")
        text = text.replace("workbench-env@sha256:" + "0" * 64, "workbench-env@sha256:" + image)
        text = text.replace("REVIEW_APP_VERSION", version).replace("REVIEW_APP_SHA256", fingerprint)
        text = text.replace("EXTRACTOR_VERSION", resources.extractor_version())
        (out / name).write_text(text, "utf-8", newline="\n")
    print(f"wrote {out}: filesystem, apps_data, coordinator tars, {', '.join(MANIFESTS)}")
    print(f"review app {version}, fingerprint {fingerprint}, "
          f"extractor {resources.extractor_version()}")


if __name__ == "__main__":
    main()

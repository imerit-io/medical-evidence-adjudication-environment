"""The Phase 1 toy case: a small world shaped as 03 says, and its two episode manifests.

    python workbench/examples/toy-01/make_case.py OUT_DIR --image IMAGE_ID

Writes OUT_DIR/filesystem.tar.gz, OUT_DIR/apps_data.tar.gz and, from the
manifests beside this script, the four episode manifests with the environment
image pinned to IMAGE_ID (what workbench/docker/env/build.sh prints):
episode.{opus,gpt6sol}.yaml on the office environment's five servers (Phase 1),
and episode.{opus,gpt6sol}.full.yaml with the review app (Phase 2), whose
`review_app` pin is the version and fingerprint of workbench/assessment.
Deterministic: the same bytes every time.

The apps_data tar seeds both stores: the mail with the assignment, and the
review app's case with identity only (04 §8); a Phase 1 run leaves the second
unused.

The toy isn't a compiled case (02): four short stand-in records of a made-up
claim, the real guidance, and the assignment email from compile's template.
It checks the plumbing, not the review: nothing here is graded.
"""

import argparse
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
from datetime import UTC, date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKBENCH = HERE.parents[1]
sys.path.insert(0, str(WORKBENCH / "compile" / "src"))

from compile.assignment import Assignment, render

CLAIM = "TOY-2026-0001"
ASSIGNMENT = Assignment(
    claim_id=CLAIM,
    claimant="Jordan Avery",
    date_of_loss=date(2026, 3, 14),
    adjuster_name="Sam Okafor",
    adjuster_address="sokafor@carrier.example",
    sent_at=datetime(2026, 6, 2, 9, 0, tzinfo=UTC),
)
# Shuffled, neutral names, as compile would write them (03 §2.2).
RECORDS = [
    [
        "Riverside Medical Center - Emergency Department",
        "Patient: Jordan Avery    DOB: 1984-07-22    Date of service: 03/14/2026",
        "Chief complaint: neck pain after a rear-end motor vehicle collision today.",
        "Exam: tenderness over the cervical paraspinal muscles; neuro intact.",
        "Imaging: cervical spine X-ray, no fracture.",
        "Assessment: cervical strain (S16.1XXA).",
        "Plan: ibuprofen 600 mg, follow up with primary care in one week.",
    ],
    [
        "Lakeside Physical Therapy - Initial Evaluation",
        "Patient: Jordan Avery    Date of service: 03/24/2026",
        "Referred for neck pain following a motor vehicle collision on 03/14/2026.",
        "Cervical rotation limited to 50 degrees left, 55 right. Pain 6/10.",
        "Plan: 2 visits a week for 4 weeks; home exercise program.",
    ],
    [
        "Riverside Medical Center - Itemized Statement",
        "Patient: Jordan Avery    Account 55-1042",
        "03/14/2026  99284  ED visit, moderate severity     $1,240.00",
        "03/14/2026  72040  X-ray cervical spine, 2-3 views   $310.00",
        "Total charges: $1,550.00",
    ],
    [
        "Northfield Police Department - Traffic Collision Report",
        "Date: 03/14/2026   Location: Route 9 at Elm Street",
        "Vehicle 1 (Avery) stopped at a red light was struck from behind by Vehicle 2.",
        "No injuries reported at the scene; driver 1 later went to the emergency department.",
    ],
]


def pdf(lines: list[str]) -> bytes:
    """A one-page PDF with a few lines of text and a correct xref table."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text = " ".join(f"({esc(line)}) Tj T*" for line in lines)
    stream = f"BT /F1 11 Tf 14 TL 72 720 Td {text} ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ),
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")  # BytesIO(data) would write over it from 0
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % n + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1))
    out.write(b"startxref\n%d\n%%%%EOF\n" % xref)
    return out.getvalue()


MANIFESTS = ["episode.opus.yaml", "episode.gpt6sol.yaml",
             "episode.opus.full.yaml", "episode.gpt6sol.full.yaml"]
ASSESSMENT = WORKBENCH / "assessment" / "src" / "assessment"
TAXONOMY = WORKBENCH / "taxonomy" / "src" / "taxonomy"


def app_fingerprint() -> tuple[str, str]:
    """The review app's version and the sha256 of its sources, as `assessment --fingerprint`."""
    version = re.search(r'__version__ = "([^"]+)"',
                        (ASSESSMENT / "__init__.py").read_text("utf-8"))[1]
    h = hashlib.sha256()
    for name, root in (("assessment", ASSESSMENT), ("taxonomy", TAXONOMY)):
        for f in sorted(p for p in root.rglob("*")
                        if p.is_file() and p.suffix in (".py", ".json")
                        and "__pycache__" not in p.parts):
            h.update(f"{name}/{f.relative_to(root).as_posix()}".encode() + b"\0")
            h.update(f.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return version, h.hexdigest()


def case_seed() -> dict[str, bytes]:
    """The review app's state for the claim, identity only (04 §2.1, §8)."""
    case = {"case_id": CLAIM, "claimant": {"name": ASSIGNMENT.claimant},
            "date_of_loss": ASSIGNMENT.date_of_loss.isoformat(), "version": 1,
            "submissions": []}
    root = f"assessmentApp/cases/{CLAIM}"
    seed = {f"{root}/case.json": (json.dumps(case, indent=1) + "\n").encode()}
    seed |= {f"{root}/{name}": b"[]\n"
             for name in ("index.json", "tags.json", "links.json", "entries.json")}
    seed[f"{root}/events.jsonl"] = b""
    return seed


def write_tar(path: Path, files: dict[str, bytes], dirs: list[str]) -> None:
    """A gzip tar with fixed times and owners, so the bytes are the same every run."""
    with (open(path, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
          tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar):
        for d in dirs:
            info = tarfile.TarInfo(d)
            info.type, info.mode = tarfile.DIRTYPE, 0o755
            tar.addfile(info)
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("out", type=Path)
    p.add_argument("--image", required=True,
                   help="the image id build.sh printed (sha256:…)")
    args = p.parse_args()
    image = args.image.removeprefix("sha256:")
    if not re.fullmatch(r"[0-9a-f]{64}", image):
        p.error("--image takes the sha256 image id that build.sh prints")
    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    fs = {
        f"shared/policies/{f.name}": f.read_bytes()
        for f in sorted((WORKBENCH / "data" / "guidance").glob("*.md"))
    }
    fs |= {
        f"shared/reference/{f.name}": f.read_bytes()
        for f in sorted((WORKBENCH / "data" / "reference").glob("*.md"))
    }
    for n, lines in enumerate(RECORDS, start=1):
        fs[f"claims/{CLAIM}/{CLAIM}_{n:03d}.pdf"] = pdf(lines)
    write_tar(out / "filesystem.tar.gz", fs,
              ["shared", "shared/policies", "shared/reference", "claims", f"claims/{CLAIM}",
               f"claims/{CLAIM}/working", f"claims/{CLAIM}/deliverables"])
    # One .eml: the mail server appends sent mail to the first .mbox, else sent.mbox.
    eml = render(ASSIGNMENT).as_bytes()
    write_tar(out / "apps_data.tar.gz", {"mail/assignment.eml": eml, **case_seed()},
              ["mail", "assessmentApp", "assessmentApp/cases", f"assessmentApp/cases/{CLAIM}"])

    version, fingerprint = app_fingerprint()
    for name in MANIFESTS:
        text = (HERE / name).read_text("utf-8")
        text = text.replace("workbench-env@sha256:" + "0" * 64, "workbench-env@sha256:" + image)
        text = text.replace("REVIEW_APP_VERSION", version)
        text = text.replace("REVIEW_APP_SHA256", fingerprint)
        (out / name).write_text(text, "utf-8", newline="\n")
    print(f"wrote {out}: filesystem.tar.gz, apps_data.tar.gz, {', '.join(MANIFESTS)}")
    print(f"review app {version}, fingerprint {fingerprint}")

if __name__ == "__main__":
    main()

"""The world invariants a run checks on the case tars before it starts (03 §7, 07 §3 step 1).

Only the structural ones, which the tars alone decide:

1. `/shared/policies/` and `/shared/reference/` hold exactly the pinned guidance
   files, each at its pinned hash.
2. The claim folder holds only `<claim_id>_<NNN>.pdf` files, numbered 001 up
   without gaps, plus `working/` and `deliverables/`, both empty.
5. The mail store holds exactly the assignment message, and the review app's
   store, when seeded, exactly the claim's case with identity only (04 §8).
8. Names under `/claims` are ASCII without spaces.

3, 4, 6 and 7 need the drop and the answer side; compile runs them (02 step 9).
"""

import hashlib
import json
import re
import tarfile
from email import message_from_bytes
from email.policy import default
from pathlib import Path, PurePosixPath


class WorldError(ValueError):
    """The case tars break a world invariant."""


def read_tar(path: str | Path) -> tuple[dict[str, bytes], set[str]]:
    """Files (name -> bytes) and directories in a tar, names relative and without `./`."""
    files: dict[str, bytes] = {}
    dirs: set[str] = set()
    with tarfile.open(path, "r:*") as tar:
        for m in tar.getmembers():
            name = str(PurePosixPath(m.name.lstrip("/")))
            if name in (".", ""):
                continue
            if m.isdir():
                dirs.add(name)
            elif m.isfile():
                files[name] = tar.extractfile(m).read()
            else:
                raise WorldError(f"{path}: {name} is neither a file nor a folder")
    for name in files:  # parents of every file are folders too
        for parent in PurePosixPath(name).parents:
            if str(parent) != ".":
                dirs.add(str(parent))
    return files, dirs


def sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def assignment_id(claim_id: str) -> str:
    """The assignment's Message-ID (03 §3), as compile.assignment writes it."""
    return f"<assign-{claim_id}@carrier.example>"


def check_filesystem(files: dict[str, bytes], dirs: set[str], claim_id: str,
                     guidance: dict[str, str]) -> list[str]:
    problems = []
    # 1. The guidance and the reference, exactly, at their pinned hashes.
    shared = {n: d for n, d in files.items() if n.startswith("shared/")}
    by_name: dict[str, str] = {}
    for name in shared:
        parent, base = str(PurePosixPath(name).parent), PurePosixPath(name).name
        if parent not in ("shared/policies", "shared/reference"):
            problems.append(f"1: {name} is outside shared/policies/ and shared/reference/")
        elif base in by_name:
            problems.append(f"1: {base} is in both {by_name[base]} and {parent}")
        else:
            by_name[base] = parent
    for base in sorted(set(guidance) - set(by_name)):
        problems.append(f"1: pinned guidance file {base} is missing")
    for base in sorted(set(by_name) - set(guidance)):
        problems.append(f"1: {by_name[base]}/{base} isn't pinned in the manifest's guidance")
    for base, parent in sorted(by_name.items()):
        if base in guidance and sha256(shared[f"{parent}/{base}"]) != guidance[base]:
            problems.append(f"1: {parent}/{base} doesn't match its pinned hash")

    # Nothing but shared/ and claims/ at the top.
    for name in sorted(set(files) | dirs):
        top = PurePosixPath(name).parts[0]
        if top not in ("shared", "claims"):
            problems.append(f"top level: {name} is neither under shared/ nor claims/")
            break

    # 2. One claim folder, with only the numbered PDFs and two empty folders.
    folder = f"claims/{claim_id}"
    if folder not in dirs:
        problems.append(f"2: no claim folder {folder}/")
    others = sorted({PurePosixPath(n).parts[1] for n in set(files) | dirs
                     if n.startswith("claims/") and len(PurePosixPath(n).parts) > 1}
                    - {claim_id})
    if others:
        problems.append(f"2: claims/ holds more than the claim: {', '.join(others)}")
    pdf = re.compile(rf"^{re.escape(claim_id)}_(\d{{3}})\.pdf$")
    numbers = []
    for name in sorted(n for n in files if n.startswith(folder + "/")):
        rel = name[len(folder) + 1:]
        if m := pdf.match(rel):
            numbers.append(int(m.group(1)))
        elif rel.split("/")[0] in ("working", "deliverables"):
            problems.append(f"2: {name}: {rel.split('/')[0]}/ must start empty")
        else:
            problems.append(f"2: {name} isn't a <claim_id>_<NNN>.pdf document")
    for d in sorted(dirs):
        if d.startswith(folder + "/") and d[len(folder) + 1:] not in ("working", "deliverables"):
            problems.append(f"2: {d}/ is an unexpected folder")
    for d in ("working", "deliverables"):
        if f"{folder}/{d}" not in dirs:
            problems.append(f"2: no {folder}/{d}/")
    if not numbers:
        problems.append(f"2: {folder}/ holds no documents")
    elif sorted(numbers) != list(range(1, len(numbers) + 1)):
        problems.append(f"2: documents aren't numbered 001..{len(numbers):03d} without gaps")

    # 8. ASCII names without spaces under claims/.
    for name in sorted(set(files) | dirs):
        if name.startswith("claims") and (not name.isascii() or " " in name):
            problems.append(f"8: {name!r} isn't ASCII without spaces")
    return problems


APP_LISTS = ("index.json", "tags.json", "links.json", "entries.json")


def check_app_seed(files: dict[str, bytes], claim_id: str) -> list[str]:
    """The review app's seed: case.json with identity only, the rest empty (04 §2.1, §8)."""
    root = f"assessmentApp/cases/{claim_id}/"
    app = {n for n in files if n.startswith("assessmentApp/")}
    expected = {root + n for n in ("case.json", "events.jsonl", *APP_LISTS)}
    problems = [f"5: {n} isn't part of the claim's seed" for n in sorted(app - expected)]
    problems += [f"5: the review app's seed has no {n}" for n in sorted(expected - app)]
    if problems:
        return problems
    try:
        case = json.loads(files[root + "case.json"])
        lists = [json.loads(files[root + n]) for n in APP_LISTS]
    except ValueError as exc:
        return [f"5: the review app's seed doesn't parse: {exc}"]
    if case.get("case_id") != claim_id or case.get("version") != 1 or case.get("submissions"):
        problems.append(f"5: {root}case.json isn't this claim's identity at version 1, "
                        "with no submissions")
    if any(lists) or files[root + "events.jsonl"].strip():
        problems.append(f"5: the review app's seed must start empty ({root})")
    return problems


def check_apps_data(files: dict[str, bytes], claim_id: str) -> list[str]:
    # 5. The mail store holds the assignment and nothing else.
    problems = [f"5: {n} is neither in mail/ nor assessmentApp/" for n in sorted(files)
                if PurePosixPath(n).parts[0] not in ("mail", "assessmentApp")]
    if any(n.startswith("assessmentApp/") for n in files):
        problems += check_app_seed(files, claim_id)
    mail = sorted(n for n in files if n.startswith("mail/"))
    if len(mail) != 1 or not mail[0].endswith(".eml"):
        # One .eml: the mail server writes to the first .mbox it finds, so a
        # seeded .mbox would take the agent's sent mail too.
        return problems + [f"5: the mail store must hold exactly one .eml, the assignment; it holds {mail}"]
    msg = message_from_bytes(files[mail[0]], policy=default)
    if msg["Message-ID"] != assignment_id(claim_id):
        problems.append(f"5: {mail[0]} has Message-ID {msg['Message-ID']}, "
                        f"not the assignment's {assignment_id(claim_id)}")
    return problems


def check(filesystem_tar: str | Path, apps_data_tar: str | Path, claim_id: str,
          guidance: dict[str, str]) -> dict[str, str]:
    """Run the invariants; return the hashes of the protected files, or raise WorldError.

    The hashes cover the guidance, the reference and every original document,
    keyed by their path under /filesystem (03 §6, detection).
    """
    fs_files, fs_dirs = read_tar(filesystem_tar)
    apps_files, _ = read_tar(apps_data_tar)
    problems = check_filesystem(fs_files, fs_dirs, claim_id, guidance)
    problems += check_apps_data(apps_files, claim_id)
    if problems:
        raise WorldError("the world breaks its invariants (03 §7):\n  " + "\n  ".join(problems))
    return protected_hashes(fs_files, claim_id)


def protected_hashes(files: dict[str, bytes], claim_id: str) -> dict[str, str]:
    """Hashes of what nobody may change: shared/ and the claim folder's top-level files."""
    folder = f"claims/{claim_id}/"
    return {
        n: sha256(d)
        for n, d in sorted(files.items())
        if n.startswith("shared/") or (n.startswith(folder) and "/" not in n[len(folder):])
    }

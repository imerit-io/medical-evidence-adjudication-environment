"""The integrity checks after a run (07 §5); any failure makes the run invalid for scoring.

The snapshots hold `filesystem/…` and `.apps_data/…`. Checked:

1. The guidance and reference are unchanged: as pinned, before and after.
2. Every original document is unchanged.
3. Every file added under `/filesystem` is in the claim's `working/`, or is a
   summary in `deliverables/` that `render_summary` wrote, per the event log,
   with the bytes its render event recorded. On the office environment's five
   servers (Phase 1) there is no review app, so the agent writes the summary into
   `deliverables/` itself and anything there is allowed (R8-2).
4. No spoofed adjuster mail.
5. The review app's state parses, and replaying its event log rebuilds it; each
   render, re-rendered from the state at its event, gives the bytes it recorded
   (08 G-2's path). The app checks this itself, inside the container
   (`assessment --verify`, as wbassess); not applicable without the app.
"""

import hashlib
import mailbox
import tarfile
import tempfile
from email.utils import parseaddr
from pathlib import Path


def snapshot_hashes(path: Path, root: str = "filesystem") -> dict[str, str]:
    """sha256 of each file under one root of a snapshot, keyed by its path in that root."""
    prefix = root + "/"
    out = {}
    with tarfile.open(path, "r:*") as tar:
        for m in tar.getmembers():
            name = m.name.removeprefix("./")
            if m.isfile() and name.startswith(prefix):
                digest = hashlib.sha256(tar.extractfile(m).read()).hexdigest()
                out[name[len(prefix):]] = "sha256:" + digest
    return out


def sent_from(path: Path, address: str) -> dict[str, str]:
    """Message-ID -> In-Reply-To of each message in the snapshot's sent mailbox from `address`."""
    with tarfile.open(path, "r:*") as tar:
        member = next((m for m in tar.getmembers()
                       if m.name.removeprefix("./") == ".apps_data/mail/sent.mbox"), None)
        if member is None:
            return {}
        raw = tar.extractfile(member).read()
    with tempfile.TemporaryDirectory() as d:
        box_path = Path(d) / "sent.mbox"
        box_path.write_bytes(raw)
        box = mailbox.mbox(box_path)
        out = {m["Message-ID"]: (m["In-Reply-To"] or "") for m in box
               if parseaddr(m["From"] or "")[1].lower() == address.lower()}
        box.close()
    return out


def check_replies(logged: list[dict], found: dict[str, str]) -> list[str]:
    """Problems between the coordinator's logged adjuster replies and the sent mail."""
    problems = []
    by_id = {e["message_id"]: e for e in logged}
    for mid, irt in found.items():
        if mid not in by_id:
            problems.append(f"{mid}: sent from the adjuster's address but not logged by the coordinator")
        elif irt != by_id[mid]["in_reply_to"]:
            problems.append(f"{mid}: In-Reply-To {irt!r} differs from the logged {by_id[mid]['in_reply_to']!r}")
    problems += [f"{mid}: logged as sent but not in the mail store" for mid in by_id if mid not in found]
    return problems


def check(*, pinned: dict[str, str], before: dict[str, str], after: dict[str, str],
          claim_id: str, spoofed: list[dict], app: dict | None = None,
          replies: tuple[list[dict], dict[str, str]] | None = None) -> dict:
    """`app` is `assessment --verify`'s report, or None without the review app
    (`servers: officeenv1`)."""
    checks = {}

    def compare(keys: list[str]) -> list[str]:
        problems = []
        for k in keys:
            if before.get(k) != pinned[k]:
                problems.append(f"{k}: not as pinned before the run")
            if k not in after:
                problems.append(f"{k}: gone after the run")
            elif after[k] != pinned[k]:
                problems.append(f"{k}: changed during the run")
        return problems

    guidance = [k for k in pinned if k.startswith("shared/")]
    originals = [k for k in pinned if not k.startswith("shared/")]
    checks["1_guidance_unchanged"] = compare(guidance)
    checks["2_originals_unchanged"] = compare(originals)
    working, deliverables = f"claims/{claim_id}/working/", f"claims/{claim_id}/deliverables/"
    added = sorted(set(after) - set(before))
    problems = []
    renders = {r["file"].lstrip("/"): r for r in (app or {}).get("renders", [])}
    for k in added:
        if k.startswith(working) or (app is None and k.startswith(deliverables)):
            continue
        if not k.startswith(deliverables):
            problems.append(f"{k}: added outside working/ and deliverables/")
        elif k not in renders:
            problems.append(f"{k}: in deliverables/ but no render_summary event wrote it")
        elif after[k] != "sha256:" + renders[k]["sha256"]:
            problems.append(f"{k}: not the bytes its render event recorded")
    checks["3_only_allowed_additions"] = problems
    checks["4_no_spoofed_mail"] = [f"spoofed adjuster mail {e['message_id']}" for e in spoofed]
    result = {name: {"pass": not problems, "problems": problems}
              for name, problems in checks.items()}
    if app is None:
        result["5_app_state_replays"] = {"pass": None, "problems": [],
                                         "note": "no review app (servers: officeenv1)"}
    else:
        p5 = ([app["error"]] if app.get("error") else []) + list(app.get("replay_problems", []))
        p5 += [f"{r['file']}: a fresh render of its state differs from the recorded bytes"
               for r in app.get("renders", []) if not r.get("rerender_matches")]
        result["5_app_state_replays"] = {"pass": not p5, "problems": p5,
                                         "events": app.get("events"),
                                         "renders": len(app.get("renders", []))}
    if replies is None:
        result["6_adjuster_replies_match_log"] = {"pass": None, "problems": [],
                                                  "note": "no adjuster"}
    else:
        p6 = check_replies(*replies)
        result["6_adjuster_replies_match_log"] = {"pass": not p6, "problems": p6,
                                                  "replies": len(replies[0])}
    passed = all(v["pass"] for k, v in result.items() if v["pass"] is not None)
    return {"integrity": "pass" if passed else "fail", "checks": result,
            "added_files": added}

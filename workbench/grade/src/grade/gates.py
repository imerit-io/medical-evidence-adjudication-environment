"""G-1 (integrity) and G-2 (the delivered files are the app's renders)."""

from __future__ import annotations

import hashlib

from .inputs import Results


def g1(res: Results) -> tuple[str, list[str]]:
    if res.result.get("integrity") == "pass":
        return "pass", []
    problems = [f"{name}: {p}" for name, c in (res.integrity.get("checks") or {}).items()
                if not c.get("pass") for p in (c.get("problems") or ["failed"])]
    return "fail", problems or ["integrity is not pass"]


def g2(res: Results, renders: list[dict]) -> tuple[str, list[str]]:
    """Every attached render's bytes match its render event, and the app state replays (check 5).

    Uses check 5's pass flag, not its problem text.
    """
    if not renders:
        return "fail", ["no attached file is a render of the review app"]
    problems = []
    for r in renders:
        raw = res.snapshot.claim_file(r["file"])
        if raw is None:
            problems.append(f"{r['file']}: not in after.tar.gz")
        elif hashlib.sha256(raw).hexdigest() != r.get("sha256"):
            problems.append(f"{r['file']}: sha256 differs from its render event")
    c5 = (res.integrity.get("checks") or {}).get("5_app_state_replays") or {}
    if not c5.get("pass"):
        problems.append("integrity check 5_app_state_replays failed")
    return ("fail" if problems else "pass"), problems

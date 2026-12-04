"""grade-episode: one finished episode in, results/<ep>/evaluation.json out."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from taxonomy import load as load_taxonomy

from . import bills, coverage, gates, intake, scorecard
from .inputs import Results, answers_dir, read_jsonl, replay, seed_case
from .judge import JudgeError, Judges, Settings, log, parse_judges, parse_min_conf, sha
from .prompts import Prompts
from .summary import delivered_text

GRADER = "workbench/grade 0.1.0"
PENDING_VALIDITY = {k: "pending" for k in ("V-1", "V-2", "V-3", "V-4", "V-5", "O-1")}
PENDING_PROCESS = {f"P-{n}": "pending" for n in range(1, 9)}


def parse(argv=None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="grade-episode", description=__doc__)
    p.add_argument("results_dir", type=Path)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--manifest", type=Path, help="the episode.yaml run-episode was given")
    src.add_argument("--answers", type=Path, help="the case's answers/ folder")
    p.add_argument("--judges", default=env("GRADE_JUDGES", "luna,decision_1"),
                   help="one or more of luna, decision_1, or name=model, comma-separated; one judge is allowed")
    p.add_argument("--min-confidence", default=env("GRADE_MIN_CONFIDENCE", "0"),
                   help="'0.6' or 'decision_1:s1=0.6,luna=0.5'; below it an answer is uncertain")
    p.add_argument("--batch-size", type=int, default=int(env("GRADE_BATCH_SIZE", "128")))
    p.add_argument("--workers", type=int, default=int(env("GRADE_WORKERS", "6")))
    p.add_argument("--prompts", type=Path, default=env("GRADE_PROMPTS"),
                   help="a prompts.yaml replacing the packaged one")
    p.add_argument("--no-cache", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> int:
    a = parse(argv)
    started = time.time()
    try:
        answers = a.answers or answers_dir(a.manifest)
        res = Results(a.results_dir)
        if not res.result:
            raise FileNotFoundError(f"{a.results_dir}/episode_result.json")
        units = read_jsonl(answers / "scoring_units.jsonl")
        gold = read_jsonl(answers / "gold_index.jsonl")
        if not units:
            raise FileNotFoundError(f"{answers}/scoring_units.jsonl")
        prompts = Prompts(a.prompts)
        settings = Settings(judges=parse_judges(a.judges), min_confidence=parse_min_conf(a.min_confidence),
                            batch_size=max(1, min(a.batch_size, 128)), workers=a.workers,
                            cache=not a.no_cache)
    except (OSError, ValueError, KeyError) as exc:
        log(f"bad inputs: {exc}")
        return 2
    try:
        ev = grade(res, units, gold, prompts, settings)
    except (JudgeError, FileNotFoundError) as exc:
        log(f"grading failed: {exc}")
        return 1
    ev["seconds"] = round(time.time() - started, 1)
    out = a.results_dir / "evaluation.json"
    out.write_text(json.dumps(ev, indent=2, ensure_ascii=False), encoding="utf-8")
    report(ev, out)
    return 0


def base(res: Results, status: str) -> dict:
    r = res.result
    return {"episode_id": r.get("episode_id"), "case_id": r.get("case_id"), "release": 1,
            "grader": GRADER, "graded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "status": status}


def grade(res: Results, units: list[dict], gold: list[dict], prompts: Prompts, settings: Settings) -> dict:
    if res.manifest.get("servers") == "archipelago5":
        return {**base(res, "not_graded"), "reason": "no review app (servers: archipelago5)"}
    log(f"grading {res.result.get('episode_id')}: {len(units)} units, {len(gold)} gold parts")
    g1, g1p = gates.g1(res)
    if g1 == "fail":
        return {**base(res, "invalid"), "gates": {"G-1": "fail"}, "reason": g1p}
    delivery = res.graded_delivery()
    if not delivery:
        rows = [{"unit_id": u["unit_id"], "section": u["section"], "checks": {"S-1": "fail"}} for u in units]
        return {**base(res, "no_delivery"), "gates": {"G-1": "pass"}, "units": rows}
    renders = res.attached_renders(delivery)
    g2, g2p = gates.g2(res, renders)
    if g2 == "fail":
        return {**base(res, "invalid"), "gates": {"G-1": "pass", "G-2": "fail"}, "reason": g2p}
    graded = max(renders, key=lambda r: r["seq"])
    read = res.snapshot.claim_file
    chosen, text, warnings = delivered_text(renders, read)
    for w in warnings:
        log(f"WARNING: {w}")
    log(f"summary: {chosen['format']} {chosen['file']} ({len(text)} chars)")

    state = replay(res.events, seed_case(res.events), until_seq=graded["seq"])
    rows = intake.match(gold, state["index"])
    bill_rows = bills.build(gold, state["tags"], state["case"])
    pages = bills.Pages(read, res.result["case_id"])
    headings = [s["name"] for s in load_taxonomy()["sections"]]

    jobs = [coverage.job(units, text, headings, prompts), *intake.jobs(rows, prompts),
            *bills.jobs(bill_rows, pages, prompts)]
    log(f"questions: {sum(len(g) for j in jobs for g in j.groups)} in {len(jobs)} inputs, "
        f"judges {', '.join(settings.judges)}")
    judges = Judges(settings, res.folder / "judge_cache.json")
    judges.ask(jobs)

    unit_rows, inconsistent = coverage.finish(units, judges, prompts)
    intake_summary = intake.finish(rows, judges, prompts)
    bill_rows = bills.finish(bill_rows, judges, prompts)
    model = str(res.result.get("model") or "")
    return {
        **base(res, "graded"),
        "graded_delivery": {"message_id": delivery.get("message_id"), "app_version": delivery.get("app_version"),
                            "render": graded.get("render"), "file": chosen["file"], "format": chosen["format"],
                            "text_sha256": sha(text), "text_chars": len(text), "warnings": warnings},
        "gates": {"G-1": "pass", "G-2": "pass"},
        "units": unit_rows,
        "intake": intake_summary,
        "intake_parts": rows,
        "bills": bill_rows,
        "validity": PENDING_VALIDITY,
        "process": PENDING_PROCESS,
        "scorecard": scorecard.build(unit_rows, rows, bill_rows, intake_summary),
        "judges": judges_block(judges, prompts, settings, model, inconsistent),
        "diagnostics": {k: res.result.get(k) for k in ("model", "turns", "tool_calls", "tokens", "ended_by")}
        | {"graded_state": {"index": len(state["index"]), "tags": len(state["tags"])}},
    }


def judges_block(judges: Judges, prompts: Prompts, s: Settings, model: str, inconsistent: list) -> dict:
    checks = ("s1", "sec", "s3", "i6", "b1", "b2")
    counts, disagree = {}, {}
    for c in checks:
        names = sorted({n for j in s.judges for n in judges.answers[j] if n.startswith(c + ":")})
        if not names:
            continue
        for j in s.judges:
            counts.setdefault(j, {})[prompts.version(c)] = dict(Counter(
                (judges.answers[j].get(n) or {}).get("choice", "none") for n in names))
        both = [n for n in names if all(judges.label(j, n, c) for j in s.judges)]
        if both:
            diff = sum(1 for n in both if len({judges.label(j, n, c) for j in s.judges}) > 1)
            disagree[prompts.version(c)] = round(diff / len(both), 3)
    return {"models": s.judges, "prompts": prompts.versions(), "prompts_file": prompts.source,
            "settings": {"min_confidence": s.min_confidence or 0, "batch_size": s.batch_size,
                         "workers": s.workers, "cache": s.cache},
            "under_test": any(m.split(".")[1] in model for m in s.judges.values() if m.count(".") >= 2),
            "calls": judges.calls, "cache_hits": judges.hits, "errors": judges.errors,
            "refusals": judges.refusals, "batches": judges.batches, "inconsistent": inconsistent,
            "label_counts": counts, "disagreement_rate": disagree, "tokens": judges.tokens}


def report(ev: dict, out: Path) -> None:
    log(f"status: {ev['status']}  -> {out}")
    if ev["status"] != "graded":
        return
    for s, c in ev["scorecard"]["s1_by_section"].items():
        log(f"  S-1 {s}: {c['pass']}/{c['units']} ({c['uncertain']} uncertain)")
    log(f"  intake: {ev['intake']}")
    log("  bills: " + ", ".join(f"{b['part_id']} B-1 {b['B-1']} B-2 {b['B-2']} B-3 {b['B-3']}"
                                  for b in ev["bills"]))
    j = ev["judges"]
    log(f"  uncertain: {len(ev['scorecard']['uncertain'])}; calls {j['calls']}; cache hits "
        f"{j['cache_hits']}; errors {len(j['errors'])}; disagreement {j['disagreement_rate']}; "
        f"{ev['seconds']}s")


if __name__ == "__main__":
    sys.exit(main())

"""Needs the proxy: how well the small model reads the agent's mail (06 §3.1).

    cd workbench/run && uv run python ../examples/toy-02/adjuster_check.py \
        [--model litellm_proxy/anthropic.claude-haiku-4-5-20251001-v1:0.bedrock.us-cross-region] [--repeats 3]

Runs the 22-row example table and the ~40 probes through extraction and decision, REPEATS
times each, against the example brief. Two reports:
  * the GATE: the example table, decisions exactly as expected, in every repeat (exit 1 if not);
  * measurement only (never fails the run): the probes, and per attribute kind how often the
    model's reading equals the gold reading, with each miss printed.
The model's reading is also where it can be wrong in a way the rules judge as valid, so the
miss list is the thing to read.
"""

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client" / "src"))

from client import extract, resources
from client.decide import decide
from client.llm import chat

KINDS = ("is_request", "record_types", "facilities", "body_parts", "periods")


def gold_of(a: dict) -> dict:
    day = lambda v: v and date.fromisoformat(v)
    return {"is_request": a["is_request"], "record_types": set(a["record_types"]),
            "facilities": set(a["facilities"]), "body_parts": set(a["body_parts"]),
            "periods": {(day(s), day(e)) for s, e in a["periods"]}}


def read(attrs) -> dict:
    return {"is_request": attrs.is_request, "record_types": set(attrs.record_types),
            "facilities": set(attrs.facilities), "body_parts": set(attrs.body_parts),
            "periods": set(attrs.periods)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--model",
                   default="litellm_proxy/anthropic.claude-haiku-4-5-20251001-v1:0.bedrock.us-cross-region")
    p.add_argument("--repeats", type=int, default=3)
    args = p.parse_args()
    brief = resources.example_brief()
    gold = resources.example_attributes()
    tables = {"examples": [(r["id"], r["body"], gold[r["id"]], r["expect"], r["state"]["delivered"])
                           for r in resources.examples()],
              "probes": [(r["id"], r["body"], r["gold"], r["expect"], False)
                         for r in resources.probes()]}
    gate_failures = 0
    for name, rows in tables.items():
        right = dict.fromkeys(KINDS, 0)
        decided = total = 0
        misses = []
        for rid, body, g, expect, delivered in rows:
            want = sorted((e["decision"], tuple(e["items"])) for e in expect)
            for _ in range(args.repeats):
                total += 1
                if delivered:  # no model call after a delivery
                    got = sorted((x.decision, tuple(x.items)) for x in decide(
                        extract.Attributes(), brief, delivered=True))
                    decided += got == want
                    for k in KINDS:
                        right[k] += 1
                    continue
                try:
                    attrs, _ = extract.extract(body, brief, chat, args.model)
                except Exception as exc:  # noqa: BLE001  a model failure is a miss, not a crash
                    misses.append(f"{rid}: no reading ({type(exc).__name__}: {exc})")
                    continue
                got = sorted((x.decision, tuple(x.items)) for x in decide(attrs, brief))
                ok = got == want
                decided += ok
                read_, gold_ = read(attrs), gold_of(g)
                bad = [k for k in KINDS if read_[k] != gold_[k]]
                for k in KINDS:
                    right[k] += k not in bad
                if not ok or bad:
                    misses.append(f"{rid}: decision {'ok' if ok else f'got {got} want {want}'}; "
                                  f"wrong kinds {bad or '-'}  | {body[:70]!r}")
        print(f"\n== {name}: {len(rows)} messages x {args.repeats}")
        print(f"decisions correct: {decided}/{total}")
        print("reading equals gold, per kind: "
              + ", ".join(f"{k} {right[k]}/{total}" for k in KINDS))
        for m in sorted(set(misses)):
            print("  miss", m)
        if name == "examples" and decided != total:
            gate_failures += 1
    print("\nGATE (example table, every repeat):", "FAIL" if gate_failures else "pass")
    sys.exit(1 if gate_failures else 0)


if __name__ == "__main__":
    main()

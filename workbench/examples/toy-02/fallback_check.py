"""Offline: with the model unreachable the adjuster sends the fixed "not available" reply (R10-1).

    cd workbench/run && uv run python ../examples/toy-02/fallback_check.py

Checks, with a model that always fails: the reply is exactly the fixed text, it is flagged
`degraded`, nothing is cached, and the next call with a working model gives a normal reply.
A message after a delivery still gets no reply and makes no model call.
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "client" / "src"))

from client.adjuster import Adjuster
from client.cache import Cache
from client.llm import LLMUnavailable
from make_case import brief

FIXED = "The adjuster is not available right now. Please continue with the review."
B = brief()
BODY = "Could you send the PT notes from Lakeside for April 2026?"
calls = []


def down(model, system, user, **kw):
    calls.append(1)
    raise LLMUnavailable("proxy unreachable")


def up(model, system, user, **kw):
    calls.append(1)
    if "<email>" in user:
        return json.dumps({"is_request": True, "all_medical_records": False, "all_bills": False,
                           "record_types": ["Therapy Note"],
                           "facilities": ["Lakeside Physical Therapy"], "body_parts": [],
                           "periods": [{"start": "2026-04-01", "end": "2026-04-30"}]})
    return user  # the wording call: the fixed text unchanged


cache = Cache(None)
problems = []
r = Adjuster(B, "m", cache, down).respond(BODY, thread="t1")
if FIXED not in (r.text or ""):
    problems.append(f"fallback text is {r.text!r}")
if not r.degraded:
    problems.append("not flagged degraded")
if cache.entries:
    problems.append("the fallback was cached")
r = Adjuster(B, "m", cache, up).respond(BODY, thread="t1")
if r.degraded or not r.decisions or r.decisions[0].decision != "unavailable":
    problems.append(f"a working model gave {r.degraded!r} / {r.decisions}")
calls.clear()
r = Adjuster(B, "m", Cache(None), down).respond(BODY, thread="t1", delivered=True)
if r.text is not None or calls:
    problems.append("a message after a delivery got a reply or a model call")
print("FAIL\n" + "\n".join(problems) if problems else "ok: fallback, no caching, recovery, silent after delivery")
sys.exit(1 if problems else 0)

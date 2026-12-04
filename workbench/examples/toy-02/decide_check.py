"""Offline (no model, no Docker): the decision rules of 06 §3.3 on toy-02's brief.

    cd workbench/run && uv run python ../examples/toy-02/decide_check.py

Hand-written attribute sets (what a correct reading of the message gives) go through `decide`
and must give exactly the stated decisions; every row of the decision table is covered.
"""

import sys
from datetime import date as d
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "client" / "src"))

from client.decide import Attributes, decide
from make_case import brief

B = brief()
LOSS = d(2026, 3, 14)
ALL = (None, None)
CASES = [  # (what it covers, attributes, delivered, expected [(decision, items)])
    ("silent after a delivery", Attributes(), True, [("silent", ())]),
    ("not a request", Attributes(is_request=False), False, [("acknowledge", ())]),
    ("request with no record attribute",
     Attributes(is_request=True, periods=(ALL,)), False, [("acknowledge", ())]),
    ("no period", Attributes(is_request=True, record_types=("Therapy Note",)), False,
     [("ask_specifics", ())]),
    ("unobtainable, exact range",
     Attributes(True, ("Therapy Note",), ("Lakeside Physical Therapy",), (),
                ((d(2026, 3, 27), d(2026, 4, 21)),)), False, [("unavailable", ("u001",))]),
    ("unobtainable, open-ended 'after the accident'",
     Attributes(True, ("Therapy Note",), (), (), ((LOSS, None),)), False,
     [("unavailable", ("u001",))]),
    ("in file, one day", Attributes(True, ("ER Record",), (), (), ((LOSS, LOSS),)), False,
     [("in_file", ("f001",))]),
    ("in file and unobtainable in one reply (facility, whole spring)",
     Attributes(True, (), ("Lakeside Physical Therapy",), (),
                ((d(2026, 3, 1), d(2026, 5, 31)),)), False,
     [("in_file", ("f002",)), ("unavailable", ("u001",))]),
    ("body part over all time", Attributes(True, (), (), ("neck",), (ALL,)), False,
     [("in_file", ("f001", "f002")), ("unavailable", ("u001",))]),
    ("a period before the loss matches nothing",
     Attributes(True, ("ER Record",), (), (), ((None, d(2026, 3, 13)),)), False,
     [("nothing_further", ())]),
    ("a record type nobody has", Attributes(True, ("Imaging Report",), (), (), (ALL,)), False,
     [("nothing_further", ())]),
]

failed = 0
for name, attrs, delivered, want in CASES:
    got = sorted((x.decision, tuple(x.items)) for x in decide(attrs, B, delivered=delivered))
    ok = got == sorted(want)
    failed += not ok
    print(("ok  " if ok else "FAIL"), name, "" if ok else f"\n     got {got}\n    want {sorted(want)}")
print(f"{len(CASES) - failed}/{len(CASES)} pass")
sys.exit(1 if failed else 0)

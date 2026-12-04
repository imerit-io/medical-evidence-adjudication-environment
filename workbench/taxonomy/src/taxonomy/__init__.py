"""The review app's vocabulary (04 §3), served by `get_taxonomy`.

`taxonomy.json` is built from the guidance by `python -m taxonomy.build`
and checked in; the server only reads it.
"""

import json
from functools import cache
from importlib.resources import files


@cache
def load() -> dict:
    """Return the shipped taxonomy."""
    return json.loads(files(__package__).joinpath("taxonomy.json").read_text(encoding="utf-8"))

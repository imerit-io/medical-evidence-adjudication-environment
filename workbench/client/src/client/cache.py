"""The reply cache (06 §4): the model's answers by key, so a replay with the cache gets the
same text. A JSON file, written atomically; it ships with the run's results (07 §6)."""

import hashlib
import json
import os
from pathlib import Path


def key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class Cache:
    def __init__(self, path: Path | None):
        self.path = path
        self.entries: dict = {}
        if path and path.exists():
            self.entries = json.loads(path.read_text("utf-8"))

    def get(self, k: str):
        return self.entries.get(k)

    def put(self, k: str, value) -> None:
        self.entries[k] = value
        if self.path:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.entries, indent=1, sort_keys=True) + "\n", "utf-8")
            os.replace(tmp, self.path)

"""Reading a results folder and an answer bundle; the graded delivery; the review app replay."""

from __future__ import annotations

import json
import tarfile
from datetime import date
from pathlib import Path, PurePosixPath

import yaml


def read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def strip(path) -> str:
    """A claim path compared without its leading slash."""
    return str(path or "").lstrip("/")


def base_name(path) -> str:
    return PurePosixPath(str(path or "")).name


def parse_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


class Snapshot:
    """after.tar.gz, read once: member names without a leading './'."""

    def __init__(self, path: Path):
        self.files: dict[str, bytes] = {}
        if not path.is_file():
            return
        with tarfile.open(path, "r:gz") as tar:
            for m in tar.getmembers():
                if m.isfile():
                    f = tar.extractfile(m)
                    if f:
                        self.files[m.name.removeprefix("./")] = f.read()

    def claim_file(self, path: str) -> bytes | None:
        """A file under the claims filesystem, by its in-container path (/claims/...)."""
        return self.files.get("filesystem/" + strip(path))


class Results:
    def __init__(self, folder: Path):
        self.folder = folder
        self.result = read_json(folder / "episode_result.json")
        self.manifest = yaml.safe_load((folder / "episode_manifest.yaml").read_text(encoding="utf-8")) \
            if (folder / "episode_manifest.yaml").is_file() else {}
        self.integrity = read_json(folder / "integrity.json")
        self.events = sorted(read_jsonl(folder / "events.jsonl"), key=lambda e: e["seq"])
        self._snapshot: Snapshot | None = None

    @property
    def snapshot(self) -> Snapshot:
        if self._snapshot is None:
            self._snapshot = Snapshot(self.folder / "snapshots" / "after.tar.gz")
        return self._snapshot

    def graded_delivery(self) -> dict | None:
        deliveries = self.result.get("deliveries") or []
        if not deliveries:
            return None
        return deliveries[0] if self.manifest.get("graded_delivery") == "first" else deliveries[-1]

    def attached_renders(self, delivery: dict) -> list[dict]:
        """The delivery's files that are renders: [{seq, file, format, sha256, render}], by seq.

        FRAGILE: an exact path match between the coordinator's delivery files and the app's render
        events; only a leading slash is normalised.
        """
        files = {strip(f) for f in delivery.get("files") or []}
        out = []
        for e in self.events:
            if e.get("entity") == "render" and e.get("after"):
                a = e["after"]
                if strip(a.get("file")) in files:
                    out.append({"seq": e["seq"], **a})
        return out


def replay(events: list[dict], seed_case: dict, until_seq: int | None = None) -> dict:
    """The review app's state after every event before `until_seq` (as assessment/events.py)."""
    lists = {"index_entry": "index", "tag": "tags", "link": "links", "summary_entry": "entries"}
    state = {"case": seed_case, "index": {}, "tags": {}, "links": {}, "entries": {}}
    for e in events:
        if until_seq is not None and e["seq"] >= until_seq:
            break
        if e.get("entity") == "case":
            state["case"] = e["after"]
            continue
        bucket = lists.get(e.get("entity"))
        if not bucket:
            continue
        if e.get("after") is None:
            state[bucket].pop(e["entity_id"], None)
        else:
            state[bucket][e["entity_id"]] = e["after"]
    return {"case": state["case"], **{k: [v for _, v in sorted(state[k].items())] for k in lists.values()}}


def seed_case(events: list[dict]) -> dict:
    first = next((e for e in events if e.get("entity") == "case"), None)
    return (first or {}).get("before") or {}


def answers_dir(manifest_path: Path) -> Path:
    man = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    return (manifest_path.parent / man["case"]["answer_bundle"]).resolve()

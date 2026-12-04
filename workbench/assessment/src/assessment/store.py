"""The case state on disk, under one lock per case (04 §8).

    <APP_ASSESSMENT_ROOT>/cases/<claim_id>/
        case.json  index.json  tags.json  links.json  entries.json  events.jsonl

Every call opens a `Transaction`: it takes the case's `flock`, reads the files,
and on success writes the changed ones atomically (temp file, fsync, rename) and
appends its events, all before the lock is released. Nothing is kept in memory
between calls, so the agent's process and the admin process, each kept running
(R8-3), always see one consistent state (S1, R7-13).

Ids are zero-padded, increase per case and are never reused: the next number is
one past the highest id the event log has ever named, so a deleted id stays used.
Renders are numbered the same way, from their events.
"""

import contextlib
import json
import os
import re
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

LISTS = {"index": "index.json", "tags": "tags.json", "links": "links.json",
         "entries": "entries.json"}
ENTITY_LIST = {"index_entry": "index", "tag": "tags", "link": "links",
               "summary_entry": "entries"}
PREFIX = {"index_entry": "idx", "tag": "tag", "link": "lnk", "summary_entry": "ent"}
ID_RE = re.compile(r"^(idx|tag|lnk|ent)_(\d+)$")


class AppError(Exception):
    """A call refused: malformed input, or a structural rule broken (04 §4)."""


def root() -> Path:
    return Path(os.environ.get("APP_ASSESSMENT_ROOT", "/.apps_data/assessmentApp"))


def fs_root() -> Path:
    return Path(os.environ.get("APP_FS_ROOT", "/filesystem"))


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def case_dir(case_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", case_id or ""):
        raise AppError(f"case_id {case_id!r} is not a claim id")
    path = root() / "cases" / case_id
    if not (path / "case.json").is_file():
        raise AppError(f"no case {case_id}")
    return path


@contextlib.contextmanager
def case_lock(path: Path):
    """One exclusive flock per case, shared by both processes (04 §8)."""
    try:
        import fcntl
    except ImportError:  # not Linux: a local dry run, with no second process to fence
        yield
        return
    fd = os.open(path / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def dumps(value) -> bytes:
    return (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def read_events(path: Path) -> list[dict]:
    file = path / "events.jsonl"
    if not file.is_file():
        return []
    return [json.loads(line) for line in file.read_text("utf-8").splitlines() if line.strip()]


def read_state(path: Path) -> dict:
    state = {"case": json.loads((path / "case.json").read_text("utf-8"))}
    for key, name in LISTS.items():
        file = path / name
        state[key] = json.loads(file.read_text("utf-8")) if file.is_file() else []
    return state


class Transaction:
    """One call's read-change-write, under the case lock."""

    def __init__(self, case_id: str, *, actor: str, tool: str):
        self.case_id = case_id
        self.actor = actor
        self.tool = tool
        self.request_id = uuid.uuid4().hex
        self.path = case_dir(case_id)
        self.events: list[dict] = []
        self.dirty: set[str] = set()
        self.state_update = {"created_ids": [], "updated_ids": [], "deleted_ids": [],
                             "files_written": []}

    def __enter__(self):
        self._lock = case_lock(self.path)
        self._lock.__enter__()
        try:
            self.state = read_state(self.path)
            history = read_events(self.path)
            self.seq = history[-1]["seq"] if history else 0
            self.counters = {p: 0 for p in PREFIX.values()} | {"render": 0}
            for e in history:
                self._count(e)
        except BaseException:
            self._lock.__exit__(None, None, None)
            raise
        return self

    def _count(self, event: dict) -> None:
        if event["entity"] == "render":
            self.counters["render"] = max(self.counters["render"], event["after"]["render"])
        elif m := ID_RE.match(event.get("entity_id") or ""):
            self.counters[m[1]] = max(self.counters[m[1]], int(m[2]))

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None and self.events:
                self.commit()
        finally:
            self._lock.__exit__(exc_type, exc, tb)
        return False

    # ids -----------------------------------------------------------------
    def new_id(self, entity: str) -> str:
        prefix = PREFIX[entity]
        self.counters[prefix] += 1
        return f"{prefix}_{self.counters[prefix]:04d}"

    def next_render(self) -> int:
        return self.counters["render"] + 1

    # changes --------------------------------------------------------------
    def find(self, entity: str, entity_id: str) -> dict | None:
        return next((x for x in self.state[ENTITY_LIST[entity]]
                     if x[f"{entity_key(entity)}"] == entity_id), None)

    def record(self, entity: str, entity_id: str, before, after, **extra) -> None:
        self.seq += 1
        self.events.append({"seq": self.seq, "ts": now(), "actor": self.actor,
                            "tool": self.tool, "case_id": self.case_id, "entity": entity,
                            "entity_id": entity_id, "before": before, "after": after,
                            "request_id": self.request_id, **extra})
        if entity == "render":
            self.counters["render"] = after["render"]
            self.state_update["files_written"].append(after["file"])
            return
        bucket = ("created_ids" if before is None else
                  "deleted_ids" if after is None else "updated_ids")
        self.state_update[bucket].append(entity_id)

    def create(self, entity: str, item: dict) -> dict:
        self.state[ENTITY_LIST[entity]].append(item)
        self.dirty.add(ENTITY_LIST[entity])
        self.record(entity, item[entity_key(entity)], None, item)
        return item

    def update(self, entity: str, item: dict, new: dict, **extra) -> dict:
        items = self.state[ENTITY_LIST[entity]]
        items[items.index(item)] = new
        self.dirty.add(ENTITY_LIST[entity])
        self.record(entity, new[entity_key(entity)], item, new, **extra)
        return new

    def delete(self, entity: str, item: dict, **extra) -> None:
        self.state[ENTITY_LIST[entity]].remove(item)
        self.dirty.add(ENTITY_LIST[entity])
        self.record(entity, item[entity_key(entity)], item, None, **extra)

    def update_case(self, new: dict) -> None:
        old = self.state["case"]
        self.state["case"] = new
        self.dirty.add("case")
        self.record("case", self.case_id, old, new)

    def commit(self) -> None:
        for key in sorted(self.dirty):
            name = "case.json" if key == "case" else LISTS[key]
            write_atomic(self.path / name, dumps(self.state[key]))
        lines = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.events)
        with open(self.path / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(lines)
            fh.flush()
            os.fsync(fh.fileno())


def entity_key(entity: str) -> str:
    return {"index_entry": "entry_id", "tag": "tag_id", "link": "link_id",
            "summary_entry": "entry_id"}[entity]

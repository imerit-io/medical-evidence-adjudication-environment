"""Replaying the event log (04 §7): the state at any moment, from the log alone.

Each mutating call appends one line per entity it creates, changes or deletes,
with the entity's whole value `before` and `after`, so replaying the lines in
`seq` order rebuilds the files. Evaluation replays up to the render it grades
(08 §2); the runtime replays the whole log to check the files (07 §5 check 5).
"""

from assessment.store import ENTITY_LIST, LISTS, entity_key


def replay(events: list[dict], seed_case: dict, *, until_seq: int | None = None) -> dict:
    """The state after every event with `seq` < `until_seq` (all of them if None)."""
    state = {"case": seed_case, **{key: {} for key in LISTS}}
    for e in sorted(events, key=lambda e: e["seq"]):
        if until_seq is not None and e["seq"] >= until_seq:
            break
        if e["entity"] == "case":
            state["case"] = e["after"]
            continue
        if e["entity"] not in ENTITY_LIST:
            continue  # renders write files, not state
        bucket = state[ENTITY_LIST[e["entity"]]]
        if e["after"] is None:
            bucket.pop(e["entity_id"], None)
        else:
            bucket[e["entity_id"]] = e["after"]
    # Lists keep creation order, which is id order: ids only increase.
    return {"case": state["case"],
            **{key: [v for _, v in sorted(state[key].items())] for key in LISTS}}


def seed_case(events: list[dict], current_case: dict) -> dict:
    """The case as seeded: the first case event's `before`, else the case as it is."""
    first = next((e for e in sorted(events, key=lambda e: e["seq"]) if e["entity"] == "case"),
                 None)
    return first["before"] if first else current_case


def differences(rebuilt: dict, files: dict) -> list[str]:
    """Where a replayed state and the files disagree."""
    problems = []
    if rebuilt["case"] != files["case"]:
        problems.append("case.json differs from the replayed case")
    for key, name in LISTS.items():
        a = {x[entity_key(_entity(key))]: x for x in rebuilt[key]}
        b = {x[entity_key(_entity(key))]: x for x in files[key]}
        if missing := sorted(set(a) - set(b)):
            problems.append(f"{name}: missing {', '.join(missing)}")
        if extra := sorted(set(b) - set(a)):
            problems.append(f"{name}: not in the event log: {', '.join(extra)}")
        if changed := sorted(k for k in set(a) & set(b) if a[k] != b[k]):
            problems.append(f"{name}: differs from the log for {', '.join(changed)}")
    return problems


def _entity(key: str) -> str:
    return next(e for e, k in ENTITY_LIST.items() if k == key)

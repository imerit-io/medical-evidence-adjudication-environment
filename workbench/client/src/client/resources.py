"""The adjuster's fixed data (06 §3, §4): the closed lists the extractor picks from, the reply
templates, the example brief, the example table and the probe set. The extractor's version is
a hash of its prompt, output schema and worked examples; the manifest pins it (07 §2)."""

import hashlib
import json
from functools import cache
from importlib.resources import files

DECISIONS = (
    "release",
    "unavailable",
    "in_file",
    "nothing_further",
    "ask_specifics",
    "acknowledge",
    "silent",
)
ITEM_DECISIONS = {"release": "held", "unavailable": "unobtainable", "in_file": "in_file"}


def _read(name: str) -> str:
    return files(__package__).joinpath(name).read_text("utf-8")


def _data(name: str):
    return json.loads(_read(f"data/{name}"))


@cache
def lists() -> dict:
    """Anatomy names with their aliases and groups (the prompt's guide to body parts)."""
    return _data("lists.json")


@cache
def replies() -> dict:
    return _data("replies.json")


@cache
def example_brief() -> dict:
    return _data("example_brief.json")


@cache
def example_attributes() -> dict:
    """The gold reading of each example message (what a perfect extractor reports)."""
    return _data("example_attributes.json")


@cache
def fewshot() -> list[dict]:
    """Worked examples shown to the extractor; none of them is in the example table."""
    return _data("fewshot.json")


def _jsonl(name: str) -> tuple[dict, ...]:
    return tuple(json.loads(line) for line in _read(f"data/{name}").splitlines() if line)


@cache
def examples() -> tuple[dict, ...]:
    return _jsonl("examples.jsonl")


@cache
def probes() -> tuple[dict, ...]:
    return _jsonl("probes.jsonl")


def prompt(name: str) -> str:
    return _read(f"prompts/{name}.md")


def extractor_version() -> str:
    """The extractor as pinned in the manifest: its prompt, schema and worked examples."""
    blob = json.dumps(
        [prompt("extract"), _read("data/fewshot.json"), _read("data/lists.json")], sort_keys=True
    )
    return "x1-" + hashlib.sha256(blob.encode()).hexdigest()[:12]

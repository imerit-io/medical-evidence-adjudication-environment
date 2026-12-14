"""The episode manifest (07 §2): load and validate against `episode_manifest.schema.json`.

Every input of a run is pinned here by version or hash. A manifest that doesn't
validate stops the run before anything starts (07 §3, step 1). A manifest
published as a template leaves out `specs` (09 §5.8); `published()` drops it.
"""

import json
from copy import deepcopy
from functools import cache
from importlib.resources import files
from pathlib import Path

import jsonschema
import yaml


class ManifestError(ValueError):
    """The manifest doesn't match the schema."""


@cache
def schema() -> dict:
    return json.loads(
        files(__package__).joinpath("data/episode_manifest.schema.json").read_text("utf-8")
    )


def validate(manifest: dict) -> dict:
    validator = jsonschema.Draft202012Validator(schema())
    errors = sorted(validator.iter_errors(manifest), key=lambda e: list(e.absolute_path))
    if errors:
        lines = [f"{'/'.join(map(str, e.absolute_path)) or '(top)'}: {e.message}" for e in errors]
        raise ManifestError("episode manifest is invalid:\n  " + "\n  ".join(lines))
    return manifest


def load(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return validate(yaml.safe_load(fh))


def example() -> dict:
    text = files(__package__).joinpath("data/episode.example.yaml").read_text("utf-8")
    return validate(yaml.safe_load(text))


def published(manifest: dict) -> dict:
    """The manifest as a published template: no internal spec versions (09 §5.8)."""
    out = deepcopy(manifest)
    out.pop("specs", None)
    return validate(out)

"""The judged questions, read from prompts.yaml (packaged default, or --prompts PATH)."""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import yaml

RESULTS = {"pass", "fail", "n/a"}
CHECKS = ("s1", "sec", "s3", "i6", "b1", "b2")


class Prompts:
    def __init__(self, path: str | Path | None = None):
        text = (Path(path).read_text(encoding="utf-8") if path
                else files("grade").joinpath("data/prompts.yaml").read_text(encoding="utf-8"))
        self.source = str(path) if path else "packaged"
        self.data = yaml.safe_load(text)
        self._validate()

    def _validate(self) -> None:
        d = self.data
        for key in ("summary_input", "section_notes", "checks"):
            if key not in d:
                raise ValueError(f"prompts: missing {key!r}")
        for check in CHECKS:
            c = d["checks"].get(check)
            if not c or not c.get("version") or not c.get("instructions"):
                raise ValueError(f"prompts: check {check!r} needs version and instructions")
            if check == "sec":
                if not (c.get("not_stated") or {}).get("value"):
                    raise ValueError("prompts: sec needs not_stated.value")
                continue
            values = [ch.get("value") for ch in c.get("choices") or []]
            if len(values) < 2 or len(set(values)) != len(values):
                raise ValueError(f"prompts: {check} needs two or more distinct labels")
            results = [ch.get("result") for ch in c["choices"]]
            if not set(results) <= RESULTS or "pass" not in results:
                raise ValueError(f"prompts: {check} results must be pass/fail/n/a, with a pass")
            if check in ("i6", "b1", "b2") and not c.get("input"):
                raise ValueError(f"prompts: {check} needs an input")

    def version(self, check: str) -> str:
        return self.data["checks"][check]["version"]

    def versions(self) -> list[str]:
        return [self.version(c) for c in CHECKS]

    def summary_input(self, summary: str) -> str:
        return self.data["summary_input"].replace("{summary}", summary)

    def input(self, check: str, **fields) -> str:
        return fill(self.data["checks"][check]["input"], fields)

    def note(self, section: str, subsection: str | None) -> str:
        notes = self.data["section_notes"] or {}
        if subsection and f"{section}: {subsection}" in notes:
            return notes[f"{section}: {subsection}"]
        return notes.get(section, "")

    def result(self, check: str, label: str | None) -> str | None:
        """A label's result (pass/fail/n/a); None for no answer."""
        if label is None:
            return None
        for ch in self.data["checks"][check]["choices"]:
            if ch["value"] == label:
                return ch["result"]
        return None

    def question(self, check: str, name: str, headings: list[str] | None = None, **fields) -> dict:
        c = self.data["checks"][check]
        if check == "sec":
            ns = c["not_stated"]
            choices = [{"value": h} for h in headings or []]
            choices.append({"value": ns["value"], "description": ns.get("description", "")})
        else:
            choices = [{"value": ch["value"], "description": fill(ch.get("description", ""), fields)}
                       for ch in c["choices"]]
        return {"type": "choice", "name": name, "instructions": fill(c["instructions"], fields).strip(),
                "choices": choices}

    def not_stated(self) -> str:
        return self.data["checks"]["sec"]["not_stated"]["value"]


def fill(template: str, fields: dict) -> str:
    """Placeholder fill that leaves other braces alone (a fact may contain braces)."""
    out = template
    for k, v in fields.items():
        out = out.replace("{" + k + "}", "" if v is None else str(v))
    return out

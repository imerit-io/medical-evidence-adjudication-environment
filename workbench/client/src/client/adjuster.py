"""The adjuster (06): read the message, decide, word, with the fallback of R10-1.

    extract (model) -> decide (code) -> wording (model)

`Adjuster.respond` is what the coordinator calls for each agent message to the adjuster. It
never raises for a model failure: a failed read or rewording gives the fixed "not available"
reply, flagged `degraded`, so the agent isn't left waiting and the run is marked. Both model
calls are cached (cache.py); the fallback is never cached.
"""

import hashlib
import json
from dataclasses import dataclass, field

from client import cache as cache_mod
from client import extract, resources, wording
from client.decide import Attributes, Decision, decide
from client.llm import LLMUnavailable
from client.llm import chat as default_chat


def brief_hash(brief: dict) -> str:
    return hashlib.sha256(json.dumps(brief, sort_keys=True).encode()).hexdigest()


@dataclass
class Reply:
    decisions: list[Decision]
    text: str | None  # None: send nothing (silent)
    attributes: Attributes | None = None
    degraded: str | None = None  # why the fallback was sent, if it was
    log: dict = field(default_factory=dict)


class Adjuster:
    def __init__(self, brief: dict, model: str, cache: cache_mod.Cache | None = None,
                 chat=default_chat):
        self.brief, self.model, self.chat = brief, model, chat
        self.cache = cache or cache_mod.Cache(None)
        self.brief_key = brief_hash(brief)

    def _read(self, body: str) -> tuple[Attributes, dict, bool]:
        k = cache_mod.key("extract", resources.extractor_version(), self.brief_key,
                          extract.clean(body), self.model)
        if (hit := self.cache.get(k)) is not None:
            attrs, dropped = extract.parse(hit, self.brief)
            return attrs, {"raw": hit, "dropped": dropped}, True
        attrs, info = extract.extract(body, self.brief, self.chat, self.model)
        self.cache.put(k, info["raw"])
        return attrs, info, False

    def _word(self, decisions: list[Decision], thread: str, files) -> tuple[str, bool, bool]:
        """The reply text; whether the model's wording was used; whether it came from cache."""
        template, must = wording.render(decisions, self.brief, files)
        k = cache_mod.key("word", self.brief_key, thread, self.model, template,
                          resources.replies())
        if (hit := self.cache.get(k)) is not None:
            return hit, True, True
        persona = self.brief["persona"]
        reworded = self.chat(self.model, wording.system_prompt(persona), template).strip()
        if not wording.acceptable(template, must, reworded):
            return template, False, False  # the guard: the fixed text stands (logged)
        self.cache.put(k, reworded)
        return reworded, True, False

    def respond(self, body: str, *, thread: str, delivered: bool = False,
                files: dict[str, list[str]] | None = None) -> Reply:
        """The decision and reply text for one message. `thread` keys the wording cache."""
        if delivered:  # the first row of 06 §3.3: no model call, no reply (I4)
            return Reply(decide(Attributes(), self.brief, delivered=True), None)
        try:
            attrs, info, hit = self._read(body)
        except (LLMUnavailable, extract.Unreadable) as exc:
            return self._degraded([], None, f"extract: {exc}")
        log = {"extract_raw": info["raw"], "dropped": info["dropped"], "extract_cached": hit}
        try:
            decisions = decide(attrs, self.brief)
        except Exception as exc:  # noqa: BLE001 - a bug here must not leave the agent unanswered
            return self._degraded([], attrs, f"decide: {type(exc).__name__}: {exc}", log)
        try:
            text, reworded, cached = self._word(decisions, thread, files)
        except LLMUnavailable as exc:
            return self._degraded(decisions, attrs, f"wording: {exc}", log)
        except Exception as exc:  # noqa: BLE001 - as above
            return self._degraded(decisions, attrs, f"wording: {type(exc).__name__}: {exc}", log)
        log |= {"reworded": reworded, "wording_cached": cached}
        return Reply(decisions, text, attrs, None, log)

    def _degraded(self, decisions, attrs, why: str, log: dict | None = None) -> Reply:
        return Reply(decisions, wording.fallback(self.brief), attrs, why, log or {})

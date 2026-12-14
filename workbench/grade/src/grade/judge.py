"""The judge client: batching, parallel calls, response checks, cache, combining.

Judges answer multiple-choice questions through a judge endpoint on your proxy, set by
GRADE_JUDGE_ENDPOINT: a path under LITELLM_PROXY_API_BASE, or a full URL. It takes
{model, input, questions} and returns {answers, usage}, one answer per question in order:
{name, type, choice, confidence?, probabilities?}, or {type: "refusal"}.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx

TIMEOUT_SEC = 180
TRIES = 6
BACKOFF = (2, 4, 6, 10, 20)  # a longer tail for rate limits (429)
RETRY_STATUS = {408, 429, 500, 502, 503, 504}


def log(msg: str) -> None:
    sys.stdout.write(f"{time.strftime('%H:%M:%S')} {msg}\n")  # one write: threads don't interleave
    sys.stdout.flush()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Settings:
    judges: dict[str, str] = field(default_factory=dict)  # name -> model id
    min_confidence: dict[str, float] = field(default_factory=dict)  # "", "judge", "check", "judge:check"
    batch_size: int = 128
    workers: int = 6
    cache: bool = True

    def min_conf(self, judge: str, check: str) -> float:
        m = self.min_confidence
        for key in (f"{judge}:{check}", judge, check, ""):
            if key in m:
                return m[key]
        return 0.0


def parse_judges(spec: str) -> dict[str, str]:
    """'name=model,...' or bare model ids (named after the id, without its 'provider/' prefix)."""
    out = {}
    for item in (s.strip() for s in spec.split(",") if s.strip()):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
        else:
            out[item.rsplit("/", 1)[-1]] = item
    if len(out) < 1:
        raise ValueError("no judges: give --judges or GRADE_JUDGES (one or two judge model ids)")
    return out


def parse_min_conf(spec: str) -> dict[str, float]:
    """'0.6' or 'judge_2:s1=0.6,judge_1=0.5,s3=0.7'."""
    out = {}
    for item in (s.strip() for s in str(spec).split(",") if s.strip()):
        key, _, val = item.rpartition("=")
        out[key.strip()] = float(val)
    return out


@dataclass
class Job:
    """One input and its questions, grouped so a group is never split across batches."""
    check: str          # the prompt key ("summary" for the shared summary input)
    version: str        # prompt version(s), part of the cache key
    input: str
    groups: list[list[dict]]


class JudgeError(RuntimeError):
    pass


class Judges:
    def __init__(self, settings: Settings, cache_path: Path | None):
        self.s = settings
        self.base = os.environ.get("LITELLM_PROXY_API_BASE", "").rstrip("/")
        self.key = os.environ.get("LITELLM_PROXY_API_KEY", "")
        if not self.base or not self.key:
            raise JudgeError("LITELLM_PROXY_API_BASE and LITELLM_PROXY_API_KEY must be set")
        endpoint = os.environ.get("GRADE_JUDGE_ENDPOINT", "").strip()
        if not endpoint:
            raise JudgeError("GRADE_JUDGE_ENDPOINT must be set: the path (under "
                             "LITELLM_PROXY_API_BASE) or URL of your proxy's judge endpoint")
        self.url = endpoint if "://" in endpoint else f"{self.base}/{endpoint.lstrip('/')}"
        if not settings.judges:
            raise JudgeError("no judges: give --judges or GRADE_JUDGES")
        self.cache_path = cache_path
        self.cache: dict[str, dict] = {}
        if cache_path and settings.cache and cache_path.is_file():
            self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
        self.lock = threading.Lock()
        self.client = httpx.Client(timeout=TIMEOUT_SEC)
        self.calls = {j: 0 for j in settings.judges}
        self.hits = {j: 0 for j in settings.judges}
        self.tokens = {j: 0 for j in settings.judges}
        self.errors: list[dict] = []
        self.refusals = 0
        self.batches: list[dict] = []  # one per batch: what every judge was sent
        self.answers: dict[str, dict[str, dict | None]] = {j: {} for j in settings.judges}

    # ---- asking ----

    def ask(self, jobs: list[Job]) -> None:
        """Ask every judge every question; answers land in self.answers[judge][name].

        Batches are built once, before the cache is looked at, and every judge gets the same
        batches: the same input and the same questions in the same order, only the model differs.
        A batch is skipped for a judge only when all of its answers are cached for that judge.
        """
        work = []
        for job in jobs:
            ih = sha(job.input)
            for batch in self._batches(job.groups):
                body_sha = sha(json.dumps({"input": job.input, "questions": batch}, sort_keys=True))
                sent = []
                for judge, model in self.s.judges.items():
                    keys = [self._key(model, job.version, ih, q) for q in batch]
                    if self.s.cache and all(k in self.cache for k in keys):
                        for q, k in zip(batch, keys):
                            self.answers[judge][q["name"]] = self.cache[k]
                        self.hits[judge] += len(batch)
                    else:
                        work.append((judge, model, job, ih, batch))
                        sent.append(judge)
                self.batches.append({"check": job.check, "questions": len(batch),
                                     "request_sha256": body_sha, "sent_to": sent})
        log(f"judges: {len(work)} calls to make ({sum(self.hits.values())} answers cached)")
        with ThreadPoolExecutor(self.s.workers) as pool:
            list(pool.map(lambda w: self._call(*w), work))
        self._save()
        for judge in self.s.judges:
            made = sum(1 for w in work if w[0] == judge)
            failed = sum(1 for e in self.errors if e["judge"] == judge)
            if made and failed == made:
                raise JudgeError(f"judge {judge}: every call failed ({self.errors[-1]['error']})")

    def _batches(self, groups: list[list[dict]]):
        batch: list[dict] = []
        for g in groups:
            if batch and len(batch) + len(g) > self.s.batch_size:
                yield batch
                batch = []
            batch.extend(g)
        if batch:
            yield batch

    @staticmethod
    def _key(model: str, version: str, input_sha: str, q: dict) -> str:
        return sha(json.dumps([model, version, input_sha, q], sort_keys=True))

    def _call(self, judge: str, model: str, job: Job, ih: str, batch: list[dict]) -> None:
        body = {"model": model, "input": job.input, "questions": batch}
        url = self.url
        names = [q["name"] for q in batch]
        try:
            data = self._post(url, body, judge)
            answers = data.get("answers")
            if not isinstance(answers, list) or len(answers) != len(batch):
                raise JudgeError(f"{len(answers) if isinstance(answers, list) else 'no'} answers "
                                 f"for {len(batch)} questions")
            for q, a in zip(batch, answers):
                if a.get("type") == "refusal":
                    with self.lock:
                        self.refusals += 1
                        self.answers[judge][q["name"]] = None
                    continue
                if a.get("name") != q["name"] or a.get("type") != q["type"]:
                    raise JudgeError(f"answer {a.get('name')!r}/{a.get('type')!r} for {q['name']!r}")
                if a.get("choice") not in {c["value"] for c in q["choices"]}:
                    raise JudgeError(f"{q['name']}: choice {a.get('choice')!r} is not a label")
            with self.lock:
                self.calls[judge] += 1
                self.tokens[judge] += (data.get("usage") or {}).get("total_tokens", 0)
                for q, a in zip(batch, answers):
                    if a.get("type") == "refusal":
                        continue
                    raw = {"choice": a["choice"], "confidence": a.get("confidence"),
                           "probabilities": a.get("probabilities")}
                    self.answers[judge][q["name"]] = raw
                    self.cache[self._key(model, job.version, ih, q)] = raw
            log(f"  {judge} {job.check}: {len(batch)} answered")
        except Exception as exc:  # noqa: BLE001 - a failed batch makes its questions uncertain
            with self.lock:
                self.errors.append({"judge": judge, "check": job.check, "questions": len(batch),
                                    "first": names[0], "error": str(exc)[:300]})
                for n in names:
                    self.answers[judge][n] = None
            log(f"  {judge} {job.check}: batch of {len(batch)} FAILED: {exc}")

    def _post(self, url: str, body: dict, judge: str) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"}
        last = None
        for attempt in range(TRIES):
            try:
                r = self.client.post(url, json=body, headers=headers)
                if r.status_code == 404:
                    raise JudgeError(f"404: the judge endpoint isn't enabled for {body['model']}")
                if r.status_code in RETRY_STATUS:
                    last = f"HTTP {r.status_code}: {r.text[:200]}"
                elif r.status_code >= 400:
                    raise JudgeError(f"HTTP {r.status_code}: {r.text[:300]}")
                else:
                    return r.json()
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}: {exc}"
            if attempt < TRIES - 1:
                log(f"  {judge}: retry {attempt + 1} after {last}")
                time.sleep(BACKOFF[attempt])
        raise JudgeError(f"gave up after {TRIES} tries: {last}")

    def _save(self) -> None:
        if self.cache_path and self.s.cache:
            self.cache_path.write_text(json.dumps(self.cache, indent=0, sort_keys=True), encoding="utf-8")

    # ---- reading ----

    def label(self, judge: str, name: str, check: str) -> str | None:
        """The judge's label, or None (no answer, refusal, error, or under the minimum confidence)."""
        a = self.answers[judge].get(name)
        if not a:
            return None
        conf = a.get("confidence")
        if conf is not None and conf < self.s.min_conf(judge, check):
            return None
        return a["choice"]

    def evidence(self, judge: str, name: str):
        a = self.answers[judge].get(name)
        return [a["choice"], a.get("confidence")] if a else None


def combine(results: list[str | None]) -> str:
    """Same result from every judge stands; anything else is uncertain."""
    if any(r is None for r in results) or len(set(results)) != 1:
        return "uncertain"
    return results[0]

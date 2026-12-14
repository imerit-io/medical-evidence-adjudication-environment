import io
import json
import zipfile

import pytest

from grade import coverage, judge
from grade.judge import Job, Judges, Settings, combine, parse_judges, parse_min_conf
from grade.prompts import Prompts
from grade.summary import docx_text

UNITS = [{"unit_id": f"U-{i}", "section": "Setup", "subsection": None, "context": [], "text": f"fact {i}",
          "verdict": False} for i in range(5)]


TWO = "judge_1=model-a,judge_2=model-b"


def two(**kw) -> Settings:
    return Settings(judges=parse_judges(TWO), **kw)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://proxy")
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "k")
    monkeypatch.setenv("GRADE_JUDGE_ENDPOINT", "/v1/judge")


def fake(pick=lambda q: q["choices"][0]["value"], sent=None):
    def _post(self, url, body, judge_name):
        if sent is not None:
            sent.append((body["model"], json.dumps({k: v for k, v in body.items() if k != "model"},
                                                   sort_keys=True)))
        return {"answers": [{"type": "choice", "name": q["name"], "choice": pick(q), "confidence": 0.9}
                            for q in body["questions"]], "usage": {"total_tokens": 1}}
    return _post


def run(monkeypatch, settings, post, cache=None):
    monkeypatch.setattr(Judges, "_post", post)
    prompts = Prompts()
    j = Judges(settings, cache)
    j.ask([coverage.job(UNITS, "Setup\nfact 0", ["Setup", "Damages"], prompts)])
    return j, prompts


def test_every_judge_gets_identical_requests(env, monkeypatch, tmp_path):
    sent = []
    j, _ = run(monkeypatch, two(batch_size=4), fake(sent=sent), tmp_path / "c.json")
    by_model = {}
    for model, body in sent:
        by_model.setdefault(model, []).append(body)
    a, b = by_model.values()
    assert sorted(a) == sorted(b) and len(a) == 3  # 2 units (4 questions) per batch, never split
    # A partial cache never changes the batches: same request hashes on a re-run.
    first = [x["request_sha256"] for x in j.batches]
    j2, _ = run(monkeypatch, two(batch_size=4), fake(), tmp_path / "c.json")
    assert [x["request_sha256"] for x in j2.batches] == first
    assert all(x["sent_to"] == [] for x in j2.batches)


def test_single_judge(env, monkeypatch):
    s = Settings(judges=parse_judges("judge_1=model-a"))
    j, prompts = run(monkeypatch, s, fake(pick=lambda q: "conveyed" if q["name"].startswith("s1")
                                          else "Setup"))
    rows, inconsistent = coverage.finish(UNITS, j, prompts)
    assert [r["checks"]["S-1"] for r in rows] == ["pass"] * 5 and not inconsistent
    assert not any(r["wrong_section"] for r in rows)


def test_conveyed_but_not_stated_is_inconsistent(env, monkeypatch):
    j, prompts = run(monkeypatch, two(), fake(pick=lambda q: "conveyed" if q["name"].startswith("s1")
                                                   else "not_stated"))
    rows, inconsistent = coverage.finish(UNITS, j, prompts)
    assert {r["checks"]["S-1"] for r in rows} == {"uncertain"} and len(inconsistent) == 10


def test_missing_section_answer_is_not_wrong_section(env, monkeypatch):
    def pick(q):
        return "conveyed" if q["name"].startswith("s1") else "Damages"
    j, prompts = run(monkeypatch, two(), fake(pick))
    j.answers["judge_1"]["sec:U-0"] = None          # a refusal or error
    j.answers["judge_2"]["sec:U-1"]["choice"] = "Setup"
    rows, _ = coverage.finish(UNITS, j, prompts)
    assert [r["wrong_section"] for r in rows[:3]] == [None, False, True]


def test_two_fail_labels_still_fail(env, monkeypatch):
    def pick(q):
        if q["name"].startswith("sec"):
            return "Setup"
        return "partial" if q["choices"][0]["value"] == "contradicted" else q["choices"][0]["value"]
    j, prompts = run(monkeypatch, two(), fake(pick))
    j.answers["judge_2"]["s1:U-0"]["choice"] = "absent"
    rows, _ = coverage.finish(UNITS, j, prompts)
    assert rows[0]["checks"]["S-1"] == "fail" and rows[0]["failure"] == ["partial", "absent"]


def test_bad_label_errors_the_batch(env, monkeypatch):
    j, _prompts = run(monkeypatch, two(batch_size=2),
                     fake(pick=lambda q: "made_up" if q["name"] == "s1:U-0" else q["choices"][0]["value"]))
    assert j.answers["judge_1"]["s1:U-0"] is None and j.answers["judge_1"]["sec:U-0"] is None
    assert j.answers["judge_1"]["s1:U-1"]["choice"] == "contradicted"
    assert j.errors


def test_every_call_failing_raises(env, monkeypatch):
    def boom(self, url, body, judge_name):
        raise judge.JudgeError("down")
    with pytest.raises(judge.JudgeError):
        run(monkeypatch, two(), boom)


def test_min_confidence(env, monkeypatch):
    j, _ = run(monkeypatch, two(min_confidence=parse_min_conf("judge_1:s1=0.95")), fake())
    assert j.label("judge_1", "s1:U-0", "s1") is None
    assert j.label("judge_2", "s1:U-0", "s1") == "contradicted"


def test_parse_judges():
    assert parse_judges(TWO) == {"judge_1": "model-a", "judge_2": "model-b"}
    assert parse_judges("litellm_proxy/model-a, model-b") == {"model-a": "litellm_proxy/model-a",
                                                              "model-b": "model-b"}
    with pytest.raises(ValueError):
        parse_judges("")


def test_judge_endpoint(env, monkeypatch):
    assert Judges(two(), None).url == "http://proxy/v1/judge"
    monkeypatch.setenv("GRADE_JUDGE_ENDPOINT", "https://judge.example/answer")
    assert Judges(two(), None).url == "https://judge.example/answer"
    monkeypatch.delenv("GRADE_JUDGE_ENDPOINT")
    with pytest.raises(judge.JudgeError):
        Judges(two(), None)


def test_combine():
    assert combine(["pass", "pass"]) == "pass"
    assert combine(["pass", "fail"]) == combine(["pass", None]) == "uncertain"
    assert combine(["fail"]) == "fail"


def test_prompts_file_override(tmp_path):
    from importlib.resources import files

    import yaml
    data = yaml.safe_load(files("grade").joinpath("data/prompts.yaml").read_text(encoding="utf-8"))
    data["checks"]["s1"]["choices"] = [{"value": "yes", "result": "pass"}, {"value": "no", "result": "fail"}]
    p = tmp_path / "p.yaml"
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    prompts = Prompts(p)
    q = prompts.question("s1", "s1:x", fact="f")
    assert [c["value"] for c in q["choices"]] == ["yes", "no"] and prompts.result("s1", "no") == "fail"
    data["checks"]["s1"]["choices"] = [{"value": "a", "result": "maybe"}, {"value": "b", "result": "fail"}]
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ValueError):
        Prompts(p)


def test_docx_table_row_is_one_line():
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    doc = (f'<w:document {w}><w:body><w:p><w:r><w:t>Inconsistencies</w:t></w:r></w:p>'
           '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A said</w:t></w:r></w:p></w:tc>'
           '<w:tc><w:p><w:r><w:t>B said</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", doc)
    assert docx_text(buf.getvalue()) == "Inconsistencies\nA said | B said"


def test_job_keeps_unit_whole():
    prompts = Prompts()
    s = Settings(batch_size=3)
    j = Judges.__new__(Judges)
    j.s = s
    groups = coverage.job(UNITS, "x", ["Setup"], prompts).groups
    assert all(len(b) == 2 for b in j._batches(groups))
    assert isinstance(Job("s", "v", "i", []), Job)

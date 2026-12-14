"""The episode manifest schema (07 §2)."""

from copy import deepcopy

import pytest
import yaml

from run import manifest


def test_the_example_validates():
    m = manifest.example()
    assert m["agent"]["guidance_mode"] == "file"


def test_a_manifest_file_loads(tmp_path):
    path = tmp_path / "episode.yaml"
    path.write_text(yaml.safe_dump(manifest.example()))
    assert manifest.load(path) == manifest.example()


def test_a_published_template_has_no_spec_versions():
    m = manifest.published(manifest.example())
    assert "specs" not in m


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("purpose",), "training"),
        (("agent", "guidance_mode"), "inline"),
        (("graded_delivery",), "best"),
        (("environment_image",), "ghcr.io/example/workbench-env:latest"),
        (("case", "drop", "hash"), "md5:abc"),
        (("budget", "max_steps"), 0),
        (("adjuster", "poll_interval_sec"), 0),
        (("adjuster", "model"), "none"),
        (("adjuster", "extractor_version"), "1"),
    ],
)
def test_bad_values_are_refused(path, value):
    m = deepcopy(manifest.example())
    target = m
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(manifest.ManifestError, match="/".join(path)):
        manifest.validate(m)


def test_unknown_and_missing_keys_are_refused():
    m = deepcopy(manifest.example())
    m["agent"]["temperature"] = 0.7
    with pytest.raises(manifest.ManifestError, match="temperature"):
        manifest.validate(m)
    m = deepcopy(manifest.example())
    del m["adjuster"]["extractor_version"]
    with pytest.raises(manifest.ManifestError, match="extractor_version"):
        manifest.validate(m)


def test_the_wall_clock_may_be_unset_until_phase_4():
    m = deepcopy(manifest.example())
    assert m["budget"]["wall_clock_sec"] is None
    m["budget"]["wall_clock_sec"] = 3600
    manifest.validate(m)


def test_no_web_search_can_be_switched_on():
    m = deepcopy(manifest.example())
    m["agent"]["model_args"] = {"reasoning_effort": "high", "max_tokens": 4096}
    manifest.validate(m)
    for key, value in [("web_search_options", {}), ("tools", [{"type": "web_search"}])]:
        bad = deepcopy(m)
        bad["agent"]["model_args"][key] = value
        with pytest.raises(manifest.ManifestError, match=key):
            manifest.validate(bad)
    bad = deepcopy(m)
    bad["agent"]["harness"] = "web_search_responses_agent"
    with pytest.raises(manifest.ManifestError, match="harness"):
        manifest.validate(bad)


def test_the_five_servers_run_without_the_review_app():
    m = deepcopy(manifest.example())
    del m["review_app"]
    with pytest.raises(manifest.ManifestError, match="review_app"):
        manifest.validate(deepcopy(m))  # full, the default, needs it
    m["servers"] = "officeenv1"
    assert manifest.validate(m)["servers"] == "officeenv1"


def test_an_unknown_servers_value_is_refused():
    m = deepcopy(manifest.example())
    m["servers"] = "office5"
    with pytest.raises(manifest.ManifestError, match="servers"):
        manifest.validate(m)

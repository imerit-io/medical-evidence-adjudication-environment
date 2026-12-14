"""The `servers` settings: `officeenv1` and `full`."""

import pytest

from run import servers


def test_the_settings_register_their_servers():
    assert servers.keys("officeenv1") == servers.OFFICEENV1
    assert servers.keys("full") == [*servers.OFFICEENV1, "assessment"]
    assert len(servers.expected_tools("officeenv1")) == 45
    assert len(servers.expected_tools("full")) == 63


def test_an_unknown_setting_is_refused():
    with pytest.raises(ValueError, match="neither officeenv1 nor full"):
        servers.keys("office5")


@pytest.mark.parametrize("setting", ["officeenv1", "full"])
def test_populate_hands_lockdown_the_setting(tmp_path, setting):
    """`lockdown.sh` is the last populate call's hook, given the claim and the setting."""
    import json

    import httpx

    from run import env

    hooks = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("latin-1")
        if "post_populate_hooks" in body:
            raw = body.split('name="post_populate_hooks"', 1)[1].split("\r\n\r\n", 1)[1]
            hooks.extend(json.loads(raw.split("\r\n--", 1)[0]))
        return httpx.Response(200, json={})

    tar = tmp_path / "world.tar.gz"
    tar.write_bytes(b"")
    e = env.Environment("unused", "test", port=1)
    e.http = httpx.Client(base_url=e.url, transport=httpx.MockTransport(handle))
    e.populate(tar, tar, "C1", setting)
    assert [h["command"] for h in hooks] == [f"/app/workbench/lockdown.sh C1 {setting}"]

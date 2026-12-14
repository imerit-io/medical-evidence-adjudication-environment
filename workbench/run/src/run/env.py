"""The environment container, offline, driven over HTTP (07 §1, §3 steps 2-4, 6, 10, 13).

Spike `offline/` as code: an internal Docker network with no route out and
Docker's resolver pointed nowhere, the environment on it, and a forwarder on
it and the default bridge that publishes only the gateway port. Nothing is
imported from the office environment (R1-2): populate, `/apps`, snapshot and
health are its HTTP API.
"""

import json
import socket
import subprocess
import time
from pathlib import Path

import httpx

READY_SEC = 120
PROBE = """import socket, sys, urllib.request
kind = sys.argv[1]
if kind == "ip": socket.create_connection(("1.1.1.1", 443), timeout=5)
if kind == "dns": socket.getaddrinfo("pypi.org", 443)
if kind == "https": urllib.request.urlopen("https://pypi.org/simple/", timeout=5)
"""


class EnvError(RuntimeError):
    """The environment couldn't be started, populated or checked."""


def docker(*args: str, check: bool = True, input: bytes | None = None,
           timeout: float | None = 300) -> subprocess.CompletedProcess:
    proc = subprocess.run(["docker", *args], capture_output=True, input=input, timeout=timeout,
                          check=False)
    if check and proc.returncode:
        raise EnvError(f"docker {' '.join(args[:3])}…: {proc.stderr.decode(errors='replace')[-800:]}")
    return proc


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


ENV_ALIAS = "env"  # each episode has its own network, so the alias never collides


class Environment:
    def __init__(self, image: str, name: str, port: int | None = None):
        self.image = image
        self.port = port or free_port()
        self.net = f"{name}-net"
        self.container = f"{name}-env"
        self.forwarder = f"{name}-fwd"
        self.url = f"http://localhost:{self.port}"
        self.http = httpx.Client(base_url=self.url, timeout=httpx.Timeout(600, connect=10))

    @property
    def mcp_url(self) -> str:
        return f"{self.url}/mcp/"

    # 2. Start, offline.
    def start(self) -> None:
        self.teardown()
        docker("network", "create", "--internal", self.net)
        # --dns 127.0.0.1: Docker's embedded resolver would otherwise forward outside names.
        # The forwarder reaches it by a short alias: a long episode id makes a container
        # name past DNS's 63-character label limit, and socat can't resolve that.
        docker("run", "-d", "--name", self.container, "--network", self.net,
               "--network-alias", ENV_ALIAS, "--dns", "127.0.0.1",
               "-e", "ENV=local", "-e", "DATADOG_LOGGING=false", self.image)
        docker("run", "-d", "--name", self.forwarder, "-p", f"127.0.0.1:{self.port}:8080",
               "--entrypoint", "socat", self.image,
               "TCP-LISTEN:8080,fork,reuseaddr", f"TCP:{ENV_ALIAS}:8080")
        docker("network", "connect", self.net, self.forwarder)
        deadline = time.monotonic() + READY_SEC
        while time.monotonic() < deadline:
            try:
                if self.http.get("/health", timeout=5).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        logs = docker("logs", "--tail", "40", self.container, check=False)
        raise EnvError(f"no /health in {READY_SEC} s:\n{logs.stdout.decode(errors='replace')}"
                       f"{logs.stderr.decode(errors='replace')}")

    def egress(self) -> dict[str, bool]:
        """Whether anything inside reaches the internet, per user and kind; all must be False."""
        out = {}
        for user in ("root", "wbtools", "wbmail", "wbassess"):
            for kind in ("ip", "dns", "https"):
                proc = docker("exec", "-u", user, self.container, "python3", "-c", PROBE, kind,
                              check=False, timeout=60)
                out[f"{user}:{kind}"] = proc.returncode == 0
        return out

    # 3. Populate; the lockdown runs as the last call's hook.
    def populate(self, filesystem_tar: Path, apps_data_tar: Path, claim_id: str,
                 servers: str) -> list[dict]:
        hook = [{"name": "lockdown",
                 "command": f"/app/workbench/lockdown.sh {claim_id} {servers}"}]
        results = []
        for subsystem, tar, hooks in (("filesystem", filesystem_tar, None),
                                      (".apps_data", apps_data_tar, hook)):
            with open(tar, "rb") as fh:
                data = {"post_populate_hooks": json.dumps(hooks)} if hooks else None
                r = self.http.post("/data/populate", params={"subsystem": subsystem},
                                   files={"archive": (Path(tar).name, fh, "application/gzip")},
                                   data=data)
            if r.status_code != 200:
                raise EnvError(f"populate {subsystem}: {r.status_code} {r.text[:800]}")
            results.append(r.json())
        return results

    # 4. Register the servers.
    def register(self, config: dict) -> None:
        r = self.http.post("/apps", json=config)
        if r.status_code != 200:
            raise EnvError(f"/apps: {r.status_code} {r.text[:800]}")

    async def list_tools(self) -> list[str]:
        """The live tool names on /mcp/, from a session closed before the runner starts."""
        from fastmcp import Client

        async with Client(self.mcp_url, timeout=120) as client:
            return [t.name for t in await client.list_tools()]

    def assessment(self, *args: str) -> dict:
        """Run the review app's CLI as wbassess and read its JSON (--fingerprint, --verify)."""
        from run.servers import ASSESS_CMD, ASSESS_DIR, ASSESS_ENV

        env = [x for k, v in ASSESS_ENV.items() for x in ("-e", f"{k}={v}")]
        proc = docker("exec", "-u", "wbassess", "-w", ASSESS_DIR, *env, self.container,
                      ASSESS_CMD, *args, check=False, timeout=300)
        try:
            return json.loads(proc.stdout.decode().strip().splitlines()[-1])
        except (IndexError, ValueError):
            raise EnvError(f"assessment {' '.join(args)}: exit {proc.returncode}: "
                           f"{proc.stderr.decode(errors='replace')[-800:]}") from None

    # 6, 10. Snapshots of both roots.
    def snapshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.http.stream("POST", "/data/snapshot") as r:
            if r.status_code != 200:
                raise EnvError(f"/data/snapshot: {r.status_code} {r.read()[:800]!r}")
            with open(path, "wb") as fh:
                fh.writelines(r.iter_bytes())

    def logs(self, path: Path) -> None:
        proc = docker("logs", self.container, check=False, timeout=60)
        path.write_bytes(proc.stdout + proc.stderr)

    # 13. Tear down, whatever happened.
    def teardown(self) -> None:
        docker("rm", "-f", self.container, self.forwarder, check=False, timeout=120)
        docker("network", "rm", self.net, check=False, timeout=60)

    def image_id(self) -> str:
        return docker("image", "inspect", "--format", "{{.Id}}", self.image).stdout.decode().strip()

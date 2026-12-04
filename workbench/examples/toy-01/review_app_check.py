"""Phase 2's exit check: the review app through the gateway, in two fresh containers.

    cd workbench/run
    uv run python ../examples/toy-01/review_app_check.py ../../out/toy-01 [--runs 2]

CASE_DIR is what make_case.py wrote; the image and the app's pin come from its
episode.opus.full.yaml. No model is called. Each run starts the environment
offline, populates the toy world with the lockdown, checks the app in the image
is the pinned one, registers the six servers, and then:

1. the live tools are 05 §2's 63, and the admin tools aren't among them;
2. the scripted review (review_app_scenario.py) runs through the gateway's
   /mcp/ as `assessment_<tool>`: indexing, tags, a bill link, a conflict pair,
   a red flag, summary entries, a docx and a pdf render, and the refusals of
   04 §4's rules;
3. the coordinator's admin process records a submission (`record_submission`,
   version 1 -> 2), outside the gateway, as `docker exec -u wbassess`;
4. `assessment --verify` replays the event log against the files and
   re-renders each render from its state (07 §5 check 5, 08 G-2).

PASS when every check holds in every run and the renders' sha256 are the same
in all of them (R9-5). Also checked, as a stand-in for 04 §1's test (deferred,
R9-2): the app's lock has no model-client package.
"""

import argparse
import asyncio
import json
import re
import sys
import tomllib
from pathlib import Path

import yaml

from run import env, servers, world
from run.cli import resolve_image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from review_app_scenario import C, scenario

MODEL_CLIENTS = {"litellm", "openai", "anthropic", "google-genai", "google-generativeai",
                 "google-cloud-aiplatform", "cohere", "mistralai", "ollama"}


def no_model_client() -> list[str]:
    """04 §1's rule, checked on the lock until its test is written (R9-2)."""
    lock = tomllib.loads((HERE.parents[1] / "assessment" / "uv.lock").read_text("utf-8"))
    found = sorted({p["name"] for p in lock.get("package", [])} & MODEL_CLIENTS)
    return [f"the review app's lock has model-client packages: {', '.join(found)}"] if found else []


def structured(result) -> dict:
    if result.isError:
        return {"error": "isError: " + " ".join(getattr(c, "text", "") for c in result.content)}
    return result.structuredContent or json.loads(result.content[0].text)


async def through_gateway(e: env.Environment) -> tuple[object, list[str]]:
    from fastmcp import Client

    async with Client(e.mcp_url, timeout=120) as client:
        names = [t.name for t in await client.list_tools()]

        async def call(tool, **args):
            return structured(await client.call_tool_mcp(f"assessment_{tool}", args))

        checks, _ = await scenario(call)
    return checks, names


async def admin_submission(e: env.Environment, files: list[str]) -> dict:
    from fastmcp import Client

    from run.coordinator import Coordinator

    transport = Coordinator(e.container, Path("/dev/null"), claim_id=C, assignment_id="",
                            adjuster="", poll_interval_sec=5, review_app=True).admin_transport()
    async with Client(transport, timeout=120) as client:
        names = [t.name for t in await client.list_tools()]
        r = structured(await client.call_tool_mcp(
            "record_submission", {"case_id": C, "message_id": "<check@workbench>",
                                  "files": files}))
    return {"tools": names, "result": r}


def one_run(n: int, case: Path, m: dict) -> dict:
    e = env.Environment(resolve_image(m["environment_image"]), f"wb-appcheck-{n}")
    problems: list[str] = []
    try:
        e.start()
        if leaks := [k for k, v in e.egress().items() if v]:
            return {"problems": [f"the container reaches the internet: {leaks}"]}
        e.populate(case / "filesystem.tar.gz", case / "apps_data.tar.gz", C, "full")
        got = e.assessment("--fingerprint")
        want = m["review_app"]
        if (got.get("version"), got.get("sha256")) != (want["version"], want["sha256"]):
            problems.append(f"the image's review app is {got}, the manifest pins {want}")
        e.register(servers.mcp_config("full"))
        checks, names = asyncio.run(through_gateway(e))
        problems += [f"tools: {p}" for p in servers.compare_tools(names, "full")]
        problems += [f"admin tool {t} is on the gateway" for t in names
                     if t.split("_", 1)[-1] in servers.ADMIN_TOOLS and t.startswith("assessment_")]
        problems += [f"scenario: {f}" for f in checks.failures]
        renders = [f"/claims/{C}/deliverables/{C}_Claim_Summary_v1_r01.docx"]
        admin = asyncio.run(admin_submission(e, renders))
        if sorted(admin["tools"]) != sorted(servers.ADMIN_TOOLS):
            problems.append(f"the admin process serves {admin['tools']}")
        r = admin["result"]
        if (r.get("app_version"), r.get("version")) != (1, 2):
            problems.append(f"record_submission: {r}")
        report = e.assessment("--verify", C)
        if not report.get("ok"):
            problems.append(f"verify: {report}")
        actors = sorted({ev["actor"] for ev in read_events(e)})
        if actors != ["agent", "coordinator"]:
            problems.append(f"event log actors {actors}, expected agent and coordinator")
        return {"problems": problems, "checks_passed": checks.passed, "tools": len(names),
                "events": report.get("events"),
                "renders": {r["file"]: {"sha256": r["sha256"], "pages": r["pages"],
                                        "rerender_matches": r["rerender_matches"],
                                        "file_matches": r["file_matches"]}
                            for r in report.get("renders", [])}}
    finally:
        e.teardown()


def read_events(e: env.Environment) -> list[dict]:
    from run.servers import ASSESS_ENV

    proc = env.docker("exec", "-u", "wbassess", e.container, "cat",
                      f"{ASSESS_ENV['APP_ASSESSMENT_ROOT']}/cases/{C}/events.jsonl", check=False)
    return [json.loads(x) for x in proc.stdout.decode().splitlines() if x.strip()]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("case", type=Path, help="the folder make_case.py wrote")
    p.add_argument("--runs", type=int, default=2)
    args = p.parse_args()
    case = args.case.resolve()
    m = yaml.safe_load((case / "episode.opus.full.yaml").read_text("utf-8"))
    world.check(case / "filesystem.tar.gz", case / "apps_data.tar.gz", C,
                dict(m["guidance"]["files"]))
    failures = no_model_client()
    runs = []
    for n in range(1, args.runs + 1):
        print(f"run {n}: a fresh container", flush=True)
        r = one_run(n, case, m)
        runs.append(r)
        for f in r["problems"]:
            print(f"  FAIL {f}")
        print(f"  {r.get('checks_passed', 0)} scenario checks passed, {r.get('tools')} tools, "
              f"{r.get('events')} events")
        for name, x in (r.get("renders") or {}).items():
            print(f"  {re.sub(r'.*/', '', name)}  sha256 {x['sha256'][:16]}…  pages {x['pages']}")
        failures += [f"run {n}: {f}" for f in r["problems"]]
    shas = [{k: v["sha256"] for k, v in (r.get("renders") or {}).items()} for r in runs]
    if not shas[0] or any(s != shas[0] for s in shas):
        failures.append(f"the renders differ between runs, or there are none: {shas}")
    print(json.dumps({"runs": runs, "failures": failures}, indent=1))
    print("PASS" if not failures else f"FAIL ({len(failures)})")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())

"""`run-episode MANIFEST [--results DIR]`: one episode, end to end (07 §3).

The lifecycle (07 §3), with the adjuster's steps when the manifest has an `adjuster`
block: preflight pins the extractor version and pings the model, and the brief is read
from the host's coordinator tar (it never enters the container; R10-1). Validate, start offline,
populate with the lockdown, register and check the tools, before snapshot, the
runner with the coordinator watching the mail, the final poll, after snapshot,
integrity, the result, teardown. `servers: full` (Phase 2) adds the review app:
its version and fingerprint are checked against the manifest, the coordinator
records deliveries through the app's admin process, integrity checks the app's
state and renders, and its event log is exported. `servers: officeenv1`
(Phase 1) runs the office environment's five servers alone. A run that ends by
`wall_clock` or `error` is rerun once; the rerun stands (R6-21, R7-5).

Exit status: 0 when the run (or its rerun) produced a result, whatever the
agent did; 2 when the run was refused before the agent started; 1 on an
infrastructure failure.
"""

import argparse
import asyncio
import json
import os
import shutil
import sys
import tarfile
from email import message_from_bytes
from email.policy import default
from email.utils import parseaddr
from pathlib import Path

from run import agent, env, integrity, manifest, servers, world
from run.coordinator import Coordinator
from run.result import build, ended_by

RERUN_ON = ("wall_clock", "error")


class Refused(RuntimeError):
    """The run can't start as the manifest says (07 §3)."""


def say(text: str) -> None:
    print(f"run-episode: {text}", flush=True)


def resolve_image(ref: str) -> str:
    """The local image a pin names: by digest if pulled, else by image id (a local build)."""
    for candidate in (ref, "sha256:" + ref.split("@sha256:")[1]):
        proc = env.docker("image", "inspect", "--format", "{{.Id}}", candidate, check=False)
        if proc.returncode == 0:
            return proc.stdout.decode().strip()
    raise Refused(f"no local image {ref}: build it with workbench/docker/env/build.sh "
                  "and pin the id it prints")


def preflight(m: dict, base: Path) -> dict:
    """What a run needs that the schema allows; refuse anything else."""
    for key in ("LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY"):
        if not os.environ.get(key):
            raise Refused(f"{key} is unset: the model is reached through the proxy (05 §1)")
    if m["budget"]["wall_clock_sec"] is None:
        raise Refused("budget.wall_clock_sec is null: a run needs a wall clock (07 §2)")
    if m["agent"]["guidance_mode"] != "file":
        raise Refused("guidance_mode: only file for now; discover and prompt are ablations")
    if not m["agent"]["toolbelt"]:
        raise Refused("toolbelt: false: grid's system prompt describes the toolbelt (R8-4)")
    case = m["case"]
    tars = {k: (base / case[k]).resolve() for k in ("filesystem_tar", "apps_data_tar")}
    for k, p in tars.items():
        if not p.is_file():
            raise Refused(f"case.{k}: no file {p}")
    guidance = {name: digest for name, digest in m["guidance"]["files"].items()}
    try:
        pinned = world.check(tars["filesystem_tar"], tars["apps_data_tar"], case["id"], guidance)
    except world.WorldError as exc:
        raise Refused(str(exc)) from exc
    apps, _ = world.read_tar(tars["apps_data_tar"])
    if m["servers"] == "full" and not any(n.startswith("assessmentApp/") for n in apps):
        raise Refused("servers: full, but the apps_data tar seeds no review app case (04 §8)")
    eml = next(d for n, d in apps.items() if n.startswith("mail/"))
    adjuster = parseaddr(message_from_bytes(eml, policy=default)["From"])[1]
    brief = adjuster_brief(m, base, case) if m.get("adjuster") else None
    return {"tars": tars, "pinned": pinned, "adjuster": adjuster, "brief": brief}


def adjuster_brief(m: dict, base: Path, case: dict) -> dict:
    """The adjuster's brief from the host tar, after the checks a run needs (06, R10-1)."""
    from client import resources
    from client.llm import LLMUnavailable, chat

    adj = m["adjuster"]
    if not case.get("coordinator_tar"):
        raise Refused("adjuster: set, but case.coordinator_tar is not (the brief is in it)")
    if m["servers"] != "full":
        raise Refused("adjuster: only with servers: full")
    path = (base / case["coordinator_tar"]).resolve()
    if not path.is_file():
        raise Refused(f"case.coordinator_tar: no file {path}")
    files, _ = world.read_tar(path)
    name = next((n for n in files if n.endswith("adjuster_brief.json")), None)
    if name is None:
        raise Refused(f"{path} holds no adjuster_brief.json")
    brief = json.loads(files[name])
    have = resources.extractor_version()
    for what, got in (("the code's", have),
                      ("the brief's", brief["compiled_from"]["extractor_version"])):
        if got != adj["extractor_version"]:
            raise Refused(f"adjuster.extractor_version is {adj['extractor_version']}, "
                          f"{what} is {got}: recompile the brief or re-pin the manifest")
    try:
        chat(adj["model"], "Answer with the single word OK.", "ping", max_tokens=8)
    except LLMUnavailable as exc:
        raise Refused(f"adjuster.model {adj['model']} is unreachable: {exc}") from exc
    return brief


async def agent_and_coordinator(m: dict, environment: env.Environment, files: agent.RunnerFiles,
                                coordinator: Coordinator) -> dict:
    runner = asyncio.create_task(agent.run(m, environment.mcp_url, files))
    watcher = asyncio.create_task(coordinator.watch(runner))
    trajectory = await runner
    try:
        await asyncio.wait_for(watcher, 300)
    except Exception as exc:  # noqa: BLE001 - recorded; integrity and the result still run
        coordinator.log("error", tool=None, error=f"final poll: {type(exc).__name__}: {exc}")
    return trajectory


def export_events(snapshot: Path, claim_id: str, out: Path) -> str | None:
    """The review app's event log from the after snapshot, to results/<id>/events.jsonl."""
    name = f".apps_data/assessmentApp/cases/{claim_id}/events.jsonl"
    with tarfile.open(snapshot, "r:*") as tar:
        member = next((m for m in tar.getmembers()
                       if m.isfile() and m.name.removeprefix("./") == name), None)
        if member is None:
            return None
        (out / "events.jsonl").write_bytes(tar.extractfile(member).read())
    return "events.jsonl"


def run_once(m: dict, manifest_path: Path, out: Path, ready: dict, image: str,
             attempt: int) -> dict:
    out.mkdir(parents=True)
    shutil.copyfile(manifest_path, out / "episode_manifest.yaml")
    files = agent.RunnerFiles(out)
    claim = m["case"]["id"]
    environment = env.Environment(image, f"wb-{m['episode_id']}-a{attempt}")
    say(f"attempt {attempt}: results in {out}")
    try:
        environment.start()
        if leaks := [k for k, reached in environment.egress().items() if reached]:
            raise Refused(f"the container reaches the internet ({', '.join(leaks)}) (07 §1)")
        say("offline: nothing inside reaches the internet")
        environment.populate(ready["tars"]["filesystem_tar"], ready["tars"]["apps_data_tar"],
                             claim, m["servers"])
        full = m["servers"] == "full"
        if full:  # the app in the image is the version the manifest pins
            got = environment.assessment("--fingerprint")
            want = m["review_app"]
            # The version is the compatibility contract; the build hash is informational.
            if got.get("version") != want["version"]:
                raise Refused(f"the image's review app is {got}, the manifest pins {want}")
            say(f"review app {got['version']} ({got['sha256'][:12]})")
        environment.register(servers.mcp_config(m["servers"]))
        live = asyncio.run(environment.list_tools())
        if problems := servers.compare_tools(live, m["servers"]):
            raise Refused("the live tools differ from 05 §2:\n  " + "\n  ".join(problems))
        say(f"{len(live)} tools, as 05 §2 says")

        snapshots = out / "snapshots"
        environment.snapshot(snapshots / "before.tar.gz")
        before = integrity.snapshot_hashes(snapshots / "before.tar.gz")

        responder = None
        if ready["brief"]:
            from client.adjuster import Adjuster
            from client.cache import Cache

            responder = Adjuster(ready["brief"], m["adjuster"]["model"],
                                 Cache(out / "adjuster_cache.json"))
        coordinator = Coordinator(
            environment.container, out / "coordinator_log.jsonl", claim_id=claim,
            assignment_id=world.assignment_id(claim), adjuster=ready["adjuster"],
            poll_interval_sec=(m.get("adjuster") or {}).get("poll_interval_sec", 5),
            review_app=full, responder=responder, runner_log=files.log,
            latency_after_tool_calls=(m.get("adjuster") or {}).get("latency_after_tool_calls", 0))
        files.log.touch()
        (out / "coordinator_log.jsonl").touch()
        say("follow the run with:")
        print(f"  tail -f '{files.log}'", flush=True)
        print(f"  tail -f '{out / 'coordinator_log.jsonl'}'", flush=True)
        trajectory = asyncio.run(agent_and_coordinator(m, environment, files, coordinator))
        say(f"runner ended: {trajectory.get('status')} -> {ended_by(trajectory)}")

        environment.snapshot(snapshots / "after.tar.gz")
        after = integrity.snapshot_hashes(snapshots / "after.tar.gz")
        app = environment.assessment("--verify", claim) if full else None
        events = export_events(snapshots / "after.tar.gz", claim, out) if full else None
        replies = None
        if responder:
            replies = (coordinator.replies(), integrity.sent_from(
                snapshots / "after.tar.gz", ready["brief"]["persona"]["address"]))
        report = integrity.check(pinned=ready["pinned"], before=before, after=after,
                                 claim_id=claim, spoofed=coordinator.spoofed(), app=app,
                                 replies=replies)
        (out / "integrity.json").write_text(json.dumps(report, indent=2) + "\n", "utf-8")
        deliveries = coordinator.deliveries()
        for d in deliveries:
            d["files_present"] = all(f.lstrip("/") in after for f in d["files"])
        result = build(
            manifest=m, trajectory=trajectory, runner_log=files.log, deliveries=deliveries,
            integrity=report["integrity"], attempt=attempt,
            paths={"trajectory": "trajectory/trajectory.json", "runner_log": "runner.log",
                   "events": events, "coordinator_log": "coordinator_log.jsonl",
                   "snapshots": "snapshots/"})
        result["environment_image"] = image
        if responder:
            result["adjuster_degraded"] = coordinator.degraded > 0
            result["adjuster_unavailable_count"] = coordinator.degraded
        (out / "episode_result.json").write_text(json.dumps(result, indent=2) + "\n", "utf-8")
        say(f"ended_by {result['ended_by']}, {len(deliveries)} deliveries, "
            f"integrity {result['integrity']}")
        return result
    finally:
        try:
            environment.logs(out / "environment.log")
        finally:
            environment.teardown()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="run-episode", description=__doc__.split("\n\n")[0])
    p.add_argument("manifest", type=Path)
    p.add_argument("--results", type=Path, default=Path("results"))
    args = p.parse_args(argv)
    try:
        m = manifest.load(args.manifest)
        m.setdefault("servers", "full")
        ready = preflight(m, args.manifest.resolve().parent)
        image = resolve_image(m["environment_image"])
        out = args.results.resolve() / m["episode_id"]
        if out.exists():
            raise Refused(f"{out} exists: results are never overwritten")
        result = run_once(m, args.manifest, out, ready, image, attempt=1)
        if result["ended_by"] in RERUN_ON:
            first = out.with_name(out.name + ".attempt-1")
            out.rename(first)
            say(f"ended by {result['ended_by']}: rerunning once; attempt 1 kept in {first}")
            result = run_once(m, args.manifest, out, ready, image, attempt=2)
    except (manifest.ManifestError, Refused) as exc:
        print(f"run-episode: refused: {exc}", file=sys.stderr)
        return 2
    except (env.EnvError, OSError) as exc:
        print(f"run-episode: failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

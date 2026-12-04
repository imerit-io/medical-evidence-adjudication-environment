# run/

`run-episode` runs one case with one model, end to end: it starts the sandbox, loads the case, runs the agent with the simulated adjuster answering its mail, checks the run and writes its results. The root `quickstart.sh` calls it once per episode; this page is for running it yourself.

## Running an episode

On Linux with Docker, from the repo root:

```bash
set -a; . ./.env; set +a                 # LITELLM_PROXY_API_BASE and LITELLM_PROXY_API_KEY
cd workbench/run
uv run run-episode /path/to/<claim_id>/episode.mymodel.yaml --results ../../results
```

The manifest is a case's `episode.yaml` template with its placeholders filled in (the root README's "Running by hand" shows how), kept in the case's folder next to the tars. The run prints two `tail -f` lines: one for the agent runner, one for the adjuster.

**Exit status:** 0 when a result was written, whatever the agent did; 2 when the run was refused before the agent started; 1 on an infrastructure failure. A run that ends by `wall_clock` or `error` is rerun once, and the first attempt is kept as `<episode_id>.attempt-1`.

## The manifest

`episode.yaml` pins everything a run uses:

| Field | What |
|---|---|
| `episode_id` | Names the results folder and the containers |
| `environment_image` | The `workbench-env` image, by id: `workbench-env@sha256:<id>` |
| `servers` | `full`: the office environment's servers plus the review app |
| `case` | The world tars, the adjuster's brief and the answer folder, relative to the manifest |
| `guidance`, `review_app` | The reference documents and the review app the case was built for |
| `agent` | The model, its harness and settings, and the first message |
| `budget` | Maximum steps, wall clock and per-tool-call timeout |
| `adjuster` | The adjuster's model and how quickly it replies |

The schema is `src/run/data/episode_manifest.schema.json`. A manifest that doesn't validate stops the run before anything starts.

## What a run does

1. **Preflight.** Validates the manifest, checks the world tars and the guidance files, checks that the adjuster's model answers. Anything wrong is refused before a container starts.
2. **Offline start.** An internal Docker network with no route out, the environment container, and a forwarder for the gateway port only. If anything inside can reach the internet, the run is refused.
3. **Populate.** Loads the agent's files, then the mail and the review app's seed, and locks them down. Checks that the image's review app is the version the manifest names, registers the servers and checks the live tool list.
4. **The episode.** A snapshot of the world, then the office environment's agent runner on your model. Alongside it, the coordinator watches the mail: it answers the agent's requests as the adjuster and records each delivery through the review app. The agent is stopped at the wall clock.
5. **After.** A second snapshot, a replay of the review app's events, the integrity checks, then `episode_result.json`, and teardown.

## What a run leaves (`results/<episode_id>/`)

| File | What |
|---|---|
| `episode_manifest.yaml` | The manifest as run |
| `trajectory/trajectory.json`, `trajectory/inputs/` | The agent's full trajectory, and what it was given |
| `runner.log` | The agent runner's log (JSON lines) |
| `coordinator_log.jsonl` | Every mail classified: deliveries, requests to the adjuster, its decisions and replies |
| `events.jsonl` | The review app's event log: everything the agent did in it |
| `snapshots/before.tar.gz`, `after.tar.gz` | The world before and after |
| `adjuster_cache.json` | The adjuster's readings and wordings, for an identical replay |
| `integrity.json` | The integrity checks |
| `episode_result.json` | How it ended, the deliveries, turns, tool calls and tokens |
| `environment.log` | The container's log |

## The adjuster

The manifest's `adjuster` block sets its model, and `case.coordinator_tar` holds its brief for the case. It uses the same `LITELLM_PROXY_…` keys as the agent. Replies go out on the agent's thread after a few more of the agent's tool calls, and none after a delivery. If the adjuster's model fails mid-run, the agent gets a fixed "not available" reply and `episode_result.json` says `adjuster_degraded`.

## Tests

```bash
cd workbench/run && uv run pytest
```

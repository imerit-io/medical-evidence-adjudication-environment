# workbench/

The claim-review benchmark, built on the office environment.

`office-environment/` is the generic harness. It gives you a sandboxed container with MCP servers (files, mail, documents and more) and an agent runner that drives a model through them. It knows nothing about claims.

The workbench adds what a claim review needs, on top of that harness and without changing it:

- **A review app for the agent to work in.** It's an MCP server inside the container that holds the claim review: the documents the agent has read, the chronology, the findings and the delivered review. It stores, checks structure and renders, and it never suggests or judges.
- **A simulated adjuster to talk to.** The agent mails the adjuster for records it doesn't have. A small model reads each mail, fixed code decides the answer from the case's brief, and the model words the reply.
- **A stricter episode runtime.** Every run is fully offline, the world is locked down, the run is checked for integrity afterwards, and the before and after states are kept.
- **The reference material** a reviewer works from: the guidance documents, the claim summary schema and the taxonomy of document types.

## What's here

| Folder | What it is |
|---|---|
| `run/` | `run-episode`: runs one case with one model, end to end, and writes its results. See [`run/README.md`](run/README.md) |
| `grade/` | `grade-episode`: grades one finished episode against its case's answers and writes `evaluation.json`. See [`grade/README.md`](grade/README.md) |
| `assessment/` | The review app: the MCP server the agent reviews the claim in. See [`assessment/README.md`](assessment/README.md) |
| `client/` | The simulated adjuster: read, decide, word. See [`client/README.md`](client/README.md) |
| `taxonomy/` | The document kinds, document types and review sections the review app uses |
| `data/` | The guidance and reference documents every case ships with |
| `docker/env/` | `build.sh`: the `workbench-env` image, the office environment's image plus the review app |
| `scripts/` | `run-eval.sh`, which the root `quickstart.sh` runs; `test-all.sh` |

## How a run fits together

1. **The case** comes as a folder: the agent's files, the mail and app seed, the adjuster's brief, and `answers/` with the ground truth, which never enters the container.
2. **`run-episode`** starts the `workbench-env` container offline and loads the case into it. It registers the office environment's servers plus the review app, and starts the office environment's agent runner on your model.
3. **The agent** reads its assignment email, works the claim with the tools, mails the adjuster when it needs to, and delivers its review through the review app.
4. **After the run**, `run-episode` snapshots the world, replays the review app's event log, runs the integrity checks and writes `results/<episode_id>/`. The trajectory and the deliveries are there, ready for evaluation.

The easiest way to run it is `bash quickstart.sh` from the repo root (see the [root README](../README.md)).

## Tests

```bash
bash workbench/scripts/test-all.sh     # every package's tests and lint (Linux or macOS)
```

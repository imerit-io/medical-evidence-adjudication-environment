# Grid runner

Runs every task × model × repeat through the environment, agent and grading
runners, several at once, and records each run's state in SQLite. A stopped
grid resumes where it left off.

```bash
cd grid
uv sync --locked
uv run --locked python -m grid validate <grid.json>
uv run --locked python -m grid run <grid.json>
uv run --locked python -m grid status <grid.json>
uv run --locked python -m grid serve <grid.json>   # dashboard API on 127.0.0.1:7070 (not 7000: macOS AirPlay listens there)
```

`agents/.env` and `grading/.env` need the provider keys for the models and the
judge. Each runner reads its own file, and so does the
simulated human (`human`, below), from `agents/.env`. The grid itself never
reads keys. `validate` asks each runner whether its keys are present and
prints only the key names that are missing. For `openrouter/` models it also
checks OpenRouter's public model list, and fails on a model it no longer
serves. Then it makes one short call per model through the agent runner
(same keys, proxy and `extra_args` as a run), asking it to call a dummy tool:
an error that will repeat (model not found, bad key, no credits, no access,
bad request; HTTP 400, 401, 402, 403, 404 or 422) fails the check. A temporary error (rate limit, timeout, 5xx,
dropped connection), or a model that writes the call as text or doesn't call
the tool, is a warning. `--no-keys` skips
this along with the key check.

### Platform

Grids run on Linux (and macOS for local work). Windows is untested, and these
are known to break there:

- Grading imports the Unix-only `resource` module
  (`grading/runner/utils/metrics.py`, `evals/llm_code_verifier/main.py`).
- Killing a timed-out preflight probe uses Unix process groups (`os.killpg`).
- Four grid tests fail on Windows only (CRLF line endings, backslash paths,
  `SIGKILL`, and the probe-kill test, which uses `sh`, `ps` and process
  groups).

## Inputs

Tasks use the HuggingFace task-dataset layout:

```
<inputs>/
  tasks_and_rubrics.json              [{task_id, task_name, world_id, prompt,
                                        rubric: [{verifier_id?, criteria}],
                                        task_input_files?}]
  world_descriptions.json             optional, [{world_id, ...}]
  world_files_zipped/<world_id>.zip   filesystem/ and optional .apps_data/
  task_files/<task_id>/               optional overlay: filesystem/, .apps_data/
```

Keep real inputs and outputs outside the repository. Point `inputs` and
`output_dir` in grid.json at them.

`models.json` lists the models being tested:

```json
[{"id": "model-a", "label": "Model A", "model": "openrouter/vendor/model-a",
  "context_window_tokens": 200000, "extra_args": {}, "max_concurrency": 2}]
```

- `id` names the run directories.
- `context_window_tokens` is required. The agent runs with
  `CONTEXT_WINDOW_FALLBACK_ENABLED=false`, so an unknown window fails instead of
  being assumed.
- `max_concurrency` (optional) caps the model's runs in flight, which keeps
  them under its rate limit.

`grid.json` (relative paths resolve against its folder):

| Key | Default | |
|---|---|---|
| `grid_id` | file name | Names the output folder |
| `inputs` | grid.json's folder | The inputs folder above |
| `models` | `models.json` | |
| `tasks` | `"all"` | Or a list of task ids |
| `repeats` | 1 | Runs per task × model |
| `max_parallel` | 2 | Environments at once, one port each |
| `max_attempts` | 3 | Per run, counted separately for the agent and for grading |
| `port_base` | 8100 | Ports are taken from here up, skipping busy ones |
| `judge` | required | `{"model": ..., "extra_args": ...}` |
| `agent_config` | `defaults/agent_config.json` | react_toolbelt_agent, 50 steps, 1 h wall clock, append-only scratchpad on (a custom `agent_config` turns it off unless it sets `"scratchpad": true`) |
| `system_prompt` | `defaults/system_prompt.md` | A task prompt with a short "Working on your own" section (text messages aren't read until `final_answer`, so ask with a tool if one is given; files are in the filesystem; save files with a tool), plus `defaults/scratchpad_prompt.md` when the scratchpad is on |
| `mcp_config` | `defaults/mcp_config.json` | All nine servers, each with its own venv Python over stdio |
| `eval_configs`, `scoring_config` | `defaults/` | `output_llm` criteria, plain average |
| `env_image` | built from the checked-out `environment/` and `mcp_servers/` | Pin an existing image |
| `output_dir` | `runs` | |
| `pass_score` | 1.0 | The score a run needs to count as a pass on the leaderboard |
| `agent_grace_sec` | 600 | Seconds past the agent's own wall clock before the grid kills it (scored as a timeout) |
| `grading_timeout_sec` | 3600 | Seconds before the grid kills a grading attempt and reruns grading |
| `human` | off | `{"model": ..., "extra_args": ..., "max_questions": null}`: a simulated human the models can ask (below). `max_questions` is a whole number or null; `extra_args` can't set `model`, `messages` or `tools` |

Each rubric criterion becomes one `output_llm` verifier. The first one is the
primary objective.

### Simulated human

With `human` set, every run gets one more MCP server, `human_server`, with one
tool: `ask_human(question)`. The model being tested uses it to ask the person
who assigned the task. An LLM (`human.model`, the same one for every model in
the grid) plays that person. It knows:

- the task prompt
- its persona: `world_descriptions.json` → `{"world_id": ..., "human":
  {"persona": "..."}}`. Without one, it's accommodating and answers in one to
  three sentences.
- `.apps_data/human/knowledge.md` in the world zip or task overlay: what it
  knows from memory
- the names of the files in `.apps_data/human/files/`. It doesn't read them.
  Like a person, it answers from memory, points to a path in the agent's files,
  or shares one of its own files. A shared file is uploaded to
  `/from_user/<name>` in the agent's filesystem (two files with the same name
  get `name-2.ext`), and the reply ends with `Shared: /from_user/<name>`.

Shared files are new files in the final state, so rubrics that check outputs
should expect them under `/from_user/`.

- The human keeps the conversation for the run, so follow-ups make sense.
- Past `max_questions`, or when its model call fails after retries, it
  replies that the human is unavailable and the agent should proceed. A
  failed call doesn't use up a question.
- If a file can't be shared (the upload fails, or it names a file it doesn't
  have), the reply says so and tells the agent to proceed without it.
- `validate` checks that its provider key is in `agents/.env`. Its token use
  is logged to the run's `human.log` only, not counted on the leaderboard.

**Where it runs.** The human runs on the host, outside the sandbox, the same
way the agent runner does. The grid starts one human server per agent attempt
(`grid/grid/human.py`) and points `human_server` in `/apps` at it over HTTP.
Model code in the sandbox can't read the human's provider key or its folder,
however it gets past the code sandbox, because neither is in the container:

- `.apps_data/human/` is left out of the tarballs the sandbox is populated with
  and laid out on the host instead (`.cache/humans/`).
- The server reads its key from `agents/.env` with dotenv, as the agent runner
  does. Nothing with a key is posted to the environment or written to the run.
- Shared files go into the sandbox through the environment's `/data/populate`,
  extracted at `/filesystem` as `from_user/<name>`. If the agent turns
  `/from_user/` or a file in it into a symlink out of `/filesystem`, the share
  is refused. A share does replace a file the agent itself wrote at the same
  path.
- The sandbox reaches the server at `host.docker.internal` (mapped to
  `host-gateway` on every container), under a random path token per run.
  With the token, a caller can only ask the human, which the agent can
  already do.
- The server listens on the default bridge's gateway on native Linux (for
  example `172.17.0.1`), and on `127.0.0.1` with Docker Desktop, where the
  bridge is in a VM. Never on `0.0.0.0`.
- It stops with its run, and on its own if the grid process dies.
- The grid installs its dependencies (`uv sync --locked` in
  `mcp_servers/human`) when a grid with `human` starts. Nothing to set up.

On Linux, a firewall that drops traffic from Docker's bridge to the host (ufw's
default) blocks it. The run then fails at `apps_starting` with "the sandbox
can't reach ...". Allow it with `sudo ufw allow in on docker0`.

## What a run does

1. Start the environment container on its own port, through the Docker Engine
   API (the `docker` Python package): the grid's image, named
   `eval-harness-grid-<pid>-<port>`, bound to 127.0.0.1 only. Only the image
   build goes through the CLI (`docker compose build`), since it needs
   BuildKit.
2. Populate the world, then the task overlay. Snapshot that state as
   `initial.zip`: grading compares the final state against it.
3. `POST /apps` with the MCP config (with `human`, the human server's env filled in for this task).
4. Run the agent, with `FILE_LOGGING` writing its events to `agent_events.jsonl`.
5. Snapshot the final state (`final.zip`), then stop the environment.
6. Grade.

Errors are told from fails like this:

| Result | Outcome |
|---|---|
| Agent `completed` or `failed` | Graded and counted |
| Agent `error` with a wall-clock fault | Counted as a fail, score 0 |
| Any other agent `error`, `cancelled`, infra failure (`/apps` 503, Docker, a dropped sandbox connection, a full disk) or an unexpected worker error | Agent rerun, with backoff |
| Grading not `completed` with a score (a verifier raised or errored, e.g. a judge API or auth failure, after the judge's own 5 retries) | Grading rerun on the same trajectory and snapshots; no score is recorded |
| Grading killed at `grading_timeout_sec` | Grading rerun |
| `max_attempts` used | `gave_up` |

The image is built once per grid and tagged after the git trees it's built
from (`eval-harness-environment:tree-<hash>` of `environment/` and
`mcp_servers/`), so commits that don't touch them reuse it. Uncommitted changes
there give a `-dirty` tag, rebuilt on each `run`; the image a rebuild replaces
is removed. `manifest.json` records the image and the commit.

### Container cleanup

Every container a grid starts is removed, however the grid ends:
- **A run that finishes, fails or is stopped** removes its own container, even
  when Stop or Ctrl+C lands mid-teardown.
- **A grid that stops** then removes any of its containers that are left.
- **A grid process that dies** (a crash, `kill -9`, a closed terminal) is
  covered by a watchdog. It's a small detached Python process started with the
  first environment. It removes that process's containers within about 5 seconds of
  the process exiting.
- **On start**, a grid removes containers left by grid processes that are no
  longer running. `python -m grid clean` does the same on demand.

Containers carry the pid of the process that started them (the
`eval-harness.grid.owner` label), so a grid never removes another live grid's
containers.

## Output

```
<output_dir>/<grid_id>/
  grid.db            runs, attempts, events (SQLite)
  grid.log           the grid's own output (preflight, scheduler, worker errors)
  results.csv, results.json   the export, written when the grid finishes
  manifest.json      image, commit, tasks, models, judge
  <task_id>/<model_id>/r<repeat>/a<attempt>/
    initial.zip, final.zip, trajectory.json, grades.json (latest), grades.<n>.json (each grading attempt)
    agent_events.jsonl, agent.stdout.log, grading.<n>.stdout.log, env.log
    initial_messages.json, agent_config.json, verifiers.json, ...
<output_dir>/.cache/  packed worlds, reused across runs and grids
```

Ctrl-C stops the grid and tears down its environments. `run` again resumes,
and interrupted runs start a new attempt.

## Dashboard

`serve` runs the dashboard, its API and the scheduler in one process, bound to
127.0.0.1. Open `http://127.0.0.1:7070/` and start the grid from Setup (or
pass `--start`). The screens: Setup (the grid, preflight, smoke test), Mission
Control (progress, the task × model board, activity, workers, pause and stop),
Live Map (tool calls as they happen; focus on one run with its world's files;
replay a finished run), run detail, Leaderboard and Infra. The UI is plain
HTML, CSS and JavaScript in `grid/grid/static/`; see its README.

On a remote machine, forward the port (`ssh -L 7070:127.0.0.1:7070 host`)
rather than binding to a public address: the API has no authentication.

### API

Everything under `/api`:

| Method | Path | |
|---|---|---|
| GET | `/grid` | Config: worlds, tasks, models, totals, image |
| GET | `/preflight[?refresh=1]` | The `validate` checks (cached) |
| POST | `/grid/start`, `/grid/pause`, `/grid/resume`, `/grid/cancel` | Pause lets runs in flight finish; cancel stops them and requeues them |
| POST, GET | `/smoke` | Start, or check, one run per model on the first task, in its own `<grid_id>-smoke` grid |
| GET | `/summary` | Counts, tokens, ETA, workers |
| GET | `/runs[?task=&model=&state=]` | One row per run |
| GET | `/runs/{id}` | Detail: attempts, per-call usage, final answer, per-criterion grades |
| GET | `/runs/{id}/events[?after=seq]` | The run's events |
| POST | `/runs/{id}/retry` | Rerun a finished run with a fresh attempt budget (starts the grid if it's idle) |
| GET | `/runs/{id}/trajectory`, `/grades`, `/files/{path}` | Raw files of the latest attempt |
| GET | `/worlds/{id}/files` | The world's files, as paths the agent sees |
| GET | `/leaderboard` | Per model: mean score ± 95% CI, pass rate, tokens, time, errors, fails, tool use; task × model matrix |
| GET | `/export.csv`, `/export.json` | Results |
| GET | `/stream[?run=&kinds=&after=]` | Server-sent events, one JSON event per message |

A new stream starts with the latest 200 events unless `after` is given, and
a reconnect resumes from `Last-Event-ID`. The fixtures in `grid/grid/static/mock/`
show every response's shape.

Events come from three places, normalized into one shape (`seq, ts, run_id,
model_id, task_id, kind, server, tool, ref, args_preview, ok, duration_ms,
tokens, text, state, path`):

- **The agent's log.** `FILE_LOGGING` writes `agent_events.jsonl`, which the
  grid tails while the agent runs. Kinds: `step` (one model call, with tokens
  and latency), `tool_call` and `tool_result` (server and tool split from the
  `{server}_{tool}` name, paired by `ref` and timed), `reasoning`, `response`,
  `toolbelt`, `compaction`, `final_answer`.
- **Grading's output.** The judge's start and result lines become
  `grading_progress`, and the final score becomes `grade`, with each
  criterion's score, judge verdict and rationale.
- **The grid itself.** `run_state` on every state change, `infra` for errors
  and retries, and `grid_state` for the grid as a whole.

Previews are clipped (300 characters for arguments and results, 2,000 for
text), and image results show as `[image]`. The full content stays in the
attempt's files.

### Leaderboard rules

Only scored runs count. A failed agent or a wall-clock timeout counts against
the model. Runs that gave up after `max_attempts` infra or grading errors are
left out of the score and reported as `gave_up`, and `errors` counts the extra
attempts, so a flaky provider is visible without lowering the score. A run
passes at `pass_score`.


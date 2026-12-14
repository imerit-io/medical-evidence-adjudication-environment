# assessment/

The review app (spec 04): the claim review workspace the agent works in. It is
an MCP server that runs inside the `workbench-env` container. It stores,
checks structure and renders, and never suggests or judges (R6-3). It makes no
model calls (04 §1).

## Processes

| Command | Started by | Tools |
|---|---|---|
| `assessment` | the gateway (`POST /apps`), as `wbassess` through setpriv | the 18 agent tools (04 §5) |
| `assessment --admin` | the coordinator, `docker exec -i -u wbassess` | `record_submission`, `deliver_documents` (04 §9) |
| `assessment --verify CASE` | `run-episode`, after the run | none: replays the log, re-renders each render, prints JSON (07 §5 check 5) |
| `assessment --fingerprint` | `run-episode`, before registering | none: version and sha256 of the sources, which the manifest pins (R9-7) |

Both servers share one state and one lock. The environment variables are:
- `APP_ASSESSMENT_ROOT`: the state, default `/.apps_data/assessmentApp`;
- `APP_FS_ROOT`: the claim folders, default `/filesystem`;
- `MCP_TRANSPORT=stdio` and `USE_INDIVIDUAL_TOOLS=true`, as for the office environment's servers.

## Code

| Module | What |
|---|---|
| `main.py` | the MCP server: strict input models (`GeminiBaseModel`, `additionalProperties: false`), schemas flattened with the shared library, text plus `structuredContent` results |
| `tools.py` | one function per tool; errors are values, batches partly succeed (04 §5.7) |
| `rules.py` | the structural rules (04 §4), read from the taxonomy |
| `store.py` | the case files under one `flock`, atomic writes, ids from the event log (04 §8) |
| `events.py` | replaying the event log (04 §7) |
| `render.py` | one layout, two formats: deterministic docx (python-docx) and pdf (reportlab, `invariant=1`) (04 §6, R9-4) |

## Running it locally

```bash
cd workbench/assessment
uv sync
uv run assessment --fingerprint
uv run pytest                     # the taxonomy tests; the app's tests are deferred (R9-2)
```

`uv sync` reads the office environment's shared library (`mcp-shared`) from
`office-environment/mcp_servers/mail/packages/`. In the image, the same path is the
base image's own copy (`docker/env/Dockerfile`). The app runs end to end
through the gateway with `examples/toy-01/review_app_check.py` (see
`run/README.md`).

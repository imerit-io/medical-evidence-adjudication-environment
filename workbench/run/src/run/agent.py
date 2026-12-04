"""The office environment's agent runner as a subprocess (05 §1, §4; 07 §3 step 7).

Nothing is imported from the office environment (R1-2): the run writes the
runner's input files and starts `python -m runner.main` in
`office-environment/agents`.

The system prompt is grid's, as the office environment runs
`react_toolbelt_agent` today: `system_prompt.md`, plus `scratchpad_prompt.md`
when the scratchpad is on (grid `inputs.py`). The runner has no default of its
own, so "the runner's default" in 05 §1 is this pair, copied unchanged into
`data/` (R8-4).
"""

import asyncio
import json
import os
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

GRACE_SEC = 600  # past the runner's own wall clock, as grid's agent_grace_sec
REPO = Path(os.environ.get("WB_REPO", Path(__file__).resolve().parents[4]))


def system_prompt(scratchpad: bool) -> str:
    data = files(__package__).joinpath("data")
    text = data.joinpath("system_prompt.md").read_text("utf-8").strip()
    if scratchpad:
        text += "\n\n" + data.joinpath("scratchpad_prompt.md").read_text("utf-8").strip()
    return text


def agent_config(manifest: dict) -> dict:
    agent, budget = manifest["agent"], manifest["budget"]
    return {
        "agent_config_id": agent["harness"],
        "agent_name": "React Toolbelt Agent",
        "agent_config_values": {
            "max_steps": budget["max_steps"],
            "wall_clock_timeout_sec": budget["wall_clock_sec"],
            "tool_call_timeout_sec": budget["tool_call_timeout_sec"],
            "use_toolbelt": agent["toolbelt"],
            "scratchpad": agent["scratchpad"],
            "context_window_tokens": agent["context_window_tokens"],
        },
    }


@dataclass
class RunnerFiles:
    directory: Path

    @property
    def trajectory(self) -> Path:
        return self.directory / "trajectory" / "trajectory.json"

    @property
    def log(self) -> Path:
        return self.directory / "runner.log"

    @property
    def stdout(self) -> Path:
        return self.directory / "runner.stdout.log"

    @property
    def inputs(self) -> Path:
        return self.directory / "trajectory" / "inputs"


def write_inputs(manifest: dict, out: RunnerFiles) -> list[str]:
    """The runner's input files; returns its arguments after `-m runner.main`."""
    out.inputs.mkdir(parents=True, exist_ok=True)
    agent = manifest["agent"]
    messages = [
        {"role": "system", "content": system_prompt(agent["scratchpad"])},
        {"role": "user", "content": agent["initial_message"]},
    ]

    def write(name: str, value) -> str:
        path = out.inputs / name
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        return str(path)

    args = [
        "--trajectory-id", manifest["episode_id"],
        "--initial-messages", write("initial_messages.json", messages),
        "--agent-config", write("agent_config.json", agent_config(manifest)),
        "--orchestrator-model", agent["model"],
        "--mcp-gateway-actor-id", "target_agent",  # 05 §1, identity
        "--output", str(out.trajectory),
    ]  # fmt: skip
    if agent.get("model_args"):
        args += ["--orchestrator-extra-args", write("orchestrator_extra_args.json",
                                                    agent["model_args"])]
    return args


async def run(manifest: dict, mcp_url: str, out: RunnerFiles) -> dict:
    """Run the agent to its end; return the trajectory (07 §3 steps 7, 9)."""
    args = write_inputs(manifest, out) + ["--mcp-gateway-url", mcp_url]
    for key in ("LITELLM_PROXY_API_BASE", "LITELLM_PROXY_API_KEY"):
        if not os.environ.get(key):
            raise RuntimeError(f"{key} is unset: the model is reached through the proxy (05 §1)")
    env = dict(os.environ, FILE_LOGGING="true", FILE_LOG_PATH=str(out.log),
               CONTEXT_WINDOW_FALLBACK_ENABLED="false")  # never guess a window (R8-5)
    limit = manifest["budget"]["wall_clock_sec"] + GRACE_SEC
    with open(out.stdout, "wb") as stdout:  # noqa: ASYNC230 - opened once, before the runner
        proc = await asyncio.create_subprocess_exec(
            "uv", "run", "--locked", "python", "-m", "runner.main", *args,
            cwd=REPO / "office-environment" / "agents", env=env,
            stdout=stdout, stderr=asyncio.subprocess.STDOUT,
        )  # fmt: skip
        try:
            await asyncio.wait_for(proc.wait(), limit)
        except TimeoutError:
            proc.kill()
            await proc.wait()
            return {"status": "error",
                    "fault": {"kind": "budget_exhausted", "budget": "wall_clock"},
                    "error": f"killed by run-episode after {limit} s (wall clock + grace)"}
    if not out.trajectory.exists():
        return {"status": "error", "error": f"the runner exited {proc.returncode} "
                                            "and wrote no trajectory"}
    return json.loads(out.trajectory.read_text("utf-8"))

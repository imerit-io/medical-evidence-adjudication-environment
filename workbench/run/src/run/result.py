"""`episode_result.json` (07 §6), from the trajectory, the runner's log and the coordinator.

How the runner ended (`react_toolbelt_agent`; the fault is the runner's
terminal fault descriptor):

| trajectory                                         | `ended_by`     |
|----------------------------------------------------|----------------|
| `completed` (the agent called `final_answer`)      | `final_answer` |
| `failed`, fault `budget_exhausted` / `steps`       | `max_steps`    |
| `error`, fault `budget_exhausted` / `wall_clock`   | `wall_clock`   |
| anything else: the output-token limit, a cancel, an exception, no trajectory | `error` |
"""

import json
from pathlib import Path


def ended_by(trajectory: dict | None) -> str:
    if not trajectory:
        return "error"
    status = trajectory.get("status")
    fault = trajectory.get("fault") or {}
    budget = fault.get("budget") if fault.get("kind") == "budget_exhausted" else None
    if status == "completed":
        return "final_answer"
    if status == "failed" and budget == "steps":
        return "max_steps"
    if status == "error" and budget == "wall_clock":
        return "wall_clock"
    return "error"


def tool_calls(runner_log: Path) -> int:
    """Every tool call the agent made, meta-tools and scratchpad included."""
    if not runner_log.exists():
        return 0
    n = 0
    for line in runner_log.read_text("utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ((record.get("extra") or {}).get("message_type")) == "tool_call":
            n += 1
    return n


def build(*, manifest: dict, trajectory: dict | None, runner_log: Path, deliveries: list[dict],
          integrity: str, paths: dict, attempt: int) -> dict:
    usage = (trajectory or {}).get("usage") or {}
    return {
        "episode_id": manifest["episode_id"],
        "case_id": manifest["case"]["id"],
        "model": manifest["agent"]["model"],
        "ended_by": ended_by(trajectory),
        "turns": len(usage.get("call_log") or []),
        "tool_calls": tool_calls(runner_log),
        "tokens": {"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens")},
        "deliveries": [{"message_id": d["message_id"], "app_version": d.get("app_version"),
                        "files": d["files"], "files_present": d.get("files_present")}
                       for d in deliveries],
        "integrity": integrity,
        "paths": paths,
        "attempt": attempt,
        "evaluation": None,
        "reward": None,
    }

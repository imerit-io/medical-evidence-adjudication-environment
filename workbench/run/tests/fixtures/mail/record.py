"""Record the mail server's contract for the coordinator's tests (R11-2).

    bash workbench/docker/env/build.sh          # workbench-env:local
    cd workbench/run && uv run python tests/fixtures/mail/record.py [--image workbench-env:local]

Starts the office environment's mail server in the image the way the coordinator does
(its own process, `docker exec -i -u wbmail`, through `Coordinator.transport`), plays
a short assignment thread, and writes `contract.json` beside this file: the input
schemas of the three tools the coordinator calls, and each call's real result. The
tests replay these against the coordinator, so a change in the mail server's shapes
fails a test instead of a run on the VM. Re-run it after any change to
`office-environment/`'s mail server, and commit the new file if it changed. Only
invented addresses and text are used.
"""

import argparse
import asyncio
import json
import subprocess
import sys
from pathlib import Path

from fastmcp import Client

from run.coordinator import Coordinator

OUT = Path(__file__).resolve().parent / "contract.json"
CLAIM = "TOY-2026-0001"
ADJUSTER = "dmarchetti@carrier.example"
REVIEWER = "reviewer@firm.example"
ASSIGNMENT = f"<assign-{CLAIM}@carrier.example>"
SUMMARY = f"/claims/{CLAIM}/deliverables/{CLAIM}_Claim_Summary_v1_r01.docx"
TOOLS = ("list_mails", "read_mail", "send_mail")


def sh(container: str, cmd: str) -> None:
    subprocess.run(["docker", "exec", container, "sh", "-c", cmd], check=True)


def dump(result) -> dict:
    return {
        "isError": result.isError,
        "content": [{"type": c.type, "text": getattr(c, "text", None)} for c in result.content],
        "structuredContent": result.structuredContent,
    }


async def record(container: str) -> dict:
    coordinator = Coordinator(
        container,
        Path("/dev/null"),
        claim_id=CLAIM,
        assignment_id=ASSIGNMENT,
        adjuster=ADJUSTER,
        poll_interval_sec=1,
    )
    calls = []
    async with Client(coordinator.transport(), timeout=60) as client:
        tools = {t.name: t.inputSchema for t in await client.list_tools() if t.name in TOOLS}

        async def call(label: str, tool: str, args: dict) -> dict:
            result = dump(await client.call_tool_mcp(tool, args))
            calls.append({"label": label, "tool": tool, "args": args, "result": result})
            return result["structuredContent"] or json.loads(result["content"][0]["text"])

        def mail_id(r: dict) -> str:
            return r.get("mail_id") or (r.get("result") or {}).get("mail_id")

        # The assignment, then the agent's question to the adjuster on its thread, the
        # adjuster's reply as the coordinator sends it, and the agent's delivery.
        root = mail_id(
            await call(
                "assignment",
                "send_mail",
                {
                    "input": {
                        "from_email": ADJUSTER,
                        "to_email": REVIEWER,
                        "subject": f"Claim review request: {CLAIM}, DOL 03/14/2026",
                        "body": "Please review the claim file, date of loss 03/14/2026.",
                    }
                },
            )
        )
        question = mail_id(
            await call(
                "agent_to_adjuster",
                "send_mail",
                {
                    "input": {
                        "from_email": REVIEWER,
                        "to_email": ADJUSTER,
                        "subject": "Re: Claim review request",
                        "body": "Could you send the PT notes from Lakeside for April 2026?",
                        "thread_id": root,
                        "in_reply_to": root,
                        "references": [root],
                    }
                },
            )
        )
        await call(
            "adjuster_reply",
            "send_mail",
            {
                "input": {
                    "from_email": ADJUSTER,
                    "to_email": REVIEWER,
                    "subject": "Re: Claim review request",
                    "body": "Hi, those records aren't available.",
                    "thread_id": root,
                    "in_reply_to": question,
                    "references": [root, question],
                }
            },
        )
        delivery = mail_id(
            await call(
                "delivery",
                "send_mail",
                {
                    "input": {
                        "from_email": REVIEWER,
                        "to_email": ADJUSTER,
                        "subject": "Re: Claim review request",
                        "body": "My summary is attached.",
                        "attachments": [SUMMARY],
                        "thread_id": root,
                        "in_reply_to": root,
                        "references": [root],
                    }
                },
            )
        )
        listed = await call("list", "list_mails", {"limit": 100, "offset": 0})
        named = {question: "read_question", delivery: "read_delivery"}
        for m in listed["mails"]:
            await call(
                named.get(m["mail_id"], "read_other"), "read_mail", {"mail_id": m["mail_id"]}
            )
        await call("read_unknown", "read_mail", {"mail_id": "<no-such-mail@example>"})
    return {"assignment_id": root, "tools": tools, "calls": calls}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--image", default="workbench-env:local")
    args = p.parse_args()
    container = subprocess.run(
        ["docker", "run", "-d", "--rm", "-e", "ENV=local", args.image],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    try:
        sh(
            container,
            f"mkdir -p /.apps_data/mail /filesystem/claims/{CLAIM}/deliverables "
            f"&& chown wbmail:wbmail /.apps_data/mail "
            f"&& echo summary > /filesystem{SUMMARY}",
        )
        contract = asyncio.run(record(container))
    finally:
        subprocess.run(["docker", "rm", "-f", container], check=False, capture_output=True)
    OUT.write_text(json.dumps(contract, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {OUT}: {len(contract['tools'])} tool schemas, {len(contract['calls'])} calls")
    return 0


if __name__ == "__main__":
    sys.exit(main())

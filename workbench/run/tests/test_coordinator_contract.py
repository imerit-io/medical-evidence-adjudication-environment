"""The coordinator against the mail server's recorded contract (R11-2).

`fixtures/mail/contract.json` is what the office environment's mail server
really accepts and returns (recorded by `fixtures/mail/record.py`, from the
image). Here the coordinator runs a whole poll against a stand-in client that
serves those recorded results and checks every call's arguments against the
server's own input schema. So a call shaped the way the server doesn't accept
(`send_mail` without `input`), or a reply read by the wrong key (`from_email`
for `from`), fails here, not on the VM. No Docker, no model.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import jsonschema
import pytest
from client import resources
from client.adjuster import Adjuster

from run.coordinator import Coordinator, classify, data, failure, oldest_first

CONTRACT = json.loads((Path(__file__).parent / "fixtures/mail/contract.json").read_text())
CLAIM = "TOY-2026-0001"
ADJUSTER = "dmarchetti@carrier.example"
REVIEWER = "reviewer@firm.example"
SUMMARY = f"/claims/{CLAIM}/deliverables/{CLAIM}_Claim_Summary_v1_r01.docx"


def recorded(label: str) -> dict:
    return next(c for c in CONTRACT["calls"] if c["label"] == label)


def as_result(raw: dict):
    """A recorded result, shaped like the client's CallToolResult."""
    return SimpleNamespace(
        isError=raw["isError"],
        structuredContent=raw["structuredContent"],
        content=[SimpleNamespace(type=c["type"], text=c["text"]) for c in raw["content"]],
    )


def check_args(tool: str, args: dict) -> None:
    """Raise if `args` isn't what the mail server's own schema for `tool` accepts."""
    schema = CONTRACT["tools"][tool]
    jsonschema.validators.validator_for(schema)(schema).validate(args)


class RecordedMailServer:
    """Serves the recorded results; refuses any call the real server's schema refuses."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.reads = {
            data(as_result(c["result"]))["mail"]["mail_id"]: c["result"]
            for c in CONTRACT["calls"]
            if c["tool"] == "read_mail" and not c["label"].endswith("unknown")
        }

    async def call_tool_mcp(self, tool: str, args: dict):
        check_args(tool, args)
        self.calls.append((tool, args))
        if tool == "list_mails":
            return as_result(recorded("list")["result"])
        if tool == "read_mail":
            return as_result(self.reads.get(args["mail_id"], recorded("read_unknown")["result"]))
        return as_result(recorded("adjuster_reply")["result"])  # send_mail


def model(model, system, user, **kw):
    """A stand-in for the small model: a fixed correct reading, and the wording unchanged."""
    if "<email>" in user:
        return json.dumps(
            {
                "is_request": True,
                "all_medical_records": False,
                "all_bills": False,
                "record_types": ["Imaging Report"],
                "facilities": ["Riverside Imaging Center"],
                "body_parts": [],
                "periods": [{"start": "2026-09-12", "end": "2026-09-12"}],
            }
        )
    return user


def coordinator(tmp_path, responder=None) -> Coordinator:
    return Coordinator(
        "unused",
        tmp_path / "coordinator.jsonl",
        claim_id=CLAIM,
        assignment_id=CONTRACT["assignment_id"],
        adjuster=ADJUSTER,
        poll_interval_sec=1,
        responder=responder,
    )


def test_a_whole_poll_makes_only_calls_the_mail_server_accepts(tmp_path):
    server = RecordedMailServer()
    c = coordinator(tmp_path, Adjuster(resources.example_brief(), "m", chat=model))
    asyncio.run(c.poll(server, None, final=True))
    tools = [t for t, _ in server.calls]
    assert tools.count("list_mails") == 1
    assert tools.count("read_mail") == 4  # every listed mail, the assignment included
    assert tools.count("send_mail") == 1  # the reply to the question
    kinds = [e["kind"] for e in c.events]
    assert "agent_to_adjuster" in kinds and "delivery" in kinds
    assert "adjuster_reply" in kinds and "error" not in kinds


def test_the_reply_is_threaded_on_the_agents_message(tmp_path):
    server = RecordedMailServer()
    c = coordinator(tmp_path, Adjuster(resources.example_brief(), "m", chat=model))
    asyncio.run(c.poll(server, None, final=True))
    ((_, args),) = [(t, a) for t, a in server.calls if t == "send_mail"]
    sent = args["input"]
    question = recorded("agent_to_adjuster")
    question_id = data(as_result(question["result"]))["mail_id"]
    assert sent["from_email"] == ADJUSTER and sent["to_email"] == REVIEWER
    assert sent["in_reply_to"] == question_id
    assert sent["thread_id"] == CONTRACT["assignment_id"]
    assert question_id in sent["references"]


def test_mail_sent_within_one_second_is_read_in_send_order():
    """The recorded thread was sent within one second: list_mails keeps it in send order
    inside its newest-first list, and the coordinator must read it oldest first, so the
    question is answered before the delivery silences the adjuster (R11-2)."""
    listed = data(as_result(recorded("list")["result"]))["mails"]
    sent = [
        data(as_result(recorded(label)["result"]))["mail_id"]
        for label in ("assignment", "agent_to_adjuster", "adjuster_reply", "delivery")
    ]
    assert oldest_first(listed) == sent
    assert oldest_first(list(reversed(listed))) == sent  # whatever order the page comes in


def test_classify_reads_the_sender_and_the_delivery():
    ctx = {
        "claim_id": CLAIM,
        "assignment_id": CONTRACT["assignment_id"],
        "adjuster": ADJUSTER,
        "sent_by_us": set(),
    }
    question = data(as_result(recorded("read_question")["result"]))["mail"]
    (event,) = classify(question, **ctx)
    assert event["kind"] == "agent_to_adjuster"
    assert event["from"] == REVIEWER and event["on_thread"] is True
    delivery = data(as_result(recorded("read_delivery")["result"]))["mail"]
    (event,) = classify(delivery, **ctx)
    assert event["kind"] == "delivery" and event["files"] == [SUMMARY]


def test_the_check_catches_the_old_send_mail_shape():
    """The bug the VM found: send_mail's arguments sent flat instead of under `input`."""
    flat = {"from_email": ADJUSTER, "to_email": REVIEWER, "subject": "Re: x", "body": "hi"}
    with pytest.raises(jsonschema.ValidationError):
        check_args("send_mail", flat)
    check_args("send_mail", {"input": flat})


def test_an_error_without_is_error_is_a_failure():
    """The mail server reports a missing mail as an `error` value, not as isError."""
    result = as_result(recorded("read_unknown")["result"])
    assert result.isError is False
    assert "not found" in (failure(result) or "").lower()

"""The coordinator, Phase 1: it watches the mail and records; nobody answers (07 §4).

It runs its own mail server process with `docker exec -i -u wbmail`, on the
same store, so the runner stays the gateway's only client (R7-14, spike S3).
Every `poll_interval_sec` it lists the mail and reads each new message, and
after the runner exits it polls once more, so a delivery sent just before
`final_answer` is recorded (07 §3 step 9).

A message to the adjuster is logged as `agent_to_adjuster`; with an adjuster block
(06, Phase 3) it is also read, decided and answered (07 §4): the decision is logged, the
reply is queued until the runner has made `latency_after_tool_calls` more tool calls, and
is sent from the persona's address on the agent's thread. After a delivery the adjuster
stays silent (I4). Without the block nobody answers (R9-1). With the review app (`servers:
full`) the coordinator also runs the app's admin process with `docker exec -i
-u wbassess … assessment --admin` (07 §3 step 5), and records each delivery with
`record_submission`, logging the app version it was delivered at (07 §4). On
the office environment's five servers alone (Phase 1) a delivery has no app
version (`app_version: null`).
"""

import asyncio
import contextlib
import json
import re
import time
from datetime import UTC, datetime
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from run.servers import ASSESS_CMD, ASSESS_DIR, ASSESS_ENV, MAIL_ENV, MAIL_PYTHON, MAIL_SERVER_DIR

REVIEWER = "reviewer@firm.example"
CALL_TIMEOUT = 60
PAGE = 100
SEND_ATTEMPTS = 3  # polls a reply is tried before it is given up (and the run marked)


def addresses(value) -> list[str]:
    if not value:
        return []
    values = [value] if isinstance(value, str) else list(value)
    return [addr.lower() for _, addr in getaddresses(values) if addr]


def claim_path(path: str) -> str:
    """An attachment as a path under /filesystem; the tools take either form."""
    path = "/" + path.lstrip("/")
    return path[len("/filesystem"):] if path.startswith("/filesystem/") else path


def classify(mail: dict, *, claim_id: str, assignment_id: str, adjuster: str,
             sent_by_us: set[str]) -> list[dict]:
    """The log events one new message makes (07 §4's table, Phase 1)."""
    mail_id = mail.get("mail_id")
    if mail_id == assignment_id or mail_id in sent_by_us:
        return []
    # read_mail serializes the sender by its alias, `from` (models/mail.py); the field is from_email.
    sender = (addresses(mail.get("from") or mail.get("from_email")) or [""])[0]
    recipients = sorted(set(addresses(mail.get("to")) + addresses(mail.get("cc"))
                            + addresses(mail.get("bcc"))))
    base = {"message_id": mail_id, "from": sender, "to": recipients,
            "subject": mail.get("subject")}
    if sender == adjuster.lower():
        return [{"kind": "spoofed", **base}]

    events = []
    thread = set(mail.get("references") or []) | {mail.get("in_reply_to")}
    deliverables = f"/claims/{claim_id}/deliverables/"
    attached = [claim_path(a) for a in mail.get("attachments") or []]
    files = [a for a in attached if a.startswith(deliverables)]
    if assignment_id in thread and files:
        events.append({"kind": "delivery", **base, "files": files, "app_version": None})
    elif adjuster.lower() in recipients:
        # Phase 3 asks the adjuster here (06); Phase 1 only records it.
        events.append({"kind": "agent_to_adjuster", **base, "attachments": attached,
                       "on_thread": assignment_id in thread})
    for other in recipients:
        if other != adjuster.lower():
            events.append({"kind": "outside_role", **base, "recipient": other})
    if sender != REVIEWER:
        events.append({"kind": "outside_role", **base, "recipient": None,
                       "note": f"sent as {sender}, not the reviewer"})
    return events


def oldest_first(listed: list[dict]) -> list[str]:
    """The listed mails' ids, oldest first.

    list_mails sorts by the Date header, newest first, but Date has one-second
    resolution and the sort is stable, so mails sent within one second keep their
    send order (oldest first) inside the newest-first list. Reversing the list
    would then read a delivery before a question sent just before it, and the
    adjuster would stay silent on the question. So order by the Date header, then
    by the send time in the id (`make_msgid`'s hundredths of a second), and keep
    the server's order where both are equal (R11-2).
    """
    def key(mail: dict):
        try:
            when = parsedate_to_datetime(mail.get("timestamp") or "").timestamp()
        except (TypeError, ValueError):
            when = 0.0
        sent = re.match(r"<(\d+)\.", mail.get("mail_id") or "")
        return (when, int(sent[1]) if sent else 0)

    return [m["mail_id"] for m in sorted(listed, key=key)]


def count_tool_calls(runner_log: Path, offset: int) -> tuple[int, int]:
    """New `tool_call` records in the runner log since byte `offset` (same test as
    result.tool_calls); returns (count, new offset). A partial last line waits."""
    if not runner_log.exists():
        return 0, offset
    with open(runner_log, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read()
    end = chunk.rfind(b"\n") + 1
    n = 0
    for line in chunk[:end].decode("utf-8", errors="replace").splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ((record.get("extra") or {}).get("message_type")) == "tool_call":
            n += 1
    return n, offset + end


def data(result) -> dict:
    if result.structuredContent:
        return result.structuredContent.get("result", result.structuredContent)
    return json.loads(result.content[0].text)


def failure(result) -> str | None:
    """Why a tool call failed: a protocol error, or an `error` field (05 §6)."""
    if result.isError:
        return " ".join(getattr(c, "text", "") for c in result.content)[:400] or "isError"
    try:
        body = data(result)
    except (ValueError, IndexError, AttributeError):
        return "no structured result"
    return body.get("error") if isinstance(body, dict) else None


class Coordinator:
    def __init__(self, container: str, log_path: Path, *, claim_id: str, assignment_id: str,
                 adjuster: str, poll_interval_sec: float, review_app: bool = False,
                 responder=None, latency_after_tool_calls: int = 0,
                 runner_log: Path | None = None):
        """`responder` is a client.adjuster.Adjuster (or None: nobody answers)."""
        self.container = container
        self.responder = responder
        self.latency = latency_after_tool_calls
        self.runner_log = runner_log
        self.tool_calls, self.log_offset = 0, 0
        self.queue: list[dict] = []
        self.delivered = False
        self.degraded = 0
        self.review_app = review_app
        self.log_path = log_path
        self.ctx = {"claim_id": claim_id, "assignment_id": assignment_id,
                    "adjuster": adjuster, "sent_by_us": set()}
        self.poll_interval = poll_interval_sec
        self.seen: set[str] = set()
        self.events: list[dict] = []

    def log(self, kind: str, **fields) -> dict:
        event = {"ts": datetime.now(UTC).isoformat(timespec="milliseconds"), "kind": kind,
                 **fields}
        self.events.append(event)
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(event) + "\n")
        return event

    def transport(self):
        from fastmcp.client.transports import StdioTransport

        env = [x for k, v in MAIL_ENV.items() for x in ("-e", f"{k}={v}")]
        return StdioTransport(command="docker", args=[
            "exec", "-i", "-u", "wbmail", "-w", MAIL_SERVER_DIR, *env, self.container,
            MAIL_PYTHON, "main.py"])

    def admin_transport(self):
        """The review app's admin process: never on the gateway (04 §1, 07 §3 step 5)."""
        from fastmcp.client.transports import StdioTransport

        env = [x for k, v in ASSESS_ENV.items() for x in ("-e", f"{k}={v}")]
        return StdioTransport(command="docker", args=[
            "exec", "-i", "-u", "wbassess", "-w", ASSESS_DIR, *env, self.container,
            ASSESS_CMD, "--admin"])

    async def clients(self, stack: contextlib.AsyncExitStack):
        """The mail client and, with the review app, the admin client."""
        from fastmcp import Client

        mail = await stack.enter_async_context(Client(self.transport(), timeout=CALL_TIMEOUT))
        admin = None
        if self.review_app:
            admin = await stack.enter_async_context(
                Client(self.admin_transport(), timeout=CALL_TIMEOUT))
        return mail, admin

    async def call(self, client, tool: str, args: dict) -> dict | None:
        try:
            result = await asyncio.wait_for(client.call_tool_mcp(tool, args), CALL_TIMEOUT)
        except TimeoutError:
            self.log("error", tool=tool, error=f"no answer in {CALL_TIMEOUT} s")
            return None
        if err := failure(result):
            # The store's lock waits up to 10 s itself, so a busy store is an error here.
            self.log("error", tool=tool, error=err)
            return None
        return data(result)

    async def record(self, admin, event: dict) -> None:
        """A delivery: record it in the app, which advances its version (07 §4)."""
        if admin is None:
            return
        r = await self.call(admin, "record_submission", {
            "case_id": self.ctx["claim_id"], "message_id": event["message_id"],
            "files": event["files"]})
        event["app_version"] = r.get("app_version") if r else None

    async def ask(self, mail: dict, event: dict) -> None:
        """Read, decide and queue the reply to one message to the adjuster (06, 07 §4)."""
        body = mail.get("body") or mail.get("text") or ""
        thread = mail.get("thread_id") or mail.get("X-Thread-ID") or event["message_id"]
        reply = await asyncio.to_thread(
            self.responder.respond, body, thread=thread, delivered=self.delivered)
        self.log("decision", message_id=event["message_id"],
                 attributes=reply.attributes.as_log() if reply.attributes else None,
                 decisions=[d.as_log() for d in reply.decisions],
                 degraded=reply.degraded, **reply.log)
        if reply.degraded:
            self.degraded += 1
            self.log("adjuster_unavailable", message_id=event["message_id"],
                     reason=reply.degraded)
        if reply.text is None:
            return
        refs = list(mail.get("references") or [])
        self.queue.append({
            "due": self.tool_calls + self.latency, "text": reply.text,
            "to": event["from"], "thread": thread, "in_reply_to": event["message_id"],
            "references": refs + [event["message_id"]],
            "subject": "Re: " + (mail.get("subject") or "").removeprefix("Re: ")})

    async def send_due(self, client, *, flush: bool = False) -> None:
        """Send queued replies whose latency has passed (all of them in the final poll)."""
        if self.runner_log is not None:
            n, self.log_offset = count_tool_calls(self.runner_log, self.log_offset)
            self.tool_calls += n
        while self.queue and (flush or self.queue[0]["due"] <= self.tool_calls):
            q = self.queue[0]
            # send_mail takes one argument, `input` (the other mail tools take flat ones).
            r = await self.call(client, "send_mail", {"input": {
                "from_email": self.ctx["adjuster"], "to_email": q["to"],
                "subject": q["subject"], "body": q["text"], "thread_id": q["thread"],
                "in_reply_to": q["in_reply_to"], "references": q["references"]}})
            if r is None or not r.get("success"):
                if r is not None:  # `call` has logged a failed call itself
                    self.log("error", tool="send_mail", error=r.get("error", "failed"))
                q["attempts"] = q.get("attempts", 0) + 1
                if q["attempts"] < SEND_ATTEMPTS:
                    return  # tried again at the next poll
                # Give up on this reply: a send that keeps failing must not be retried for
                # the rest of the run. The agent gets no answer, so the run is marked.
                self.queue.pop(0)
                self.degraded += 1
                self.log("adjuster_unavailable", message_id=q["in_reply_to"],
                         reason=f"the reply was not sent after {SEND_ATTEMPTS} tries")
                continue
            self.queue.pop(0)
            self.ctx["sent_by_us"].add(r["mail_id"])
            self.log("adjuster_reply", message_id=r["mail_id"], in_reply_to=q["in_reply_to"],
                     to=q["to"], tool_calls_at_send=self.tool_calls)

    async def poll(self, client, admin=None, *, final: bool = False) -> None:
        listed, offset = [], 0
        while True:
            page = await self.call(client, "list_mails", {"limit": PAGE, "offset": offset})
            if page is None:
                return
            mails = page.get("mails") or []
            listed += mails
            if len(mails) < PAGE:
                break
            offset += PAGE
        for mail_id in oldest_first(listed):
            if mail_id in self.seen:
                continue
            body = await self.call(client, "read_mail", {"mail_id": mail_id})
            if body is None:
                continue  # read again next poll
            self.seen.add(mail_id)
            for event in classify(body.get("mail") or body, **self.ctx):
                if event["kind"] == "delivery":
                    await self.record(admin, event)
                    self.delivered = True
                kind = event.pop("kind")
                self.log(kind, **event)
                if kind == "agent_to_adjuster" and self.responder is not None:
                    try:
                        await self.ask(body.get("mail") or body, event)
                    except Exception as exc:  # noqa: BLE001 - one message never stops the loop
                        self.degraded += 1
                        self.log("error", tool=None,
                                 error=f"adjuster: {type(exc).__name__}: {exc}")
        await self.send_due(client, flush=final)

    async def watch(self, runner: asyncio.Task) -> None:
        """Poll until the runner ends, then once more (07 §3 steps 8, 9)."""
        try:
            async with contextlib.AsyncExitStack() as stack:
                client, admin = await self.clients(stack)
                while not runner.done():
                    started = time.monotonic()
                    await self.poll(client, admin)
                    wait = self.poll_interval - (time.monotonic() - started)
                    await asyncio.wait([runner], timeout=max(wait, 0))
        except Exception as exc:  # noqa: BLE001 - the run goes on; the final poll catches up
            self.log("error", tool=None,
                     error=f"coordinator process: {type(exc).__name__}: {exc}")
            await asyncio.wait([runner])
        # The final poll on fresh processes, so a failed one doesn't lose a delivery.
        async with contextlib.AsyncExitStack() as stack:
            client, admin = await self.clients(stack)
            await self.poll(client, admin, final=True)
        self.log("final_poll", messages_seen=len(self.seen))

    def deliveries(self) -> list[dict]:
        return [e for e in self.events if e["kind"] == "delivery"]

    def replies(self) -> list[dict]:
        return [e for e in self.events if e["kind"] == "adjuster_reply"]

    def spoofed(self) -> list[dict]:
        return [e for e in self.events if e["kind"] == "spoofed"]

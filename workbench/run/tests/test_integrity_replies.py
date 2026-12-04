"""Integrity check 6: adjuster replies in the sent mail match the coordinator's log."""

import email.message
import mailbox
import tarfile

from run import integrity

ADDRESS = "dmarchetti@carrier.example"


def _snapshot(tmp_path, senders):
    box = mailbox.mbox(tmp_path / "s.mbox")
    for sender, mid, irt in senders:
        m = email.message.EmailMessage()
        m["From"], m["Message-ID"], m["In-Reply-To"], m["To"] = sender, mid, irt, "x@y.example"
        m.set_content("hi")
        box.add(m)
    box.flush()
    box.close()
    with tarfile.open(tmp_path / "after.tar.gz", "w:gz") as tar:
        tar.add(tmp_path / "s.mbox", ".apps_data/mail/sent.mbox")
    return tmp_path / "after.tar.gz"


def test_matching_reply_passes(tmp_path):
    found = integrity.sent_from(
        _snapshot(tmp_path, [(f"Danielle <{ADDRESS}>", "<a1>", "<q1>"),
                             ("agent@x.example", "<z>", "")]), ADDRESS)
    assert found == {"<a1>": "<q1>"}
    assert integrity.check_replies([{"message_id": "<a1>", "in_reply_to": "<q1>"}], found) == []


def test_unlogged_wrong_thread_and_missing_replies_fail():
    found = {"<a1>": "<q1>"}
    assert len(integrity.check_replies([], found)) == 1
    logged = [{"message_id": "<a1>", "in_reply_to": "<q2>"}, {"message_id": "<b>", "in_reply_to": ""}]
    assert len(integrity.check_replies(logged, found)) == 2

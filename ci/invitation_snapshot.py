"""One worker pass retries a grant while the first snapshot is still pending.

There is no sleep. Each check is one ``Invitations.process`` pass. A
Retry-After hint is a deadline that pass reads. A test moves the clock by
assigning it, then runs the pass again.
"""

from pathlib import Path
import json
import socket
import sys
import tempfile
import threading

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import invitation_owner
from invitation_wire import now_ms
from invitations import Invitations
from lastdb import FIRST_SNAPSHOT_MESSAGE, LastDB, LastDBError, PeopleError
from lastdb import first_snapshot_pending, raise_chain_refusal, retry_after_seconds
from mailbox import Mailbox


PUB, DEV, ENC = "ab" * 32, "cd" * 32, "ef" * 32
DB, ENTRY = "12" * 32, "56" * 32
OP = "11111111-1111-4111-8111-111111111111"
MESSAGE = FIRST_SNAPSHOT_MESSAGE


class CheckFailure(Exception):
    pass


def check(cond, name):
    if not cond:
        raise CheckFailure(name)


class Node:
    def __init__(self, home):
        self.home, self.app_id = home, "people"
        self.grants, self.pending, self.after_grant = 0, None, None

    def state_dir(self):
        return Path(self.home)

    def call(self, _method, _path, body=None, **_fields):
        if isinstance(body, dict) and body.get("action") == "identity":
            return {"ok": True, "node_key": PUB, "encryption_key": ENC,
                    "device_id": DEV, "environment": "dev"}
        raise CheckFailure("unexpected mailbox call")

    def databases(self, action, **_fields):
        if action == "grant":
            self.grants += 1
            if self.pending is not None:
                raise self.pending
            return {"databaseId": DB, "role": "submit", "until_ms": self.expires,
                    "entryHash": ENTRY, "writerSeq": 1}
        if action == "publication_status":
            if self.after_grant is not None:
                error, self.after_grant = self.after_grant, None
                raise error
            return {"databaseId": DB, "entryHash": ENTRY, "writerSeq": 1, "status": "pending"}
        raise CheckFailure(action)


class App:
    def __init__(self, node):
        self.node = node


def refusal(status, code, message, retry_after=None):
    body = {"error": {"code": code, "message": message}}
    return LastDBError("POST", "/v1/x/databases", status, body, retry_after=retry_after)


def bound(home, error):
    node = Node(home)
    node.expires = now_ms() + 86_400_000
    node.pending = error
    service = Invitations(App(node))
    issued = now_ms()
    service.journal.save({
        "kind": "owner", "operationId": OP, "statement": "signed", "status": "bound",
        "invite": {"publisher": PUB, "deviceId": DEV, "environment": "dev", "databaseId": DB,
                   "role": "submit", "inviteId": "34" * 32, "issuedAt": issued,
                   "expiresAt": node.expires},
        "grantParameters": {"database": DB, "grantee": "78" * 32, "role": "submit"},
    })
    return service, node


def passed(service):
    service.process()
    return service.status(OP)


def at(moment):
    invitation_owner.now_ms = lambda: moment


def test_legacy_conflict_retries_on_the_next_pass():
    with tempfile.TemporaryDirectory() as home:
        service, node = bound(home, refusal(409, "conflict", MESSAGE))
        waiting = passed(service)
        check(waiting["status"] == "bound" and waiting["error"] == invitation_owner.SNAPSHOT_RETRY, "legacy_stays_bound")
        check(waiting["diagnostic"] == {"phase": "bound", "action": "databases", "httpStatus": 409,
                                         "reason": "first_snapshot_pending"}, "legacy_label")
        check(node.grants == 1 and "resumeAt" not in service.journal.load(OP), "legacy_retries_immediately")
        again = passed(service)
        check(again["status"] == "bound" and node.grants == 2, "legacy_next_pass_retries")
        node.pending = None
        published = passed(service)
        check(published["status"] == "publishing" and published["progress"]["grantRecorded"]
              and "error" not in published and node.grants == 3, "legacy_publishes_when_snapshot_lands")


def test_code_any_status_honors_retry_after():
    start = now_ms()
    original = invitation_owner.now_ms
    try:
        at(start)
        with tempfile.TemporaryDirectory() as home:
            service, node = bound(home, refusal(503, "first_snapshot_pending", "snapshot not ready", retry_after=30))
            waiting = passed(service)
            saved = service.journal.load(OP)
            check(waiting["status"] == "bound" and waiting["diagnostic"]["reason"] == "first_snapshot_pending"
                  and waiting["diagnostic"]["httpStatus"] == 503, "code_stays_bound")
            check(saved.get("resumeAt") == start + 30_000 and node.grants == 1, "code_records_hint")
            held = passed(service)
            check(held["status"] == "bound" and node.grants == 1, "hint_skips_this_pass")
            at(start + 30_000)
            node.pending = None
            published = passed(service)
            check(published["status"] == "publishing" and node.grants == 2
                  and "resumeAt" not in service.journal.load(OP), "hint_elapsed_pass_grants")
    finally:
        invitation_owner.now_ms = original


def test_zero_hint_and_other_status_still_retry():
    with tempfile.TemporaryDirectory() as home:
        service, node = bound(home, refusal(400, "first_snapshot_pending", "other wording", retry_after=0))
        waiting = passed(service)
        check(waiting["status"] == "bound" and "resumeAt" not in service.journal.load(OP), "zero_hint_does_not_wait")
        node.pending = None
        published = passed(service)
        check(published["status"] == "publishing" and node.grants == 2, "other_status_next_pass_grants")


def test_publication_snapshot_stays_publishing():
    with tempfile.TemporaryDirectory() as home:
        service, node = bound(home, None)
        node.after_grant = refusal(409, "conflict", MESSAGE)
        waiting = passed(service)
        check(waiting["status"] == "publishing" and waiting["progress"]["grantRecorded"]
              and waiting["diagnostic"]["reason"] == "first_snapshot_pending" and node.grants == 1,
              "publication_stays_publishing")
        resumed = passed(service)
        check(resumed["status"] == "publishing" and "error" not in resumed and node.grants == 1,
              "publication_next_pass_continues")


def test_no_cloud_account_stays_failed():
    with tempfile.TemporaryDirectory() as home:
        error = refusal(409, "no_cloud_account", "this node has no cloud account")
        service, node = bound(home, error)
        failed = passed(service)
        check(failed["status"] == "failed" and failed["diagnostic"]["reason"] == "no_cloud_account"
              and failed["diagnostic"]["httpStatus"] == 409, "account_label")
        passed(service)
        check(node.grants == 1 and service.status(OP)["status"] == "failed", "account_is_terminal")


def test_other_conflict_is_terminal():
    with tempfile.TemporaryDirectory() as home:
        service, node = bound(home, refusal(409, "grant_chain_moved", "grant chain moved since this update was planned"))
        failed = passed(service)
        check(failed["status"] == "failed" and failed["diagnostic"]["reason"] == "native_refusal", "other_409_fails")
        check(not first_snapshot_pending(node.pending), "other_409_is_not_snapshot")


def test_chain_refusal_and_hint_parsing():
    legacy = refusal(409, "conflict", MESSAGE)
    coded = refusal(400, "first_snapshot_pending", "different sentence", retry_after=5)
    account = refusal(409, "no_cloud_account", "this node has no cloud account")
    for error in (legacy, coded):
        try:
            raise_chain_refusal(error)
        except PeopleError as raised:
            check("run the same command again" in str(raised) and "first snapshot" in str(raised), "chain_retries")
        else:
            raise CheckFailure("chain_retries")
    try:
        raise_chain_refusal(account)
    except LastDBError as raised:
        check(raised is account, "account_is_not_retried")
    else:
        raise CheckFailure("account_is_not_retried")
    check(not first_snapshot_pending(refusal(503, "busy", MESSAGE)), "message_is_409_only")
    check(retry_after_seconds(" 15 ", {}) == 15, "header_hint")
    check(retry_after_seconds(None, {"error": {"retry_after": 4}}) == 4, "body_hint")
    check(retry_after_seconds(None, {"error": {"retry_after_ms": 1500}}) == 2, "body_millis")
    check(retry_after_seconds("nope", "not-json") is None, "absent_hint")
    mailbox = Mailbox(None)
    check(mailbox.diagnostic(legacy, "bound")["reason"] == "first_snapshot_pending", "diagnostic_snapshot")
    check(mailbox.diagnostic(account, "bound")["reason"] == "no_cloud_account", "diagnostic_account")
    check(mailbox.diagnostic(coded, "publishing")["reason"] == "first_snapshot_pending", "diagnostic_code")


def test_call_reads_retry_after_header():
    with tempfile.TemporaryDirectory() as home:
        sock = str(Path(home) / "node.sock")
        body = {"error": {"code": "first_snapshot_pending", "message": "snapshot not ready"}}
        payload = json.dumps(body).encode()
        header = (f"HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
                  f"Content-Length: {len(payload)}\r\nRetry-After: 7\r\nConnection: close\r\n\r\n").encode()
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(sock)
        server.listen(1)
        ready = threading.Event()

        def serve():
            ready.set()
            connection, _ = server.accept()
            with connection:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                connection.sendall(header + payload)

        thread = threading.Thread(target=serve)
        thread.start()
        ready.wait()
        node = LastDB(home, "/bin/true")
        node.socket = Path(sock)
        try:
            node.call("POST", "/v1/x/databases", {"action": "grant"})
        except LastDBError as error:
            check(error.status == 503 and error.code == "first_snapshot_pending" and error.retry_after == 7,
                  "call_keeps_retry_after")
        else:
            raise CheckFailure("call_keeps_retry_after")
        finally:
            server.close()
            thread.join()


def main():
    test_legacy_conflict_retries_on_the_next_pass()
    test_code_any_status_honors_retry_after()
    test_zero_hint_and_other_status_still_retry()
    test_publication_snapshot_stays_publishing()
    test_no_cloud_account_stays_failed()
    test_other_conflict_is_terminal()
    test_chain_refusal_and_hint_parsing()
    test_call_reads_retry_after_header()
    print("invitation snapshot retries: ok")


if __name__ == "__main__":
    try:
        main()
    except CheckFailure as failure:
        print("invitation snapshot retries: " + str(failure), file=sys.stderr)
        sys.exit(1)

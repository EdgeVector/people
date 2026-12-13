"""Publisher-owned invitation decisions and ordinary grant recovery."""

import http.client

from lastdb import LastDBError, PeopleError, first_snapshot_pending, grant_busy
from mailbox import checked_hex, digest
from invitation_wire import ACCEPT, REQUEST, check_request, now_ms, retryable_preparation
from wire import people_ack


SNAPSHOT_RETRY = "The database has not published its first snapshot; this invitation will retry."
# A hint longer than a day is not a wait this pass can trust.
SNAPSHOT_WAIT_MAX_S = 86_400


def snapshot_waiting(state):
    """True while a Retry-After hint still asks this pass to leave the grant alone."""
    resume_at = state.get("resumeAt")
    return type(resume_at) is int and now_ms() < resume_at


def remember_snapshot_wait(state, error):
    """Record the hint. The next worker pass reads it."""
    delay = error.retry_after if type(getattr(error, "retry_after", None)) is int else None
    if delay is not None and 0 < delay <= SNAPSHOT_WAIT_MAX_S:
        state["resumeAt"] = now_ms() + delay * 1000
    else:
        state.pop("resumeAt", None)


def defer_snapshot(service, state, error):
    """Keep the invitation and retry the grant on a later worker pass.

    The snapshot sentence matches on any status. A 503 busy from the databases
    grant path retries too. Retry-After is a deadline the next pass reads.
    """
    sentence = first_snapshot_pending(error)
    if (not sentence and not grant_busy(error)) or state.get("kind") != "owner":
        return False
    if "grantAck" not in state:
        state["status"] = "bound"
    state["error"] = SNAPSHOT_RETRY if sentence else "LastDB is busy; this invitation will retry."
    remember_snapshot_wait(state, error)
    service.journal.save(state)
    return True


def retry_preparation(service, state):
    if retryable_preparation(state):
        state["status"] = "expired" if now_ms() >= state["invite"]["expiresAt"] else "preparing"
        state.pop("failure", None)
        state.pop("error", None)
        service.journal.save(state)


def preparation_failure(service, state, error):
    if state.get("kind") != "owner" or state.get("status") != "preparing":
        return False
    snapshot = isinstance(error, LastDBError) and first_snapshot_pending(error)
    reason = "verification"
    if snapshot:
        reason = "transport"
        remember_snapshot_wait(state, error)
    elif isinstance(error, LastDBError):
        paid = {"mailbox upload requires a paid account", "mailbox upload requires a connected paid account"}
        if error.status == 403 and isinstance(error.detail, str) and error.detail in paid:
            reason = "eligibility"
        else:
            reason = "refused" if error.status in (400, 401, 403, 404, 409, 422) else "transport"
    elif isinstance(error, (OSError, http.client.HTTPException)):
        reason = "transport"
    state["failure"] = {"stage": "preparing", "reason": reason}
    state["status"] = "preparing" if reason == "transport" else "failed"
    state["error"] = (SNAPSHOT_RETRY if snapshot else
                      "Connect the publisher to a paid LastDB cloud account, then retry this invitation."
                      if reason == "eligibility" else "Invitation preparation failed verification."
                      if reason in ("verification", "refused") else "Mailbox unavailable; preparation will resume.")
    service.journal.save(state)
    return True


def prepare(service, state):
    invite = state["invite"]
    require_coordinator(service, state)
    if now_ms() >= invite["expiresAt"]:
        state["status"] = "expired"
    else:
        service.mailbox.register(invite["voucher"], invite["requestAddress"], invite["expiresAt"])
        state["status"] = "open"
        state.pop("error", None)
        state.pop("failure", None)
        state.pop("resumeAt", None)
    service.journal.save(state)


def require_coordinator(service, state):
    identity, invite = service.identity(), state["invite"]
    if (identity["node_key"] != invite["publisher"] or identity["device_id"] != invite["deviceId"]
            or identity["environment"] != invite["environment"]):
        raise PeopleError("this invitation belongs to another publisher device or environment")


def process(service, state):
    require_coordinator(service, state)
    if state["status"] == "cancelled":
        deliver_cancellation(service, state)
        return
    if state["status"] == "preparing":
        if snapshot_waiting(state):
            return
        prepare(service, state)
    if state["status"] == "open":
        bind(service, state)
    if state["status"] in ("bound", "publishing"):
        fulfill(service, state)


def bind(service, state):
    invite = state["invite"]
    if now_ms() >= invite["expiresAt"]:
        state["status"] = "expired"
        service.journal.save(state)
        return
    obj = service.mailbox.fetch(invite["requestAddress"])
    if obj is None:
        return
    signer, request = service.mailbox.open(REQUEST, obj, invite["requestAddress"])
    check_request(state, signer, request)
    if signer == invite["publisher"]:
        raise PeopleError("the publisher cannot claim its own invitation")
    # Network/crypto work can pass the deadline. The local binding decides it.
    if now_ms() >= invite["expiresAt"]:
        state["status"] = "expired"
    else:
        state["claim"] = request
        state["claimHash"] = digest(obj.encode())
        state["grantParameters"] = {
            "database": invite["databaseId"], "grantee": signer, "role": invite["role"],
            "until_ms": invite["expiresAt"], "period_ms": invite["expiresAt"] - invite["issuedAt"],
            "renew_until_ms": invite["expiresAt"],
        }
        state["status"] = "bound"
    # This fsynced winner precedes every grant call. A retry never selects again.
    service.journal.save(state)


def deliver_cancellation(service, state):
    invite = state["invite"]
    if "responseObject" not in state:
        obj = service.mailbox.fetch(invite["requestAddress"])
        if obj is None:
            return
        signer, request = service.mailbox.open(REQUEST, obj, invite["requestAddress"])
        check_request(state, signer, request)
        payload = {"version": 1, "inviteId": invite["inviteId"],
                   "inviteHash": digest(state["statement"].encode()), "requestId": request["requestId"],
                   "recipient": signer, "databaseId": invite["databaseId"], "role": invite["role"],
                   "expiresAt": invite["expiresAt"], "status": "cancelled"}
        state["responseObject"] = service.mailbox.seal(
            ACCEPT, payload, request["encryptionKey"], invite["responseAddress"], now_ms())
        service.journal.save(state)
    service.mailbox.upload(state["responseObject"])
    state["cancellationDelivered"] = True
    service.journal.save(state)


def fulfill(service, state):
    invite = state["invite"]
    # A Retry-After hint leaves this grant for a later pass.
    if snapshot_waiting(state):
        return
    if "grantAck" not in state:
        # The native marker and grant entry commit together; replay returns the
        # exact prior acknowledgement or conflicts on a changed recipient/body.
        # The journal and the sealed acceptance keep People's own spelling of the node's reply.
        ack = people_ack(service.node.databases("grant", request_id="people-invite:" + invite["inviteId"],
                                               **state["grantParameters"]))
        checked_hex(ack.get("entryHash"), "grant entry")
        if (ack.get("databaseId") != invite["databaseId"] or ack.get("role") != invite["role"]
                or ack.get("until_ms") != invite["expiresAt"]
                or type(ack.get("writerSeq")) is not int or ack["writerSeq"] <= 0):
            raise PeopleError("native grant acknowledgement differs from the bound invitation")
        state["grantAck"], state["status"] = ack, "publishing"
        state.pop("error", None)
        state.pop("diagnostic", None)
        state.pop("resumeAt", None)
        service.journal.save(state)
    if now_ms() >= invite["expiresAt"]:
        state["status"] = "expired"
        service.journal.save(state)
        return
    if not state.get("publicationConfirmed"):
        ack = state["grantAck"]
        publication = service.node.databases("publication_status", database=invite["databaseId"],
                                            entry_hash=ack["entryHash"], writer_seq=ack["writerSeq"])
        if (publication.get("database_id") != invite["databaseId"]
                or publication.get("entry_hash") != ack["entryHash"]
                or publication.get("writer_seq") != ack["writerSeq"]
                or publication.get("status") not in ("pending", "published")):
            raise PeopleError("native publication status differs from the exact invitation grant")
        if publication["status"] == "pending":
            # The grant is recorded. A snapshot refusal from the previous pass is over.
            if "error" in state or "resumeAt" in state:
                state.pop("error", None)
                state.pop("diagnostic", None)
                state.pop("resumeAt", None)
                service.journal.save(state)
            return
        state["publicationConfirmed"] = True
        service.journal.save(state)
    if "responseObject" not in state:
        link = service.node.databases("share_link", database=invite["databaseId"]).get("link")
        if not isinstance(link, str) or not link.startswith("lastdb-read-v1."):
            raise PeopleError("LastDB returned invalid join material")
        response = {
            "version": 1, "inviteId": invite["inviteId"],
            "inviteHash": digest(state["statement"].encode()),
            "requestId": state["claim"]["requestId"], "recipient": state["claim"]["nodeKey"],
            "databaseId": invite["databaseId"], "role": invite["role"],
            "expiresAt": invite["expiresAt"], "grant": state["grantAck"], "link": link,
        }
        state["responseObject"] = service.mailbox.seal(
            ACCEPT, response, state["claim"]["encryptionKey"], invite["responseAddress"], now_ms())
        # Save exact sealed bytes before the write-once upload, including retries.
        service.journal.save(state)
    service.mailbox.upload(state["responseObject"])
    state["status"] = "complete"
    state.pop("error", None)
    service.journal.save(state)

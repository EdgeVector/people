"""Observe the real invitation operation without retaining private join material."""
import http.client
import json

from invitation_preparation import safe_progress
from people_app import sdk
from share_node import until
from support import OperationError, require

PAYMENT_LITERAL = "active paid cloud subscription required — run 'lastdb cloud payment checkout' first"


def payment_error(value):
    """A contract `last_error` / `last_turn_error` is a string or null."""
    return isinstance(value, str) and PAYMENT_LITERAL in value


def payment_flags(row):
    """One `StatusCloudSyncDatabase`: `upload` and `download` always carry `last_error`."""
    return {"upload": payment_error(row["upload"]["last_error"]),
            "download": payment_error(row["download"]["last_error"]),
            "turn": payment_error(row.get("last_turn_error"))}


def progress(node, operation):
    return sdk(node, "invite-status", operationId=operation)


def publisher_admission(node, database):
    """Only closed billing/admission flags; never retain the status or database row."""
    try:
        cloud = node.call("/api/status")["status"]["cloud_sync"]
        row = next((row for row in sdk(node, "list-databases") if row.get("id") == database), {})
        may = row.get("may") or {}
        flags = {"paymentHold": cloud.get("payment_hold"), "mayGrant": may.get("grant"),
                 "mayWrite": may.get("write")}
        closed = {name: value if type(value) is bool else None for name, value in flags.items()}
        databases = cloud["databases"]
        target = databases.get(database)
        closed["targetPaymentErrors"] = payment_flags(target) if target is not None else None
        closed["otherDatabasesWithPaymentErrors"] = sum(
            any(payment_flags(value).values()) for key, value in databases.items() if key != database)
        return closed
    except (OperationError, OSError, http.client.HTTPException, KeyError, TypeError):
        return {"status": "unavailable"}


def ready(node, operation, *, publisher=None, publisher_operation=None, workers=()):
    last, counts = {}, {}

    def sample():
        nonlocal last
        last = progress(node, operation)
        status = last.get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
        return json.loads(safe_progress(last))

    def usable(value):
        require(all(process.poll() is None for _, process in workers), "people_invitation_worker_exited")
        require(value["status"] not in ("failed", "expired", "cancelled"), "people_invitation_not_terminal",
                detail=json.dumps(value))
        return value["status"] == "ready"

    try:
        until("people_invitation_ready", sample, usable)
    except OperationError:
        owner = None
        if publisher is not None and publisher_operation is not None:
            try:
                owner = json.loads(safe_progress(progress(publisher, publisher_operation)))
            except OperationError:
                owner = {"status": "unavailable"}
        print(json.dumps({"invitationProgress": {"recipient": json.loads(safe_progress(last)),
                                                "publisher": owner, "sampleCounts": counts,
                                                "publisherAdmission": publisher_admission(
                                                    publisher, last.get("databaseId")) if publisher is not None else None,
                                                "workerExit": {label: process.poll() for label, process in workers}}}),
              flush=True)
        raise
    return last

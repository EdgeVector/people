"""Observe the real invitation operation without retaining private join material."""
import json

from invitation_preparation import safe_progress
from people_app import sdk
from share_node import until
from support import OperationError, require


def progress(node, operation):
    return sdk(node, "invite-status", operationId=operation)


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
                                                "workerExit": {label: process.poll() for label, process in workers}}}),
              flush=True)
        raise
    return last

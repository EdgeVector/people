"""Bounded real permission and account-eligibility operations before inviting."""

from contextlib import closing
import json
import uuid

from node import Connection
from people_app import ROOT, people, sdk
from support import OperationError, require


def safe_progress(value):
    return json.dumps({"status": value.get("status"), "diagnostic": value.get("diagnostic"),
                       "progress": value.get("progress"), "hasError": bool(value.get("error"))})


def refuse_invalid_join_name(node, invitation, request_id):
    try:
        sdk(node, "join-invite", invitation=invitation,
            options={"requestId": request_id, "name": "Not a native identifier", "appId": "dev-notes"})
    except OperationError:
        return
    raise OperationError("people_invitation_invalid_local_name_was_accepted")


def refuse_occupied_join_name(node, invitation, request_id, name):
    try:
        sdk(node, "join-invite", invitation=invitation,
            options={"requestId": request_id, "name": name, "appId": "dev-notes"})
    except OperationError:
        return
    raise OperationError("people_invitation_occupied_local_name_was_accepted")


def prove_permission_boundary(publisher, root):
    data = root / "apps" / "mailbox-denied" / "data"
    data.mkdir(mode=0o700, parents=True)
    publisher.call("/api/apps/register", {
        "app": "mailbox-denied",
        "app_api_version": json.loads((ROOT / "lastdb-app.json").read_text(encoding="utf-8"))["app_api_version"],
        "access": {"read": [], "write": [], "extensions": []}, "data": str(data),
    })
    with closing(Connection(publisher.app_socket)) as connection:
        connection.request("POST", "/v1/x/mailbox", json.dumps({"action": "identity"}).encode(),
                           {"Content-Type": "application/json", "X-LastDB-Client": "people-ci",
                            "X-LastDB-App": "mailbox-denied"})
        with connection.getresponse() as response:
            require(response.status == 403, "people_mailbox_permission_refusal")
            response.read(65537)


def unpaid_preparation(publisher, database):
    request_id = str(uuid.uuid4())
    try:
        sdk(publisher, "create-invite", database=database,
            options={"requestId": request_id, "appId": "dev-notes"})
    except OperationError:
        failed = sdk(publisher, "invite-status", operationId=request_id)
        require(failed["status"] == "failed" and failed.get("retryable") is True
                and "invitation" not in failed, "people_invitation_unpaid_preparation_refused")
        people(publisher, "invitation", "process")
        require(sdk(publisher, "invite-status", operationId=request_id) == failed,
                "people_invitation_eligibility_waits_for_explicit_retry")
        return failed
    raise OperationError("people_invitation_unpaid_publisher_unexpectedly_allowed")

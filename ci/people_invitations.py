"""Bounded live app invitation operation: fresh paid publisher, unpaid recipient.

This drives the installed restricted People command and client. It does not
mock the mailbox, signer, grant path or database sync, and produces no tokens
or join material in the CI summary.
"""

from contextlib import contextmanager
import os
import signal
import subprocess
import uuid

from node import OwnedNode
from invitation_preparation import prove_permission_boundary, unpaid_preparation, safe_progress
from invitation_preparation import refuse_invalid_join_name, refuse_occupied_join_name
from invitation_wait import progress, ready
from invitation_upgrades import prove_existing_read_upgrades
from people_app import command, install, launcher_env, people, sdk, write_owned
from people_app_environment import app_environment, connect_publisher, run_app_operation
from people_paid_publisher import provisioned_publisher
from people_paid_target import prove_paid_target_boundary
from share_node import declare, exchange, no_cloud_account, note, until
from support import require, running, summary


def stage(name):
    # Closed stage labels locate a refusal without printing payloads or secrets.
    print("People invitation stage: " + name, flush=True)


@contextmanager
def worker(node):
    process = subprocess.Popen([*command(node), "invitation", "process", "--watch", "--interval-ms", "1000"],
                               env=launcher_env(node), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        yield process
        require(process.poll() is None, "people_invitation_worker_alive")
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)


def record(node, database, key):
    return sdk(node, "read", database=database, schema="dev-notes/Note", key=key)


def await_text(node, database, key, text):
    return until("people_invitation_record", lambda: record(node, database, key),
                 lambda value: value.get("fields", {}).get("text") == text)


def prove_content(publisher, recipient, database):
    await_text(recipient, database, "publisher-note", "Before invitation")
    item = {"database": database, "schema": "dev-notes/Note", "op": "create",
            "key": {"hash": "member-note"}, "record": {"text": "Member created"}}
    require(sdk(recipient, "write", item=item).get("status") == "pending", "people_invitation_submit_pending")
    await_text(publisher, database, "member-note", "Member created")
    local = await_text(recipient, database, "member-note", "Member created")
    update = {**item, "op": "replace", "revision": local["revision"], "record": {"text": "Member updated"}}
    require(sdk(recipient, "write", item=update).get("status") == "pending", "people_invitation_update_pending")
    await_text(publisher, database, "member-note", "Member updated")
    await_text(recipient, database, "member-note", "Member updated")
    original = record(recipient, database, "publisher-note")
    forbidden = {**update, "key": {"hash": "publisher-note"}, "revision": original["revision"]}
    code, raw = exchange(recipient, "POST", "/v1/write", {"mutations": [forbidden]})
    require(code == 403 and b"not_record_creator" in raw, "people_invitation_creator_protection")


def prove_cancel(publisher, recipient, database):
    before = people(publisher, "db", "show", database)["sharing"]["entryHash"]
    cancelled = sdk(publisher, "create-invite", database=database,
                    options={"requestId": str(uuid.uuid4()), "appId": "dev-notes"})
    token = cancelled["invitation"]
    require(sdk(publisher, "cancel-invite", operationId=cancelled["operationId"])["status"] == "cancelled",
            "people_invitation_cancelled_locally")
    requested = sdk(recipient, "join-invite", invitation=token, options={"requestId": str(uuid.uuid4())})
    result = until("people_invitation_cancel_delivered", lambda: progress(recipient, requested["operationId"]),
                   lambda value: value["status"] == "cancelled")
    require(result["status"] == "cancelled", "people_invitation_cancel_no_acceptance")
    require(people(publisher, "db", "show", database)["sharing"]["entryHash"] == before,
            "people_invitation_cancel_no_grant")


def prove_single_use(programs, root, publisher, database, invitation, recipient_key):
    home = root / "other-recipient"
    initialized = programs.command(None, ["admin", "backup", "init", "--into", str(home),
                                           "--recovery-phrase-out", str(home / "recovery-phrase.txt"), "--json"])
    other = OwnedNode(home, programs, account=initialized["account_id"])
    with running(other):
        requested = sdk(other, "join-invite", invitation=invitation, options={"requestId": str(uuid.uuid4())})
        people(other, "invitation", "process")
        require(progress(other, requested["operationId"])["status"] == "failed", "people_invitation_second_refused")
        no_cloud_account(other)
    members = people(publisher, "db", "show", database)["sharing"]["members"]
    require(len(members) == 1 and members[0]["nodeKey"] == recipient_key
            and members[0]["role"] == "submit", "people_invitation_one_named_recipient")


def operation(programs, root, publisher, recipient):
    if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
        install(publisher, root, revision)
    stage("managed_install_probes_without_account")
    no_cloud_account(publisher)
    no_cloud_account(recipient)
    require(people(publisher, "check")["ready"] is True
            and people(recipient, "check")["ready"] is True, "people_invitation_install_probes")
    stage("create_database")
    database = people(publisher, "db", "create", "ci-mailbox-invite")["id"]
    stage("declare_content_schema")
    declare(publisher, database)
    stage("write_initial_record")
    write_owned(publisher, database, note("Before invitation", "publisher-note"))
    stage("connect_publisher")
    connect_publisher(programs, publisher)
    no_cloud_account(recipient)
    stage("unpaid_publisher_refusal")
    previous = unpaid_preparation(publisher, database)
    # Only the trusted private LastDB Cloud workflow holds the matching cloud role.
    # Public source/loopback CI never pretends that enrollment means paid.
    with provisioned_publisher(publisher.account):
        paid_operation(programs, root, publisher, recipient, database, previous)


def snapshot_grant_path(owner):
    """Closed label for the first grant, or None when that outcome is not accepted.

    A published snapshot lets the grant through. A refusal stays bound, with
    reason first_snapshot_pending because the snapshot sentence matched, and
    the grant is unrecorded. HTTP 409 is that sentence on current nodes.
    HTTP 503 code busy is that sentence after lastdb#2374.
    """
    diagnostic = owner.get("diagnostic") if isinstance(owner.get("diagnostic"), dict) else {}
    recorded = (owner.get("progress") or {}).get("grantRecorded") is True
    status = owner.get("status")
    if status in ("publishing", "complete") and recorded:
        return "granted_on_first_pass"
    if (status != "bound" or recorded or diagnostic.get("reason") != "first_snapshot_pending"):
        return None
    http = diagnostic.get("httpStatus")
    if http == 409:
        return "refused_409_snapshot_sentence"
    if http == 503 and diagnostic.get("code") == "busy":
        return "refused_503_busy_snapshot"
    return None


def prove_snapshot_pending_grant(publisher, recipient):
    """Grant immediately after create. Either outcome finishes on a later pass."""
    stage("grant_before_first_snapshot")
    fresh = people(publisher, "db", "create", "ci-snapshot-invite")["id"]
    request_id = str(uuid.uuid4())
    created = sdk(publisher, "create-invite", database=fresh, options={"requestId": request_id})
    require(created["status"] == "open", "people_invitation_snapshot_open")
    join_id = str(uuid.uuid4())
    joined = sdk(recipient, "join-invite", invitation=created["invitation"], options={"requestId": join_id})
    require(joined["status"] == "waiting", "people_invitation_snapshot_join_waiting")
    people(recipient, "invitation", "process")
    uploaded = progress(recipient, join_id)
    require(uploaded["status"] == "waiting" and uploaded.get("progress", {}).get("requestUploaded") is True,
            "people_invitation_snapshot_request_uploaded", detail=safe_progress(uploaded))
    people(publisher, "invitation", "process")
    owner = progress(publisher, request_id)
    path = snapshot_grant_path(owner)
    require(path is not None, "people_invitation_first_snapshot_unexpected", detail=safe_progress(owner))
    print("People invitation first snapshot path: " + path, flush=True)
    with worker(publisher) as owner_worker, worker(recipient) as recipient_worker:
        workers = (("publisher", owner_worker), ("recipient", recipient_worker))
        result = ready(recipient, join_id, publisher=publisher, publisher_operation=request_id, workers=workers)
        require(result["status"] == "ready" and result["databaseId"] == fresh,
                "people_invitation_first_snapshot_later_pass")
        completed = progress(publisher, request_id)
        require(completed["status"] == "complete" and completed.get("grantPublished") is True,
                "people_invitation_first_snapshot_published", detail=safe_progress(completed))


def paid_operation(programs, root, publisher, recipient, database, previous):
    prove_snapshot_pending_grant(publisher, recipient)
    stage("mailbox_permission_boundary")
    prove_permission_boundary(publisher, root)
    prove_paid_target_boundary(publisher)
    stage("create_link")
    request_id = previous["operationId"]
    created = sdk(publisher, "create-invite", database=database,
                  options={"requestId": request_id, "appId": "dev-notes"})
    require(created["status"] == "open" and created["role"] == "submit"
            and created["operationId"] == request_id, "people_invitation_created")
    require(created["inviteId"] == previous["inviteId"] and created["expiresAt"] == previous["expiresAt"],
            "people_invitation_retry_preserves_link_and_deadline")
    replay = sdk(publisher, "create-invite", database=database,
                 options={"requestId": request_id, "appId": "dev-notes"})
    require(replay["invitation"] == created["invitation"], "people_invitation_copy_reuses_link")
    join_id = str(uuid.uuid4())
    inspected = sdk(recipient, "inspect-invite", invitation=created["invitation"], options={"appId": "dev-notes"})
    require(inspected["databaseId"] == database and inspected["role"] == "submit"
            and inspected["publisher"] == created["publisher"] and "operationId" not in inspected,
            "people_invitation_preview_without_claim")
    stage("request_accountless_join")
    refuse_invalid_join_name(recipient, created["invitation"], join_id)
    occupied = people(recipient, "db", "create", "ci-invite-occupied")["id"]
    refuse_occupied_join_name(recipient, created["invitation"], join_id, "ci-invite-occupied")
    joined = sdk(recipient, "join-invite", invitation=created["invitation"],
                 options={"requestId": join_id, "appId": "dev-notes", "name": "ci-invite-raced"})
    require(joined["operationId"] == join_id and joined["status"] == "waiting", "people_invitation_waiting")
    people(recipient, "invitation", "process")
    waiting = progress(recipient, join_id)
    require(waiting["status"] == "waiting", "people_invitation_requires_publisher_worker", detail=safe_progress(waiting))
    raced = people(recipient, "db", "create", "ci-invite-raced")["id"]
    # Both sides resume saved operations after the initial commands have exited.
    stage("process_workers_and_download")
    with worker(publisher) as owner_worker, worker(recipient) as recipient_worker:
        workers = (("publisher", owner_worker), ("recipient", recipient_worker))
        result = ready(recipient, join_id, publisher=publisher, publisher_operation=request_id, workers=workers)
        require(result["databaseId"] == database and result["role"] == "submit", "people_invitation_database")
        local = people(recipient, "db", "list")
        require(any(row["id"] == occupied and row.get("name") == "ci-invite-occupied" for row in local)
                and any(row["id"] == raced and row.get("name") == "ci-invite-raced" for row in local)
                and any(row["id"] == database and row.get("name") is None for row in local),
                "people_invitation_alias_race_keeps_local_databases")
        stage("read_create_and_later_update")
        prove_content(publisher, recipient, database)
        stage("cancel_unused_invitation")
        prove_cancel(publisher, recipient, database)
        stage("refuse_second_recipient")
        prove_single_use(programs, root, publisher, database, created["invitation"], result["recipient"])
        prove_existing_read_upgrades(publisher, recipient, workers, await_text)
    stage("restart_and_exact_grant_publication")
    with worker(publisher) as owner_worker, worker(recipient) as recipient_worker:
        workers = (("publisher", owner_worker), ("recipient", recipient_worker))
        require(ready(recipient, join_id, publisher=publisher, publisher_operation=request_id,
                      workers=workers)["status"] == "ready", "people_invitation_restart_recovery")
        completed = progress(publisher, request_id)
        require(completed["status"] == "complete" and completed.get("grantPublished") is True
                and len(completed.get("grantEntryHash", "")) == 64, "people_invitation_exact_grant_publication")
    no_cloud_account(recipient)
    summary("People 1.1 (" + app_environment() + "): an accountless fresh recipient joined through the encrypted mailbox, read the "
            "publisher record, created and later replaced its own record through ordinary submit proposals. "
            "Unrelated-record edits and undeclared mailbox access were refused. Copy/restart/cancellation "
            "used durable People operations. No invitation, private key or join material was retained.")


if __name__ == "__main__":
    run_app_operation(operation)

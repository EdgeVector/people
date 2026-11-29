"""Prove Org against the DEV cloud: a write member's proposals may change any record.

Org is the `write` role. Only the publisher's signature changes a database, so a
write member's change is a proposal like any other member's. The publisher's node
accepts it by the member's role: `write` may change any record, `submit` may create
records and change the ones it created. The app calls the LastDB app SDK's
`changeRecord`, and the node answers `pending` for every member change. A member's
`/v1/write` to a received database is refused.

The recipe starts three nodes: the publisher, a writer (Ana) and a reader (Cam).
"""

import os
import sys

from direct_report import attach, watch_rows
from people_app import ROOT, install, people, sdk, write_owned
from people_direct import create, enroll, fail, grant, handoff, refuse_write, revoke, wait_role
from share_node import (
    SCHEMA, await_decisions, await_empty_grants, connect, declare, ensure_relay, keyed,
    local_node, no_cloud_account, note, report, until,
)
from support import OperationError, run_operation, running

# The People text a member sees. It is read, not copied.
sys.path.append(str(ROOT / "src"))
from org import MEMBER_TEXT  # noqa: E402


def change(node, database, key, text, revision=None):
    """One change through the LastDB app SDK: a create, or a replace at `revision`."""
    op = {"mutationType": "create", "key": {"hash": key, "range": None}, "alternates": {},
          "expected": {"type": "absent"}, "record": {"text": text}}
    if revision is not None:
        op.update(mutationType="replace", expected={"type": "revision", "revision": revision})
    return sdk(node, "change", database=database, schema=SCHEMA, op=op)


def proposed(node, database, key, text, revision, stage, outcome):
    """Propose one change. The node answers pending, keeps its copy, and the publisher decides."""
    before = keyed(node, database, [key])[0]
    answer = change(node, database, key, text, revision)
    sequence = answer.get("submissionSequence")
    if answer.get("status") != "pending" or type(sequence) is not int or sequence < 1:
        fail("%s_not_pending" % stage, "status=%s" % (answer.get("status") or answer.get("refused") or "-"))
    if keyed(node, database, [key])[0] != before:
        fail("%s_changed_locally" % stage, "the node changed its copy for a change it answered pending")
    found = await_decisions(node, database, [answer["mutationId"]], "%s_decided" % stage)
    if found != [outcome]:
        fail("%s_outcome" % stage, "status=%s expected=%s" % (found[0] if found else "-", outcome))


def text_is(text, author=None, creator=None):
    def done(rows):
        return all(row and row["fields"].get("text") == text
                   and (author is None or row.get("updated_by") == author)
                   and (creator is None or row.get("created_by") == creator) for row in rows)
    return done


def writer_creates(ana, everyone, database, keys):
    proposed(ana, database, "org-1", "From the writer", None, "org_writer_create", "published")
    watch_rows(everyone, database, "org-1", "org_writer_create_visible",
               text_is("From the writer", keys["Ana"], keys["Ana"]))
    report("The writer's new record answered pending, was accepted by the publisher's node, "
           "and reached everyone with the writer as author.")


def writer_changes_seed(ana, everyone, database, keys):
    seed = keyed(ana, database, ["seed"])[0]
    proposed(ana, database, "seed", "Changed by the writer", seed["revision"], "org_writer_seed", "published")
    watch_rows(everyone, database, "seed", "org_writer_seed_visible",
               text_is("Changed by the writer", keys["Ana"]))
    report("The writer's change to the publisher's own record was accepted and reached everyone.")


def shown_text(ana, publisher, database, role):
    until("org_member_text_%s" % role, lambda: people(ana, "db", "show", database),
          lambda shown: shown.get("writeAccess") == MEMBER_TEXT[role])
    if "writeAccess" in people(publisher, "db", "show", database):
        fail("org_publisher_text", "the publisher view shows writeAccess")


def reader_refused(cam, publisher, database):
    answer = change(cam, database, "org-reader", "From the reader")
    if answer != {"refused": "PermissionDeniedError"}:
        fail("org_reader_not_refused", "status=%s" % (answer.get("status") or answer.get("refused") or "-"))
    for node in (cam, publisher):
        if keyed(node, database, ["org-reader"])[0] is not None:
            fail("org_reader_record", "the reader's refused change left a record")
    report("The reader's change was refused (PermissionDeniedError) and left no record.")


def leave_org(publisher, ana, database, keys, everyone, granted):
    """Reduce the writer to submit. Its change to the publisher's record is not accepted."""
    grant(publisher, database, keys["Ana"], "all", granted)
    wait_role(ana, database, "submit", None, "org_reduced", "Ana")
    shown_text(ana, publisher, database, "submit")
    seed = keyed(ana, database, ["seed"])[0]
    proposed(ana, database, "seed", "After the reduction", seed["revision"], "org_submit_seed", "not_accepted")
    for name, node in everyone:
        if keyed(node, database, ["seed"])[0]["fields"].get("text") != "Changed by the writer":
            fail("org_submit_seed_changed", "node=%s" % name)
    proposed(ana, database, "org-2", "After the reduction", None, "org_submit_create", "published")
    watch_rows(everyone, database, "org-2", "org_submit_create_visible",
               text_is("After the reduction", keys["Ana"], keys["Ana"]))
    report("After the writer was reduced to submit, its change to the publisher's record was "
           "not accepted, and its new record was accepted.")


def share(programs, root, publisher, ana, cam, database, granted):
    members = (("Ana", ana), ("Cam", cam))
    for node in (ana, cam):
        no_cloud_account(node)
    publisher_key, keys = enroll(programs, publisher, members, root)
    grant(publisher, database, keys["Cam"], "read", granted)
    handoff(publisher, cam, database, "Cam", publisher_key, "from-cam", "read", keys["Cam"])
    grant(publisher, database, keys["Ana"], "write", granted)
    handoff(publisher, ana, database, "Ana", publisher_key, "from-ana", "write", keys["Ana"])
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam))
    for person, node in members:
        watch_rows(((person, node),), database, "seed", "org_seed", text_is("Seed"))
    shown_text(ana, publisher, database, "write")
    writer_creates(ana, everyone, database, keys)
    writer_changes_seed(ana, everyone, database, keys)
    refuse_write(ana, "Ana", database, "org-direct", "org_writer_write")
    report("The writer's /v1/write to the received database was refused with 403.")
    reader_refused(cam, publisher, database)
    leave_org(publisher, ana, database, keys, everyone, granted)


def operation(programs, root, publisher, recipient):
    database = None
    roster = [("publisher", publisher), ("Ana", recipient)]
    try:
        if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
            install(publisher, root, revision)
        name = "ci-org-%s-%s" % (os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
        database = create(publisher, name)
        declare(publisher, database)
        write_owned(publisher, database, note("Seed", "seed"))
        connect(programs, publisher)
        await_empty_grants(publisher, database)
        ensure_relay(publisher, database)
        reader = local_node(programs, root, "cam")
    except OperationError as error:
        attach(error, roster, database, evidence=True)
        raise
    roster = [("publisher", publisher), ("Ana", recipient), ("Cam", reader)]
    granted, failed = [], False
    try:
        with running(reader):
            try:
                share(programs, root, publisher, recipient, reader, database, granted)
            except OperationError as error:
                attach(error, roster, database, evidence=True)
                raise
    except Exception:
        failed = True
        raise
    finally:
        try:
            revoke(publisher, database, list(dict.fromkeys(granted)), failed)
        except OperationError as error:
            attach(error, roster, database, evidence=True)
            raise


if __name__ == "__main__":
    # OwnedNode discards daemon stderr unless this name is set. The failure
    # detail reads that file from each node home.
    os.environ["PEOPLE_DIRECT_DAEMON_LOG"] = "daemon.log"
    run_operation(operation)

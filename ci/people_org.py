"""Prove Org against the DEV cloud: one shared database with an org-sized roster of mixed roles.

An org is not a code path. It is a shared database with many members and the roles
People's presets give them: `read`, `submit` (Share proposals) and `write` (Org direct
publish). LastDB and the relay see only the grants. A `write` grant publishes Direct
entries on the member's own stream. A `submit` grant sends Proposals the publisher
decides: new records and changes to records that member created. `read` cannot write.
The app calls the LastDB app SDK's `write`, and the node answers `applied` for a write
grant and `pending` for a submit grant. A reader's is refused.

The recipe starts four nodes: the publisher, a writer (Ana), a contributor (Bo) and a
reader (Cam). The other members are key-only identities (`org_members.py`). The org's
grants ending and renewing, its snapshot and its cleanup: that is people-org-lifecycle.
"""

import os
import sys
import time

from direct_report import attach, watch_rows
from org_members import apply_presets, expect_roster, expected_roles, key_only, save_contacts
from people_app import ROOT, install, people, sdk, write_owned
from people_direct import create, enroll, fail, grant, handoff, member_write, wait_role
from rule_refusal import doomed
from share_node import (
    SCHEMA, await_decisions, await_empty_grants, connect, declare, ensure_relay, keyed,
    local_node, no_cloud_account, note, replacement, report, until,
)
from support import OperationError, run_operation, running

# The People text a member sees. It is read, not copied.
sys.path.append(str(ROOT / "src"))
from org import MEMBER_TEXT  # noqa: E402

# Key-only members beside the three real ones: 63 signed grants in all. Every member
# that may propose (`submit`) costs each node one relay listing in each sync turn,
# because a node lists the streams of one writer per call. Write-grant streams are
# also discoverable. Measured on the DEV relay, from `pending` to the decision on the
# member's node: about 10 seconds with 2 such members, 13 with 4, 42 with 26 and 50
# with 38. The recipe keeps 18 depositors (8 submit + 8 write key-only, plus Bo and
# Ana), inside its 150 second waits, and reports how long its proposals took.
KEY_ONLY = {"read": 44, "submit": 8, "write": 8}
DECISIONS = []


def change(node, database, key, text, revision=None):
    """One change through the LastDB app SDK's write call: a create, or a replace at `revision`."""
    item = {"database": database, "schema": SCHEMA, "op": "create", "key": {"hash": key},
            "record": {"text": text}}
    if revision is not None:
        item.update(op="replace", revision=revision)
    return sdk(node, "write", item=item)


def proposed(node, database, key, text, revision, stage, outcome):
    """Propose one change (submit grant). The node answers pending until the publisher decides."""
    before = keyed(node, database, [key])[0]
    answer = change(node, database, key, text, revision)
    sequence = answer.get("submission_sequence")
    if answer.get("status") != "pending" or type(sequence) is not int or sequence < 1:
        fail("%s_not_pending" % stage, "status=%s" % (answer.get("status") or answer.get("refused") or "-"))
    if keyed(node, database, [key])[0] != before:
        fail("%s_changed_locally" % stage, "the node changed its copy for a change it answered pending")
    asked = time.monotonic()
    found = await_decisions(node, database, [answer["mutation_id"]], "%s_decided" % stage)
    DECISIONS.append(time.monotonic() - asked)
    if found != [outcome]:
        fail("%s_outcome" % stage, "status=%s expected=%s" % (found[0] if found else "-", outcome))


def published(node, database, key, text, revision, stage):
    """Direct write (write grant). The node answers applied and the record lands locally."""
    answer = change(node, database, key, text, revision)
    if answer.get("status") != "applied":
        fail("%s_not_applied" % stage, "status=%s" % (answer.get("status") or answer.get("refused") or "-"))
    row = keyed(node, database, [key])[0]
    if not row or row["fields"].get("text") != text:
        fail("%s_missing" % stage, "the applied write left no matching local record")


def text_is(text, author=None, creator=None):
    def done(rows):
        return all(row and row["fields"].get("text") == text
                   and (author is None or row.get("updated_by") == author)
                   and (creator is None or row.get("created_by") == creator) for row in rows)
    return done


def writer_creates(ana, everyone, database, keys):
    published(ana, database, "org-1", "From the writer", None, "org_writer_create")
    watch_rows(everyone, database, "org-1", "org_writer_create_visible",
               text_is("From the writer", keys["Ana"], keys["Ana"]))
    report("The writer's new record answered applied and reached everyone with the writer as author.")


def writer_changes_seed(ana, everyone, database, keys):
    seed = keyed(ana, database, ["seed"])[0]
    published(ana, database, "seed", "Changed by the writer", seed["revision"], "org_writer_seed")
    watch_rows(everyone, database, "seed", "org_writer_seed_visible",
               text_is("Changed by the writer", keys["Ana"]))
    report("The writer's direct change to the publisher's own record reached everyone.")


def shown_text(member, publisher, database, role):
    until("org_member_text_%s" % role, lambda: people(member, "db", "show", database),
          lambda shown: shown.get("writeAccess") == MEMBER_TEXT[role])
    if "writeAccess" in people(publisher, "db", "show", database):
        fail("org_publisher_text", "the publisher view shows writeAccess")


def reader_refused(cam, publisher, database):
    answer = change(cam, database, "org-reader", "From the reader")
    if answer != {"refused": "permission_denied"}:
        fail("org_reader_not_refused", "status=%s" % (answer.get("status") or answer.get("refused") or "-"))
    for node in (cam, publisher):
        if keyed(node, database, ["org-reader"])[0] is not None:
            fail("org_reader_record", "the reader's refused change left a record")
    report("The reader's change was refused (403 permission_denied) and left no record.")


def weaker_grant_kept(publisher, ana, database, keys, granted):
    """Grants only add. A weaker grant for the writer writes no entry, and it stays a writer."""
    grant(publisher, database, keys["Ana"], "submit", granted)
    wait_role(ana, database, "write", None, "org_weaker_grant", "Ana")
    roles = {row.get("nodeKey"): row.get("role")
             for row in (people(publisher, "db", "show", database).get("sharing") or {}).get("members") or []}
    if roles.get(keys["Ana"]) != "write":
        fail("org_weaker_grant_roster", "role=%s" % (roles.get(keys["Ana"]) or "-"))
    report("A weaker grant for the writer changed nothing: grants only add.")


def contributor_rules(ana, bo, everyone, database, keys):
    """A `submit` member creates and changes its own records, and no one else's."""
    proposed(bo, database, "org-bo", "From the contributor", None, "org_submit_create", "published")
    watch_rows(everyone, database, "org-bo", "org_submit_create_visible",
               text_is("From the contributor", keys["Bo"], keys["Bo"]))
    own = keyed(bo, database, ["org-bo"])[0]
    proposed(bo, database, "org-bo", "Changed by its creator", own["revision"], "org_submit_own", "published")
    watch_rows(everyone, database, "org-bo", "org_submit_own_visible",
               text_is("Changed by its creator", keys["Bo"], keys["Bo"]))
    row = keyed(bo, database, ["org-1"])[0]
    # The contributor's own node refuses this change; a node from before lastdb#2041 sends it.
    foreign = doomed(bo, database, replacement(None, "org-1", "Changed by the contributor", row["revision"]),
                     "not_record_creator", "org_submit_foreign")
    watch_rows(everyone, database, "org-1", "org_submit_foreign_kept",
               text_is("From the writer", keys["Ana"], keys["Ana"]))
    report("The contributor's new record and its change to that record were accepted. Its change to "
           "the writer's record %s, and changed no node." % foreign)
    theirs = keyed(ana, database, ["org-bo"])[0]
    published(ana, database, "org-bo", "Changed by the writer", theirs["revision"], "org_writer_foreign")
    watch_rows(everyone, database, "org-bo", "org_writer_foreign_visible",
               text_is("Changed by the writer", keys["Ana"], keys["Bo"]))
    report("The writer's direct change to the contributor's record reached everyone.")


def differences(names, keys, found):
    """Where the nodes disagree: `key.field` for each field that is not the same on every node."""
    notes = []
    for index, key in enumerate(keys):
        rows = [node_rows[index] for node_rows in found]
        if any(row is None for row in rows):
            notes.append("%s absent on %s" % (key, ",".join(name for name, row in zip(names, rows) if row is None)))
            continue
        # A revision is a token of one node. It names the same winning write on every node,
        # but it is not the same string, so it is not compared.
        values = [{"text": row["fields"].get("text"), "created_by": row.get("created_by"),
                   "updated_by": row.get("updated_by")} for row in rows]
        for field in ("text", "created_by", "updated_by"):
            seen = [str(value[field])[:8] for value in values]
            if len(set(seen)) != 1:
                # Spaces keep the failure redaction from reading the list as one long token.
                notes.append("%s %s: %s;" % (key, field, " | ".join(seen)))
    return notes


def converged(everyone, database):
    """Every real node holds the same records: text, creator and last author."""
    keys = ["seed", "org-1", "org-bo"]
    names = [name for name, _node in everyone]
    state = {}

    def read():
        state["found"] = [keyed(node, database, keys + ["org-reader", "org-direct"]) for _name, node in everyone]
        return differences(names, keys, [rows[:3] for rows in state["found"]])

    try:
        until("org_converged", read, lambda notes: not notes)
    except OperationError as error:
        notes = differences(names, keys, [rows[:3] for rows in state.get("found") or []])
        raise OperationError("org_converged", command_output=(" ".join(notes)[:500] or "unread", ""),
                             socket_refusal=error.socket_refusal) from error
    if any(row is not None for rows in state["found"] for row in rows[3:]):
        fail("org_refused_record_kept", "a refused change left a record on a node")
    timing = (" The %d proposals took %.0fs to %.0fs each from pending to the decision on the "
              "member's node." % (len(DECISIONS), min(DECISIONS), max(DECISIONS)) if DECISIONS else "")
    report("The publisher, the writer, the contributor and the reader hold the same records, with the "
           "same creator and last author.%s" % timing)


def org_roster(programs, root, publisher, database, keys, granted):
    """Give 63 members their roles through People, and check the signed grants name them all."""
    started = time.monotonic()
    members = key_only(programs, root, KEY_ONLY)
    save_contacts(publisher, members)
    apply_presets(publisher, database, members)
    grant(publisher, database, keys["Cam"], "read", granted)
    grant(publisher, database, keys["Bo"], "submit", granted)
    grant(publisher, database, keys["Ana"], "write", granted)
    expected = expected_roles(members, {keys["Cam"]: "read", keys["Bo"]: "submit", keys["Ana"]: "write"})
    counts = expect_roster(publisher, database, expected, "org_roster")
    report("The org database has %d members by signed grant: %d read, %d submit and %d write. "
           "Three of them run a node. Setting the roster took %.0fs."
           % (len(expected), counts["read"], counts["submit"], counts["write"], time.monotonic() - started))
    return expected


def share(programs, root, publisher, ana, bo, cam, database, granted):
    members = (("Ana", ana), ("Bo", bo), ("Cam", cam))
    for _person, node in members:
        no_cloud_account(node)
    publisher_key, keys = enroll(programs, publisher, members, root)
    expected = org_roster(programs, root, publisher, database, keys, granted)
    for person, node, local_name, role in (("Cam", cam, "from-cam", "read"), ("Bo", bo, "from-bo", "submit"),
                                           ("Ana", ana, "from-ana", "write")):
        handoff(publisher, node, database, person, publisher_key, local_name, role, keys[person])
    everyone = (("publisher", publisher), ("Ana", ana), ("Bo", bo), ("Cam", cam))
    for person, node in members:
        watch_rows(((person, node),), database, "seed", "org_seed", text_is("Seed"))
    shown_text(ana, publisher, database, "write")
    shown_text(bo, publisher, database, "submit")
    writer_creates(ana, everyone, database, keys)
    writer_changes_seed(ana, everyone, database, keys)
    outcomes = {
        "Ana": member_write(ana, "Ana", database, "org-direct-ana", "org_member_write", expect="applied"),
        "Bo": member_write(bo, "Bo", database, "org-direct-bo", "org_member_write", expect="pending"),
    }
    report("The writer's /v1/write applied directly (%s); the contributor's was queued as a "
           "proposal (%s)." % (outcomes["Ana"], outcomes["Bo"]))
    contributor_rules(ana, bo, everyone, database, keys)
    reader_refused(cam, publisher, database)
    weaker_grant_kept(publisher, ana, database, keys, granted)
    expect_roster(publisher, database, expected, "org_roster_after")
    converged(everyone, database)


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
        contributor = local_node(programs, root, "bo")
        reader = local_node(programs, root, "cam")
    except OperationError as error:
        attach(error, roster, database, evidence=True)
        raise
    roster = [("publisher", publisher), ("Ana", recipient), ("Bo", contributor), ("Cam", reader)]
    # These grants last People's default 24 hours. The run's database is not reused.
    with running(contributor), running(reader):
        try:
            share(programs, root, publisher, recipient, contributor, reader, database, [])
        except OperationError as error:
            attach(error, roster, database, evidence=True)
            raise


if __name__ == "__main__":
    # OwnedNode discards daemon stderr unless this name is set. The failure
    # detail reads that file from each node home.
    os.environ["PEOPLE_DIRECT_DAEMON_LOG"] = "daemon.log"
    run_operation(operation, allow_reference_relay=True)

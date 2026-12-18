"""Prove the life of an org database against the DEV cloud, through People's commands.

An org is a shared database with many members. It runs the personal database's code:
grants that end and renew, one owner snapshot, and a cleanup that is only that snapshot.
Writers hold `write` and publish directly; contributors hold `submit` and propose.
This recipe follows one org database through that life:

1. People grants 43 members their roles for a short grant length (`--grant-length`).
   Three run a node: a writer (Ana), a reader (Cam) and a contributor (Dan). The
   others are key-only identities (`org_members.py`).
2. The owner's node renews every grant before it ends, with no People command. After
   the first grant end has passed, the members still receive records and the writer
   publishes directly.
3. `people grant remove` stops renewal for Dan. After his grant end the relay refuses
   him, he receives nothing new, and every other member stays active.
4. The owner takes the snapshot of the org database and sweeps the relay
   (`lastdb cloud snapshot|sweep --database`, the personal commands). Cam is
   stopped before it.
5. Cam restarts behind what the relay kept, restores from the snapshot and converges.
   A new member (Eve) is granted `write` after the cleanup, restores from the snapshot
   and publishes. Ana, who never stopped, publishes again.
6. The run ends with one more snapshot and sweep, so the relay holds the newest
   snapshot of the run's database and what follows it.
7. The recipe counts how often each node restarted itself in place, and how many of
   those it did not plan: a connected node that a sweep pushed behind.

The role rules at org size are people-org.

Two legs run this life cycle side by side, each from its own fresh identities and each short
enough for the CI gate (`LIFECYCLE_PART`, set by `dev-sharing.yml`):

- `people-org-lifecycle` (part `renewal`): steps 1 to 3, then one last snapshot and sweep of
  its own database so the relay holds only the newest snapshot of it, and step 7.
- `people-org-restore` (part `restore`): step 1, the writer's first direct write, then steps
  4 to 7. Nobody is removed here, so the owner's node keeps renewing every grant through
  the run.
"""

import json
import os
import time

from direct_nodes import clip_public, cloud_sync, owner_status
from direct_report import attach, watch_rows
from org_members import (
    apply_presets, expect_roster, expected_roles, grant_role, key_only, roster, save_contacts,
    sharing_change, sharing_view,
)
from people_app import install, people, write_owned
from people_chain_views import self_role
from people_direct import create, enroll, fail, handoff
from people_org import published, text_is
from share_node import (
    await_empty_grants, connect, declare, ensure_relay, keyed, local_node, no_cloud_account, node_key, note,
    report,
)
from support import OperationError, retry, run_operation, running

# Short, so the run sees two renewals and one grant end. The owner's node renews a
# grant when it ends within half a period.
GRANT = "90s"
GRANT_S = 90
MARGIN_S = 30
KEY_ONLY = {"read": 16, "submit": 16, "write": 8}


def now_ms():
    return int(time.time() * 1000)


def sleep_until(end_ms, extra_s=2):
    time.sleep(max(0.0, end_ms / 1000 + extra_s - time.time()))


def owner_note(publisher, everyone, database, key, text, stage):
    """The owner writes one record, and every named node receives it."""
    write_owned(publisher, database, note(text, key))
    watch_rows(everyone, database, key, stage, text_is(text))


def grant_org(programs, root, publisher, database, keys):
    """Step 1. Every member gets its role for one short grant period."""
    members = key_only(programs, root, KEY_ONLY)
    save_contacts(publisher, members)
    started = time.monotonic()
    apply_presets(publisher, database, members, grant_length=GRANT)
    for person, role in (("Cam", "read"), ("Dan", "submit"), ("Ana", "write")):
        grant_role(publisher, database, keys[person], role, GRANT)
    expected = expected_roles(members, {keys["Cam"]: "read", keys["Dan"]: "submit", keys["Ana"]: "write"})
    counts = expect_roster(publisher, database, expected, "lifecycle_roster")
    ends = sharing_view(publisher, database).get("grantEnds") or {}
    if set(ends) != set(expected) or any(end > now_ms() + GRANT_S * 1000 for end in ends.values()):
        fail("lifecycle_grant_ends", "ends=%d members=%d" % (len(ends), len(expected)))
    report("1. People granted %d members for %s each in %.0fs: %d read, %d submit, %d write. "
           "Three of them run a node." % (len(expected), GRANT, time.monotonic() - started,
                                          counts["read"], counts["submit"], counts["write"]))
    return expected, ends


def renewed(publisher, database, expected, first_ends):
    """Step 2a. The owner's node renews every grant before its end. People writes nothing."""
    pending, late = dict(first_ends), []
    started = time.monotonic()

    def read():
        ends = sharing_view(publisher, database).get("grantEnds") or {}
        at = now_ms()
        for key in [key for key in pending if ends.get(key, 0) > pending[key]]:
            if at >= pending.pop(key):
                late.append(key)
        return {"not_renewed": len(pending), "of": len(first_ends)}

    retry("lifecycle_renewal", read, lambda left: left["not_renewed"] == 0, seconds=GRANT_S + MARGIN_S)
    if late:
        fail("lifecycle_renewal_late", "%d grants were renewed after their grant end" % len(late))
    if roster(publisher, database) != expected:
        fail("lifecycle_renewal_roster", "a renewal changed the roster")
    report("2. The owner's node renewed all %d grants before their grant end, %.0fs after the wait began. "
           "People wrote no entry." % (len(first_ends), time.monotonic() - started))


def remove_member(publisher, database, key):
    """Step 3a. `people grant remove`: renewal stops, and access ends at the current grant end."""
    sharing_change(publisher, database, "grant", "remove", database, key)
    view = sharing_view(publisher, database)
    end = (view.get("grantEnds") or {}).get(key)
    renew_until = (view.get("renewUntil") or {}).get(key)
    at = now_ms()
    if type(end) is not int or type(renew_until) is not int or renew_until > at or end > at + GRANT_S * 1000:
        fail("lifecycle_remove_ack", "end_in_ms=%s renew_until_in_ms=%s" % (
            end - at if type(end) is int else "-", renew_until - at if type(renew_until) is int else "-"))
    report("3. People removed Dan: renewal stopped, and his grant ends in %.0fs." % ((end - at) / 1000))
    return end


def still_served(publisher, ana, cam, database, keys, first_ends):
    """Step 2b. After the first grant end, a renewed member still reads and publishes."""
    sleep_until(max(first_ends[keys["Ana"]], first_ends[keys["Cam"]]))
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam))
    owner_note(publisher, everyone, database, "after-first-end", "After the first grant end",
               "lifecycle_after_first_end")
    published(ana, database, "org-ana", "From the writer", None, "lifecycle_renewed_write")
    watch_rows(everyone, database, "org-ana", "lifecycle_renewed_write_visible",
               text_is("From the writer", keys["Ana"], keys["Ana"]))
    report("2b. After the first grant end the reader and the writer received a new record, "
           "and the writer's direct write reached everyone: the relay serves renewed members.")


def relay_refusal(node, database):
    """The relay's refusal of this node's sync of the database, from its own status."""
    cloud = cloud_sync(owner_status(node)) or {}
    item = (cloud.get("databases") or {}).get(database) or {}
    errors = [(item.get(side) or {}).get("last_error") for side in ("download", "upload")]
    return [clip_public(error, 300) for error in errors
            if isinstance(error, str) and ("HTTP 403" in error or '"field":"grant"' in error)]


def member_ended(publisher, ana, cam, dan, database, expected, keys, end):
    """Step 3b. After Dan's grant end the relay refuses him and the others continue."""
    sleep_until(end)
    remaining = {key: role for key, role in expected.items() if key != keys["Dan"]}
    retry("lifecycle_member_left", lambda: roster(publisher, database),
          lambda found: keys["Dan"] not in found, seconds=MARGIN_S)
    counts = expect_roster(publisher, database, remaining, "lifecycle_roster_after_removal")
    ends = sharing_view(publisher, database).get("grantEnds") or {}
    if any(ends.get(key, 0) <= end for key in remaining):
        fail("lifecycle_others_not_renewed", "a remaining member's grant ends no later than the removed one's")
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam))
    owner_note(publisher, everyone, database, "after-removal", "After the removal", "lifecycle_after_removal")
    refusal = retry("lifecycle_relay_refusal", lambda: relay_refusal(dan, database), bool, seconds=60)
    if keyed(dan, database, ["after-removal"])[0] is not None:
        fail("lifecycle_removed_member_received", "a record written after the grant end reached Dan")
    role = self_role(dan, database)
    if role:
        fail("lifecycle_removed_member_role", "role=%s" % role)
    report("3b. After Dan's grant end the relay refused his node (%s), he did not receive the next "
           "record and holds no role. The other %d members stayed active (%d read, %d submit, %d write) "
           "and the reader and the writer received that record."
           % (refusal[0][:80], len(remaining), counts["read"], counts["submit"], counts["write"]))
    return remaining


def known(node, database):
    """The newest snapshot this node knows for the database, or None.

    Read from the owner API (`GET /api/v2/status`, `status.cloud_sync.databases.<id>.snapshot`:
    state, seq, streams, files), never from files in the node home.
    """
    cloud = cloud_sync(owner_status(node)) or {}
    databases = cloud.get("databases")
    item = databases.get(database) if isinstance(databases, dict) else None
    snapshot = item.get("snapshot") if isinstance(item, dict) else None
    return snapshot if isinstance(snapshot, dict) else None


def installed(node, name, database, seq):
    """Wait until this node installed the owner's snapshot `seq`, or a newer one."""
    found = retry("lifecycle_snapshot_installed_%s" % name.lower(), lambda: known(node, database) or {},
                  lambda value: value.get("state") == "installed" and type(value.get("seq")) is int
                  and value["seq"] >= seq)
    return found["seq"]


def snapshot_and_sweep(programs, publisher, database, floor=0):
    """The owner's snapshot and the sweep, with the personal database's commands."""
    started = time.monotonic()
    programs.command(publisher.home, ["cloud", "snapshot", "--database", database, "--wait"], timeout=300)
    taken = known(publisher, database) or {}
    seq = taken.get("seq")
    if taken.get("state") != "published" or type(seq) is not int or seq <= floor \
            or type(taken.get("streams")) is not int or taken["streams"] < 2:
        fail("lifecycle_snapshot_record", "state=%s seq=%s streams=%s floor=%s" % (
            taken.get("state"), seq, taken.get("streams"), floor))
    swept = programs.command(publisher.home, ["cloud", "sweep", "--database", database, "--wait"], timeout=300)
    swept = swept if isinstance(swept, dict) else {}
    if swept.get("seq") != seq or swept.get("missing_files") != 0 \
            or type(swept.get("entries")) is not int:
        fail("lifecycle_sweep_report", "seq=%s expected=%s missing_files=%s entries=%s" % (
            swept.get("seq"), seq, swept.get("missing_files"), swept.get("entries")))
    text = ("snapshot %d over %d streams (%s files); after the sweep the relay holds that snapshot, what "
            "follows it (entries read: %s) and %s stored files, with %s files dropped, in %.0fs"
            % (seq, taken["streams"], taken.get("files"), swept.get("entries"), swept.get("cloud_files"),
               swept.get("dropped_files"), time.monotonic() - started))
    return seq, text


def cleanup(programs, publisher, ana, cam, database):
    """Step 4. Cam stops, the owner writes, takes the snapshot and sweeps the relay."""
    cam.stop()
    owner_note(publisher, (("publisher", publisher), ("Ana", ana)), database, "before-snapshot",
               "Before the snapshot", "lifecycle_before_snapshot")
    seq, text = snapshot_and_sweep(programs, publisher, database)
    report("4. The reader stopped. The owner took %s." % text)
    return seq


def returning_member(publisher, ana, cam, database, seq):
    """Step 5a. Cam restarts behind what the relay kept, restores and converges."""
    cam.start()
    watch_rows((("Cam", cam),), database, "before-snapshot", "lifecycle_reader_restored",
               text_is("Before the snapshot"))
    held = installed(cam, "Cam", database, seq)
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam))
    owner_note(publisher, everyone, database, "after-cleanup", "After the cleanup", "lifecycle_after_cleanup")
    report("5a. The reader restarted behind the sweep, installed the owner's snapshot %d, holds the "
           "record written while it was stopped, and received the next one." % held)


def new_member(programs, root, publisher, ana, cam, eve, database, publisher_key, keys, seq):
    """Step 5b. A write member granted after the cleanup restores and publishes directly."""
    no_cloud_account(eve)
    keys["Eve"] = node_key(eve, root, "Eve")
    people(publisher, "person", "add", "Eve", "--node-key", keys["Eve"], "--contact", str(root / "Eve.contact"))
    grant_role(publisher, database, keys["Eve"], "write", GRANT)
    handoff(publisher, eve, database, "Eve", publisher_key, "from-eve", "write", keys["Eve"])
    for key, text in (("seed", "Seed"), ("before-snapshot", "Before the snapshot"),
                      ("after-cleanup", "After the cleanup")):
        watch_rows((("Eve", eve),), database, key, "lifecycle_new_member_records", text_is(text))
    held = installed(eve, "Eve", database, seq)
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam), ("Eve", eve))
    published(eve, database, "org-eve", "From the new member", None, "lifecycle_new_member_write")
    watch_rows(everyone, database, "org-eve", "lifecycle_new_member_visible",
               text_is("From the new member", keys["Eve"], keys["Eve"]))
    mine = keyed(ana, database, ["org-ana"])[0]
    published(ana, database, "org-ana", "Changed after the cleanup", mine["revision"],
              "lifecycle_writer_after_cleanup")
    watch_rows(everyone, database, "org-ana", "lifecycle_writer_after_cleanup_visible",
               text_is("Changed after the cleanup", keys["Ana"], keys["Ana"]))
    report("5b. A write member granted after the cleanup installed the owner's snapshot %d, holds the "
           "records from before it, and its direct write reached every node. The writer, who never "
           "stopped, published again." % held)
    return everyone


# Restarts in place the recipe plans. A running node restarts once when it reads behind what
# the relay kept; a start catches up with none; a join never restarts. Eve, granted after the
# sweep, never: her database waits with its store closed until the grant, and then opens on the
# owner's snapshot (lastdb #2037). Cam, stopped over the sweep, never.
PLANNED_RESTARTS = 0
# app-ci-rules-ok: Count unexpected self-restarts in each participant's log.
RESTARTING = b"lastdbd: restarting in place"


def self_restarts(nodes):
    """Step 7. How often each node restarted itself in place, from its log."""
    found = {}
    for name, node in nodes:
        path = node.daemon_log_path()
        found[name] = path.read_bytes().count(RESTARTING) if path and path.is_file() else 0
    report("7. Restarts in place: %s. The recipe planned %d; %d were not planned."
           % (json.dumps(found, sort_keys=True), PLANNED_RESTARTS, sum(found.values()) - PLANNED_RESTARTS))


PART = os.environ.get("LIFECYCLE_PART", "renewal")


def lifecycle(programs, root, publisher, ana, cam, dan, eve, database):
    started = time.monotonic()
    members = (("Ana", ana), ("Cam", cam), ("Dan", dan))
    for _person, node in members:
        no_cloud_account(node)
    publisher_key, keys = enroll(publisher, members, root)
    expected, first_ends = grant_org(programs, root, publisher, database, keys)
    for person, node, role in (("Cam", cam, "read"), ("Dan", dan, "submit"), ("Ana", ana, "write")):
        handoff(publisher, node, database, person, publisher_key, "from-%s" % person.lower(), role, keys[person])
    for person, node in members:
        watch_rows(((person, node),), database, "seed", "lifecycle_seed", text_is("Seed"))
    if PART == "renewal":
        renewed(publisher, database, expected, first_ends)
        end = remove_member(publisher, database, keys["Dan"])
        still_served(publisher, ana, cam, database, keys, first_ends)
        member_ended(publisher, ana, cam, dan, database, expected, keys, end)
        # This leg's own cleanup: the relay keeps only the newest snapshot of its database.
        _last, text = snapshot_and_sweep(programs, publisher, database)
        report("4. The renewal leg ended with %s. The life cycle took %.0fs." % (text, time.monotonic() - started))
        self_restarts((("publisher", publisher), ("Ana", ana), ("Cam", cam), ("Dan", dan)))
        return
    everyone = (("publisher", publisher), ("Ana", ana), ("Cam", cam))
    published(ana, database, "org-ana", "From the writer", None, "lifecycle_writer_first")
    watch_rows(everyone, database, "org-ana", "lifecycle_writer_first_visible",
               text_is("From the writer", keys["Ana"], keys["Ana"]))
    remaining = dict(expected)
    seq = cleanup(programs, publisher, ana, cam, database)
    returning_member(publisher, ana, cam, database, seq)
    with running(eve):
        everyone = new_member(programs, root, publisher, ana, cam, eve, database, publisher_key, keys, seq)
        remaining[keys["Eve"]] = "write"
        counts = expect_roster(publisher, database, remaining, "lifecycle_roster_final")
        _last, text = snapshot_and_sweep(programs, publisher, database, floor=seq)
        owner_note(publisher, everyone, database, "after-last-sweep", "After the last sweep",
                   "lifecycle_after_last_sweep")
    report("6. The run ended with %s. Every running member still received the next record. The org has "
           "%d members (%d read, %d submit, %d write). The life cycle took %.0fs."
           % (text, len(remaining), counts["read"], counts["submit"], counts["write"],
              time.monotonic() - started))
    self_restarts((("publisher", publisher), ("Ana", ana), ("Cam", cam), ("Dan", dan), ("Eve", eve)))


def operation(programs, root, publisher, recipient):
    database = None
    nodes = [("publisher", publisher), ("Ana", recipient)]
    try:
        if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
            install(publisher, root, revision)
        name = "ci-org-life-%s-%s" % (os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
        database = create(publisher, name)
        declare(publisher, database)
        write_owned(publisher, database, note("Seed", "seed"))
        connect(programs, publisher)
        await_empty_grants(publisher, database)
        ensure_relay(publisher, database)
        cam, dan, eve = (local_node(programs, root, home) for home in ("cam", "dan", "eve"))
    except OperationError as error:
        attach(error, nodes, database, evidence=True)
        raise
    nodes = [("publisher", publisher), ("Ana", recipient), ("Cam", cam), ("Dan", dan), ("Eve", eve)]
    with running(cam), running(dan):
        try:
            lifecycle(programs, root, publisher, recipient, cam, dan, eve, database)
        except OperationError as error:
            attach(error, nodes, database, evidence=True)
            raise


if __name__ == "__main__":
    # OwnedNode discards daemon stderr unless this name is set. The failure
    # detail reads that file from each node home.
    os.environ["PEOPLE_DIRECT_DAEMON_LOG"] = "daemon.log"
    run_operation(operation, allow_reference_relay=True)

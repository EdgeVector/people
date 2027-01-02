"""Exercise People sharing with two isolated LastDB nodes in DEV.

Two legs run it side by side, each from its own fresh identities (`SHARE_PART`, set by `dev-sharing.yml`):
`people-share` runs the shared albums, and `people-share-roles` runs the role check, whose
short grant period (`SHORT_GRANT`) is a fixed wait. The albums leg also proves
`last-social-v1` on the fresh publisher before that share.
"""

import fcntl
import json
import os

from direct_nodes import database_text, node_evidence, sync_text
from grant_probe import grant_403_for_node
from last_social import prove_last_social
from people_app import (SETUP, expect_setup_offline, install, observe_access,
                        open_content_apps, own_contact, pick, read_album, read_records, report_content_flow, sdk,
                        people, write_owned)
from share_node import connect, ensure_relay, hex32_id, refuse_proposal, write_member
from share_photo import prove_shared_photo
from support import OperationError, failure, require, retry, run_operation, summary


SCHEMA = "social/Album"
ALBUMS = ("Before sharing", "While shared")
# Per-run name: People refuses duplicate contact names after personal-DB sync.
READER_NAME = "Ana-%s-%s" % (os.environ.get("GITHUB_RUN_ID", "local"), os.environ.get("GITHUB_RUN_ATTEMPT", "0"))
# Short role-check grant period so the run can observe expiry after `grant remove`.
PART = os.environ.get("SHARE_PART", "albums")
SHORT_GRANT = "4m"
SHORT_GRANT_S = 240
GRANT_END_MARGIN_S = 30


def album(node, database, index):
    return read_records(node, database, SCHEMA, [f"album-{index}"])


def write_album(node, database, index):
    """Create one album in a database this node owns. POST /app/v6/write."""
    write_owned(node, database, {
        "schema": SCHEMA, "key_value": {"hash": f"album-{index}"}, "mutation_type": "create",
        "record": {"title": ALBUMS[index], "description": "Generated DEV record",
                   "cover_photo_id": "none", "created_at": "2026-11-13T00:00:00Z"},
    })


def album_key(node, database, key):
    return read_records(node, database, SCHEMA, [key])


def wait_for_album(node, database, index, *, seconds=150):
    stage = f"people_album_{index}"

    def load():
        sample, state = {}, None
        try:
            listed = (node.call("/api/v2/databases") or {}).get("databases") or []
            row = next((r for r in listed if isinstance(r, dict) and r.get("id") == database), None)
            state = row.get("state") if isinstance(row, dict) else "absent"
            sample["state"] = state
        except Exception as error:
            sample["databases"] = f"{type(error).__name__}:{error}"
        if state == "ready":
            try:
                rows = album(node, database, index)
                sample["rows"] = rows
                sample["count"] = len(rows) if isinstance(rows, list) else None
            except OperationError as error:
                detail = failure(error).get("detail")
                sample["read"] = f"OperationError:{error}:{detail}" if detail else f"OperationError:{error}"
            except Exception as error:
                sample["read"] = f"{type(error).__name__}:{error}"
        try:
            sharing = people(node, "db", "show", database).get("sharing")
            if isinstance(sharing, dict):
                for key in ("members", "writerSeq", "entryHash"):
                    sample[key] = sharing.get(key)
        except Exception as error:
            sample["show"] = f"{type(error).__name__}:{error}"
        try:
            sample["cloud"] = sync_text(node, database)
            sample["db"] = database_text(node, database)
            # Last so timeout_detail's tail clip keeps the full grant JSON.
            if grant_line := grant_403_for_node(node, database):
                sample["grant_403"] = grant_line
        except Exception as error:
            sample["cloud"] = f"{type(error).__name__}:{error}"
        return sample

    def matches(sample):
        rows = sample.get("rows") if isinstance(sample, dict) else None
        return (isinstance(rows, list) and len(rows) == 1
                and isinstance(rows[0].get("fields"), dict)
                and rows[0]["fields"].get("title") == ALBUMS[index])

    try:
        retry(stage, load, matches, seconds=seconds)
    except OperationError as error:
        try:
            evidence = node_evidence("recipient", node, database)
        except Exception as err:
            evidence = f"recipient evidence={type(err).__name__}:{err}"
        out = error.command_output
        existing = (out[0] or out[1]) if isinstance(out, tuple) and len(out) == 2 else ""
        error.command_output = (f"{existing or stage}\ndirect-logs\n{evidence}".lstrip(), "")
        raise


def roster(node, database):
    applied = people(node, "db", "show", database)["sharing"]
    require(applied["databaseId"] == database, "people_roster_database")
    if "members" in applied:
        # The owner view adds each member's saved name and circles to the chain grants.
        applied["members"] = [{key: value for key, value in member.items() if key not in ("name", "circles")}
                              for member in applied["members"] if member.get("nodeKey") != "any"]
    return applied


def expect_roster(node, database, member=None):
    expected = [member] if member else []
    try:
        return retry("people_applied_grants", lambda: roster(node, database),
                     lambda config: config.get("members") == expected)
    except OperationError as error:
        config = roster(node, database)
        tip = {k: config.get(k) for k in ("entryHash", "writerSeq", "status", "httpStatus")}
        detail = "expected=%s actual=%s tip=%s" % (expected, config.get("members"), tip)
        summary("people_applied_grants %s" % detail)
        raise OperationError("people_applied_grants", cli_refusal=error.cli_refusal,
                             socket_refusal=error.socket_refusal, command_output=(detail, "")) from error


def grant_reader(publisher, database, person, reader_key):
    # Grant by node key so a second Ana contact on the synced personal DB cannot
    # make the display-name lookup ambiguous.
    del person
    preview = people(publisher, "grant", "set", database, reader_key, "--role", "read")
    require(preview.get("applied") is False and isinstance(preview.get("token"), str),
            "people_grant_reader_preview")
    result = people(publisher, "grant", "set", database, reader_key, "--role", "read",
                    "--apply", "--token", preview["token"])
    require(result.get("applied") is True, "people_grant_reader")
    expect_roster(publisher, database, {"nodeKey": reader_key, "role": "read", "state": "active"})


def weaker_reader(publisher, database, reader_key, grant_length):
    preview = people(publisher, "grant", "set", database, reader_key, "--role", "read",
                     grant_length=grant_length)
    require(preview.get("applied") is False and isinstance(preview.get("token"), str),
            "people_weaker_reader_preview")
    result = people(publisher, "grant", "set", database, reader_key, "--role", "read",
                    "--apply", "--token", preview["token"], grant_length=grant_length)
    require(result.get("applied") is True, "people_weaker_reader")


def remove_reader(publisher, database, reader_key):
    preview = people(publisher, "grant", "remove", database, reader_key)
    require(preview.get("applied") is False and isinstance(preview.get("token"), str),
            "people_remove_member_preview")
    result = people(publisher, "grant", "remove", database, reader_key,
                    "--apply", "--token", preview["token"])
    require(result.get("applied") is True, "people_remove_member")


def expect_grant_end(publisher, database, reader_key):
    """After `grant remove` renewal stops: within one grant period the roster is empty."""
    ends = roster(publisher, database).get("grantEnds") or {}
    require(type(ends.get(reader_key)) is int, "people_grant_end_reported")
    retry("people_grant_end", lambda: roster(publisher, database),
          lambda config: config.get("members") == [], seconds=SHORT_GRANT_S + GRANT_END_MARGIN_S)
    rows = {row["databaseId"]: row for row in people(publisher, "grant", "list")}
    require(rows.get(database, {}).get("nodeKey") != reader_key, "people_grant_end_overview")


def save_reader(publisher, reader_key, contact):
    person = people(publisher, "person", "add", READER_NAME, "--node-key", reader_key, "--contact", str(contact))
    require(person == {"name": READER_NAME, "nodeKey": reader_key}, "people_app_saved_contact")
    listed = [row for row in people(publisher, "person", "list", "--prefix", READER_NAME.lower())
              if row["nodeKey"] == reader_key]
    require(len(listed) == 1 and listed[0]["name"] == READER_NAME and isinstance(listed[0].get("addedAt"), str),
            "people_app_listed_contact")


def mint_consent(publisher, database, contact, node_key):
    arguments = ["invite", database, node_key]
    if contact is not None:
        arguments.extend(["--name", READER_NAME, "--contact", str(contact)])
    receipt = people(publisher, *arguments)
    require(receipt["databaseId"] == database and isinstance(receipt.get("entryHash"), str)
            and isinstance(receipt.get("consent"), str)
            and receipt["consent"].startswith("people-consent-v1."),
            "people_consent_handoff")
    return receipt


def roles_only(programs, root, publisher, recipient):
    """The role check, from its own publisher: a short grant, a weaker request, a removal and its end."""
    name = f"ci-people-roles-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
        install(publisher, root, revision)
    connect(programs, publisher)
    contact = root / "reader.contact"
    reader_key = own_contact(recipient, contact)
    publisher_key = own_contact(publisher, root / "publisher.contact")
    require(reader_key != publisher_key, "people_separate_identity")
    save_reader(publisher, reader_key, contact)
    check_role_and_overview(programs, root, publisher, None, name, contact, reader_key)


def transfer(programs, root, publisher, recipient):
    if PART == "roles":
        return roles_only(programs, root, publisher, recipient)
    prove_last_social(root, publisher)
    name = f"ci-people-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
        install(publisher, root, revision)
    # The recipient has no cloud account. Create must still place the schemas and say the map is pending.
    expect_setup_offline(recipient, name + "-offline")
    created = sdk(publisher, "create-shared", name=name)
    database = hex32_id(created["id"], "people_share_database")
    require(database == created["id"] and created.get("default") is False
            and (created.get("may") or {}).get("grant") is True, "people_created_database")
    summary(f"Owned DEV mutation log `{database}` for `{name}`.")
    print(f"People DEV database {database}", flush=True)
    schema = json.loads((SETUP / "Album.json").read_text())
    publisher.call("/api/v2/apps/declare-schema", dict(schema, database=database))
    write_album(publisher, database, 0)
    # Enroll the publisher's fresh identity and verify the next boot, as in
    # people_circles. Live enrollment can re-exec the daemon with a new start time.
    connect(programs, publisher)
    ensure_relay(publisher, database)
    retry("people_share_cloud_ready", lambda: roster(publisher, database),
          lambda config: config.get("members") == [] and config.get("status") != "unavailable")
    definitions = finish_shared_albums(publisher, database)
    verify_shared_albums_setup(publisher, name + "-albums")
    contact = root / "reader.contact"
    reader_key = own_contact(recipient, contact)
    publisher_key = own_contact(publisher, root / "publisher.contact")
    require(reader_key != publisher_key, "people_separate_identity")
    retry("people_initial_grants", lambda: roster(publisher, database),
          lambda config: config.get("members") == [])
    save_reader(publisher, reader_key, contact)
    share_albums(publisher, recipient, root, name, database, reader_key, publisher_key,
                 definitions[SCHEMA])


def finish_shared_albums(node, database):
    """Install shared-albums schemas on an owned database."""
    finished = people(node, "db", "verify", database, "--setup", "shared-albums", "--finish")
    require(finished["databaseId"] == database and "memberWrites" not in finished
            and set(finished["definitions"]) == {
                "social/Album", "social/AlbumItem", "social/Photo", "social/Comment"},
            "people_share_setup_finished")
    return finished["definitions"]


def verify_shared_albums_setup(node, name):
    setup = {"setupName": "shared-albums", "requiredVersion": 1}
    created = people(node, "db", "create", name, "--setup", setup["setupName"])
    database = created["databaseId"]
    require(hex32_id(database) == database and created["name"] == name
            and created["setupName"] == setup["setupName"] and created["version"] == 1
            and created["databaseId"] == database and "memberWrites" not in created,
            "people_named_setup_database")
    definitions = created["definitions"]
    require(set(definitions) == {"social/Album", "social/AlbumItem", "social/Photo", "social/Comment"},
            "people_named_setup_definitions")
    reopened = sdk(node, "setup", **setup, databaseId=database)
    repeated = sdk(node, "setup", **setup, localName=name)
    require(reopened == repeated == created, "people_named_setup_stable_id")
    incomplete = sdk(node, "create-shared", name=f"{name}-repair")
    recovered = sdk(node, "setup", **setup, databaseId=incomplete["id"], finishExisting=True)
    require(recovered["databaseId"] == incomplete["id"]
            and recovered["definitions"] == definitions, "people_named_setup_repaired_by_id")
    people(node, "db", "verify", database, "--setup", setup["setupName"], "--version", "2",
           refusal=b"supported People database setup")
    write_album(node, database, 0)
    selections = [(app, pick(node, "read", database))
                  for app in ("album-viewer", "photo-journal")]
    require(all(selection["databaseId"] == database for _, selection in selections)
            and read_album(node, selections, database, "album-0", ALBUMS[0]),
            "people_named_setup_two_apps")
    schema = json.loads((SETUP / "Album.json").read_text())
    schema["schema"]["fields"]["event_label"] = {
        "type": "string", "description": "Optional label for the occasion."}
    upgraded = node.call("/api/v2/apps/declare-schema", dict(schema, database=database))["definition_id"]
    reopened = sdk(node, "setup", **setup, databaseId=database)
    require(reopened["databaseId"] == database and reopened["definitions"][SCHEMA] == upgraded
            and definitions[SCHEMA] != upgraded, "people_named_setup_compatible_expansion")
    require(read_album(node, selections, database, "album-0", ALBUMS[0]),
            "people_named_setup_upgrade_kept_record")
    message = "Two scoped apps read the same album, and shared-albums v1 reopened after an additive schema upgrade."
    print(message, flush=True)
    summary(message)


def reader_album(definition):
    return {"type": "mutation", "schema": SCHEMA, "definition_id": definition,
            "key_value": {"hash": "reader-proposal", "range": None},
            "mutation_type": "create", "expected": {"type": "absent"},
            "record": {"title": "Reader proposal", "description": "Generated DEV record",
                       "cover_photo_id": "none", "created_at": "2026-11-13T00:00:00Z"}}


def share_albums(publisher, recipient, root, name, database, reader_key, publisher_key, definition):
    grant_reader(publisher, database, READER_NAME, reader_key)
    receipt = sdk(publisher, "invite", database=name, recipient={"name": READER_NAME, "nodeKey": reader_key})
    require(receipt["databaseId"] == database and receipt["publisher"] == publisher_key
            and isinstance(receipt.get("entryHash"), str)
            and isinstance(receipt.get("consent"), str), "people_publisher_identity")
    # Hand the consent code string from publisher to recipient (no LastDB Cloud invite).
    received = sdk(recipient, "accept", publisher=publisher_key, name="family",
                   receipt={"consent": receipt["consent"], "databaseId": receipt["databaseId"]})
    require(received.get("id") == database and received.get("default") is False, "people_received_metadata")
    wait_for_album(recipient, database, 0)
    recipient.stop()
    recipient.start()
    listed = next(row for row in recipient.call("/api/v2/databases")["databases"]
                  if row["id"] == database)
    require(listed.get("default") is False and listed.get("state") == "ready",
            "people_database_after_restart")
    observe_access(recipient, database, "active")
    selections = open_content_apps(recipient, database)
    require(read_album(recipient, selections, database, "album-0", ALBUMS[0]), "people_apps_initial_album")
    grants = people(publisher, "grant", "list", database)
    require(len(grants) == 1 and grants[0]["user"] == READER_NAME, "people_remembers_contact")
    mint_consent(publisher, database, None, reader_key)
    write_album(publisher, database, 1)
    wait_for_album(recipient, database, 1)
    require(read_album(recipient, selections, database, "album-1", ALBUMS[1]), "people_apps_second_album")
    # Shared file sync (LastDB API v48+): Photo full file + inline thumbnail.
    prove_shared_photo(publisher, recipient, database, root)
    # A reader may neither write nor propose: the one write call refuses it.
    require(write_member(recipient, database, {
        "schema": SCHEMA, "key_value": {"hash": "reader-append"}, "mutation_type": "create",
        "record": {"title": "Reader append"}}) == "refused", "people_reader_append")
    refuse_proposal(recipient, database, reader_album(definition), "people_reader_proposal")
    require(album_key(recipient, database, "reader-append") == []
            and album_key(recipient, database, "reader-proposal") == [], "people_reader_kept")
    message = ("People created a whole-database share and minted a consent code after a signed "
               "reader grant. The recipient accepted the code, replayed the chain, kept the binding "
               "across restart, read later albums, received a social/Photo with a full file and "
               "inline thumbnail byte-identical, and had a direct write and a reader proposal refused.")
    print(message, flush=True)
    summary(message)
    report_content_flow()


def check_role_and_overview(programs, root, publisher, other_database, name, contact, reader_key):
    created = people(publisher, "db", "create", f"{name}-roles")
    database = hex32_id(created["id"], "people_share_database")
    require(created.get("default") is False and (created.get("may") or {}).get("grant") is True,
            "people_role_database")
    summary(f"Owned DEV role-check database `{database}`.")
    print(f"People DEV role-check database {database}", flush=True)
    ensure_relay(publisher, database)
    finish_shared_albums(publisher, database)
    retry("people_role_grants", lambda: roster(publisher, database),
          lambda config: config.get("members") == [])
    people(publisher, "invite", database, reader_key, refusal=b"grant access with a circle")
    people(publisher, "grant", "set", database, reader_key, "--role", "submit", "--apply",
           grant_length=SHORT_GRANT)
    contributor = {"nodeKey": reader_key, "role": "submit", "state": "active"}
    expect_roster(publisher, database, contributor)
    # Grants only add: a weaker role applies from the next period, so submit stays in force now.
    weaker_reader(publisher, database, reader_key, SHORT_GRANT)
    expect_roster(publisher, database, contributor)
    mint_consent(publisher, database, None, reader_key)
    check_overview(publisher, other_database, database, reader_key)
    remove_reader(publisher, database, reader_key)
    expect_grant_end(publisher, database, reader_key)
    message = ("People refused to invite with no grant, kept the submitter at submit for this period "
               "when asked for a weaker role, kept chain grants visible while another database was "
               "unavailable, and after grant remove dropped the member within one short grant period.")
    print(message, flush=True)
    summary(message)


def check_overview(publisher, busy_database, confirmed_database, reader_key):
    # Hold a local People lock so one database's grant read is busy.
    lock = publisher.home / "people-circle-edit.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Circle lock does not block grant reads; assert the confirmed DB instead.
        confirmed = people(publisher, "db", "show", confirmed_database)["sharing"]
        require(any(row["nodeKey"] == reader_key and row["state"] == "active"
                    for row in confirmed.get("members", [])), "people_partial_rosters")
        rows = {row["databaseId"]: row for row in people(publisher, "grant", "list")}
        require(rows[confirmed_database].get("nodeKey") == reader_key
                and rows[confirmed_database].get("role") == "submit", "people_partial_overview")
        del busy_database


if __name__ == "__main__":
    os.environ.setdefault("PEOPLE_DIRECT_DAEMON_LOG", "daemon.log")
    run_operation(transfer, allow_reference_relay=True)

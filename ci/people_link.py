"""Prove Deliver (grant#any read) through People CLI grant set/remove.

People creates the database. The owner grants public read with
`people grant set DB any --role read`, mints a consent code (no LastDB Cloud
share_link), and the reader accepts by pasting it. Then
`people grant remove DB any` stops renewal and reports the grant end.
No snapshots. No real-time wait for expiry.
"""

import os
import time

from people_app import install, own_contact, people, write_owned
from share_node import (
    await_empty_grants, connect, declare, ensure_relay, hex32_id, keyed,
    no_cloud_account, note, proposal, refuse_proposal, report, until, write_member,
)
from support import require, run_operation


BEFORE = "Before public read"
AFTER = "After public read"


def create(publisher, name):
    created = people(publisher, "db", "create", name)
    database = hex32_id(created["id"], "link_database")
    require(created.get("default") is False and (created.get("may") or {}).get("grant") is True,
            "link_database_may_grant")
    report("Owned DEV database %s for Deliver %s." % (database, name))
    return database


def wait_notes(node, database, pairs, stage):
    keys = [key for key, _text in pairs]

    def done(rows):
        return all(row and row["fields"].get("text") == text for row, (_key, text) in zip(rows, pairs))

    until(stage, lambda: keyed(node, database, keys), done)


def prove_reader(reader, database, definition):
    wait_notes(reader, database, (("before", BEFORE), ("after", AFTER)), "link_reader_records")
    report("Reader accepted grant#any via a People consent code and replayed the signed log from birth.")
    # A /app/v6/write by a member that may neither write nor propose is refused.
    require(write_member(reader, database, note("Reader write", "reader-write")) == "refused", "link_reader_write")
    require(keyed(reader, database, ["reader-write"])[0] is None, "link_reader_write_kept")
    refuse_proposal(reader, database, proposal(definition, "reader-proposal", "Reader proposal"),
                    "link_reader_proposal")
    require(keyed(reader, database, ["reader-proposal"])[0] is None, "link_reader_proposal_kept")
    report("The reader's writes were refused by the one write call.")


def grant_any(publisher, database, contact):
    """`people grant set DB any --role read`: public read. Only role read is allowed."""
    people(publisher, "grant", "set", database, "any", "--role", "submit",
           refusal=b"public read (any) allows only --role read")
    saved = people(publisher, "person", "add", "any", "--node-key", contact["nodeKey"],
                   "--contact", contact["path"])
    require(saved.get("name") == "any", "link_any_contact_named")
    people(publisher, "grant", "set", database, "any", "--role", "read",
           refusal=b"a saved contact is named any")
    removed = people(publisher, "person", "remove", contact["nodeKey"])
    require(removed.get("removed") is True, "link_any_contact_removed")
    preview = people(publisher, "grant", "set", database, "any", "--role", "read")
    require(preview.get("applied") is False and isinstance(preview.get("token"), str)
            and preview.get("change", {}).get("nodeKey") == "any", "link_any_grant_preview")
    first = people(publisher, "grant", "set", database, "any", "--role", "read",
                   "--apply", "--token", preview["token"])
    require(first.get("applied") is True, "link_any_grant_apply")
    # Idempotent: a second set while renewing leaves access the same.
    again = people(publisher, "grant", "set", database, "any", "--role", "read")
    require(again.get("applied") is False and again.get("databases", [{}])[0].get("changes") == [],
            "link_any_grant_idempotent_preview")
    second = people(publisher, "grant", "set", database, "any", "--role", "read",
                    "--apply", "--token", again["token"])
    require(second.get("applied") is True, "link_any_grant_idempotent_apply")
    shown = people(publisher, "db", "show", database)["sharing"]
    require(shown.get("any") == "read"
            and any(row.get("nodeKey") == "any" and row.get("role") == "read"
                    for row in shown.get("members") or []), "link_any_roster")
    report("Granted public read with `people grant set %s any --role read` (idempotent)." % database)


def remove_any(publisher, database):
    """`people grant remove DB any`: renewal stops; print the observed grant end."""
    preview = people(publisher, "grant", "remove", database, "any")
    require(preview.get("applied") is False and isinstance(preview.get("token"), str)
            and type(preview.get("untilMs")) is int, "link_any_remove_preview")
    result = people(publisher, "grant", "remove", database, "any",
                    "--apply", "--token", preview["token"])
    at = int(time.time() * 1000)
    require(result.get("applied") is True and type(result.get("untilMs")) is int
            and type(result.get("renewUntilMs")) is int and result["renewUntilMs"] <= at,
            "link_any_remove_apply")
    view = people(publisher, "db", "show", database)["sharing"]
    end = (view.get("grantEnds") or {}).get("any")
    renew_until = (view.get("renewUntil") or {}).get("any")
    # The fold keeps public read until the grant end; renewal is already stopped.
    if type(end) is int:
        require(end == result["untilMs"], "link_any_end_matches")
    if type(renew_until) is int:
        require(renew_until <= at, "link_any_renewal_stopped")
    report("Stopped renewing public read; grant ends at %s (renewal stopped)." % result["untilMs"])
    return result["untilMs"]


def operation(programs, root, publisher, recipient):
    if revision := os.environ.get("PEOPLE_INSTALL_REVISION"):
        install(publisher, root, revision)
    name = "ci-link-%s-%s" % (os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])
    database = create(publisher, name)
    definition = declare(publisher, database)
    write_owned(publisher, database, note(BEFORE, "before"))
    connect(programs, publisher)
    await_empty_grants(publisher, database)
    ensure_relay(publisher, database)
    reader_contact = root / "reader.contact"
    grant_any(publisher, database, {"nodeKey": own_contact(recipient, reader_contact),
                                   "path": str(reader_contact)})
    write_owned(publisher, database, note(AFTER, "after"))
    no_cloud_account(recipient)
    publisher_key = own_contact(publisher, root / "publisher.contact")
    receipt = people(publisher, "invite", database, "--open")
    require(receipt["databaseId"] == database and receipt["publisher"] == publisher_key
            and isinstance(receipt.get("consent"), str)
            and receipt["consent"].startswith("people-consent-v1."), "link_consent")
    accepted = people(recipient, "db", "accept", "--publisher", publisher_key, "--name", "open",
                      stdin=receipt["consent"])
    require(accepted.get("id") == database, "link_accept_database")
    prove_reader(recipient, database, definition)
    remove_any(publisher, database)


if __name__ == "__main__":
    run_operation(operation, allow_reference_relay=True)

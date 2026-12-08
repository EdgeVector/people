"""Use the installed app to upgrade already-attached read-only databases."""
import uuid

from invitation_wait import ready
from people_app import people, sdk, write_owned
from share_node import declare, note
from support import require


def held(recipient, database):
    row = next((row for row in sdk(recipient, "list-databases") if row["id"] == database), None)
    require(row is not None and row.get("state") == "ready", "people_existing_database_ready")
    return row.get("may") or {}


def join(publisher, recipient, database, role, workers):
    owner_id = str(uuid.uuid4())
    created = sdk(publisher, "create-invite", database=database,
                  options={"requestId": owner_id, "appId": "dev-notes", "role": role})
    request = sdk(recipient, "join-invite", invitation=created["invitation"],
                  options={"requestId": str(uuid.uuid4()), "appId": "dev-notes"})
    result = ready(recipient, request["operationId"], publisher=publisher,
                   publisher_operation=owner_id, workers=workers)
    require(result["databaseId"] == database and result["role"] == role,
            "people_existing_invitation_identity")


def prove_existing_read_upgrades(publisher, recipient, workers, await_text):
    for role in ("submit", "write"):
        print("People invitation stage: existing_read_to_" + role, flush=True)
        database = people(publisher, "db", "create", "ci-invite-upgrade-" + role)["id"]
        declare(publisher, database)
        write_owned(publisher, database, note("Read before upgrade", "publisher-note"))
        join(publisher, recipient, database, "read", workers)
        await_text(recipient, database, "publisher-note", "Read before upgrade")
        before = held(recipient, database)
        require(before.get("read") is True and before.get("write") is False
                and before.get("propose") is False, "people_existing_attachment_is_read_only")
        item = {"database": database, "schema": "dev-notes/Note", "op": "create",
                "key": {"hash": "member-upgrade"}, "record": {"text": "Upgraded " + role}}
        require(sdk(recipient, "write", item=item).get("refused") == "permission_denied",
                "people_existing_reader_write_refused")
        join(publisher, recipient, database, role, workers)
        after = held(recipient, database)
        require(after.get("read") is True and
                (after.get("propose") is True if role == "submit" else after.get("write") is True),
                "people_existing_upgrade_effective_before_ready")
        require(sdk(recipient, "write", item=item).get("status") ==
                ("pending" if role == "submit" else "applied"), "people_existing_upgrade_usable")
        await_text(publisher, database, "member-upgrade", "Upgraded " + role)
        await_text(recipient, database, "member-upgrade", "Upgraded " + role)
        if role == "write":
            # An additional weaker invitation preserves ordinary stronger grants.
            join(publisher, recipient, database, "submit", workers)
            stronger = held(recipient, database)
            require(stronger.get("write") is True and stronger.get("propose") is False,
                    "people_existing_stronger_write_grant_preserved")

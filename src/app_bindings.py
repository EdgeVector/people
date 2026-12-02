"""People's saved app destinations, keyed by organization name and app ID."""

import re
import subprocess

from lastdb import LastDBError, PeopleError


SCHEMA = "people/DatabaseApp"
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
DATABASE_ID = re.compile(r"[0-9a-f]{64}\Z")


def key(org, app):
    if not LABEL.fullmatch(org) or not LABEL.fullmatch(app):
        raise PeopleError("use a short organization name and installed app ID")
    return {"hash": org, "range": app}


def save(node, database, org, app, command):
    address = key(org, app)
    if not LABEL.fullmatch(command):
        raise PeopleError("use a valid installed command name")
    database_id = database["id"]
    fields = {"database_id": database_id, "command": command}
    previous = node.read_keys(SCHEMA, [address])[0]
    if previous and previous["fields"] != fields:
        raise PeopleError(f"{org} already has a different binding for {app}")

    prepare = node.argv("--db", database_id, "app", "prepare", app, "--command", command)
    result = subprocess.run(prepare, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise PeopleError(result.stderr.strip() or f"could not prepare {app} on {org}")
    if not previous:
        try:
            node.write_record(SCHEMA, address, fields, None)
        except LastDBError as error:
            current = node.read_keys(SCHEMA, [address])[0] if error.status == 409 else None
            if not current or current["fields"] != fields:
                raise
    return describe(org, app, fields)


def resolve(node, org, app):
    record = node.read_keys(SCHEMA, [key(org, app)])[0]
    if record is None:
        raise PeopleError(f"{org} has no binding for {app}; use people db attach-app")
    fields = record["fields"]
    database, command = fields.get("database_id"), fields.get("command")
    if not (isinstance(database, str) and DATABASE_ID.fullmatch(database)
            and isinstance(command, str) and LABEL.fullmatch(command)):
        raise PeopleError(f"the saved binding for {org} and {app} is invalid")
    return describe(org, app, fields)


def describe(org, app, fields):
    return {"org": org, "appId": app, "databaseId": fields["database_id"], "command": fields["command"]}

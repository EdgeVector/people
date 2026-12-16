"""Set up databases from the versioned schemas shipped with People."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import secrets

from lastdb import LastDBError, PeopleError
from sharing import may


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "people/DatabaseSetup"
LABEL = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
DEFINITION_ID = re.compile(r"[0-9a-f]{64}\Z")
CONTRACT_FIELDS = ("descriptive_name", "purpose_statement")
# A setup record whose database_id starts with this holds the create's retry
# key: the create did not return an id yet.
PENDING = "pending-key:"
# shared-albums keeps its own files. last-social-v1 references those four and
# adds Post, Reaction and Member. The retry key is "{name}:{version}:{local}".
HEARTH = (
    ("setups/shared-albums-v1", "Album"),
    ("setups/shared-albums-v1", "AlbumItem"),
    ("setups/shared-albums-v1", "Photo"),
    ("setups/shared-albums-v1", "Comment"),
)
SETUPS = {
    "shared-albums": (1, HEARTH),
    "last-social-v1": (1, HEARTH + (
        ("setups/last-social-v1", "Post"),
        ("setups/last-social-v1", "Reaction"),
        ("setups/last-social-v1", "Member"),
    )),
}


class Setups:
    def __init__(self, node, sharing):
        self.node = node
        self.sharing = sharing

    def open(self, args):
        setup = args["setupName"]
        spec = SETUPS.get(setup) if isinstance(setup, str) else None
        version = args.get("requiredVersion", spec[0] if spec else None)
        if spec is None or type(version) is not int or version != spec[0]:
            raise PeopleError("choose a supported People database setup and version")
        selectors = set(args) & {"databaseId", "localName"}
        if len(selectors) != 1:
            raise PeopleError("choose one database ID or one new local name")
        selector = selectors.pop()
        value = args[selector]
        if not isinstance(value, str) or not LABEL.fullmatch(value):
            raise PeopleError("enter a valid database ID or local name")
        finish = args.get("finishExisting") is True
        if finish and selector != "databaseId":
            raise PeopleError("select an owned database by ID to finish setup")
        definitions = load_definitions(spec[1])
        if selector == "databaseId":
            database = self.database(value)
            if finish:
                if not may(database, "grant") or not database.get("name"):
                    raise PeopleError("select a named database you own to finish setup")
                database, verified = self.provision(
                    setup, version, database["name"], definitions, existing=database)
            else:
                verified = self.verify(setup, value, definitions)
        else:
            database, verified = self.provision(setup, version, value, definitions)
        return {"databaseId": database["id"], "name": database.get("name"),
                "setupName": setup, "version": version, "definitions": verified}

    def database(self, database_id):
        row = next((row for row in self.sharing.databases() if row["id"] == database_id), None)
        if row is None or row.get("default") or row.get("state") != "ready":
            raise PeopleError("select a ready whole-database share by ID")
        return row

    def provision(self, setup, version, name, definitions, *, existing=None):
        # Save a retry key before the create request so a lost reply is retryable.
        key = f"{setup}:{version}:{name}"
        saved = self.node.get_record(SCHEMA, key)
        if saved is None:
            saved = self.reserve(name, key, existing)
        stored = saved["fields"]["database_id"]
        pending = stored.startswith(PENDING)
        if existing and not pending and existing["id"] != stored:
            raise PeopleError("this setup is already bound to a different database")
        if not pending and (existing or saved["fields"]["ready"]):
            database = existing or self.database(stored)
        else:
            database = self.created(name, stored)
        if (existing and database["id"] != existing["id"]) or not may(database, "grant"):
            raise PeopleError("this setup belongs to an owned database")
        database_id = database["id"]
        if database_id != stored:
            saved = self.bind(key, saved, database_id)
        if saved["fields"]["ready"]:
            return database, self.verify(setup, database_id, definitions)
        installed = self.verify(setup, database_id, definitions, allow_missing=True)
        missing = [request for schema, request in definitions.items() if schema not in installed]
        if missing:
            with ThreadPoolExecutor(max_workers=len(missing)) as pool:
                list(pool.map(lambda request: self.install(database_id, request), missing))
        verified = self.verify(setup, database_id, definitions)
        self.save(key, saved, {"database_id": database_id, "ready": True})
        return database, verified

    def created(self, name, stored):
        """Create the database with the saved retry key. LastDB derives the
        database from the key, so a retry returns the same database. An older
        LastDB used the key as the id; read the id from the reply either way.

        A record saved by an older People holds a bare id that was also the
        key: it is the database when one has that id, else the key to create with.
        """
        if stored.startswith(PENDING):
            retry_key = stored[len(PENDING):]
        else:
            row = next((row for row in self.sharing.databases() if row["id"] == stored), None)
            if row is not None:
                return row
            retry_key = stored
        return self.sharing.create(name, request_id=retry_key)

    def bind(self, key, saved, database_id):
        """Save the id LastDB returned before installing schemas into it."""
        return self.save(key, saved, {"database_id": database_id, "ready": False})

    def save(self, key, saved, fields):
        """Write the setup record. A concurrent setup that saved the same id,
        at least as far along, is the same outcome."""
        try:
            written = self.node.write_record(SCHEMA, key, fields, saved)
        except LastDBError as error:
            current = (self.node.get_record(SCHEMA, key) or {}) if error.status == 409 else {}
            found = current.get("fields") or {}
            same = found.get("database_id") == fields["database_id"]
            if not same or bool(found.get("ready")) < fields["ready"]:
                raise
            return current
        return {"fields": fields, "revision": written["revision"]}

    def reserve(self, name, key, existing):
        if existing is None:
            if any(row.get("name") == name for row in self.sharing.databases()):
                raise PeopleError("that name is already in use; select the owned database by ID to finish setup")
        # A new setup saves a random retry key (64 lowercase hex, which an older
        # LastDB also requires) and the id once the create returns it.
        fields = {"database_id": existing["id"] if existing else PENDING + secrets.token_bytes(32).hex(),
                  "ready": False}
        try:
            written = self.node.write_record(SCHEMA, key, fields, None)
        except LastDBError as error:
            if error.status != 409:
                raise
            saved = self.node.get_record(SCHEMA, key)
            if not saved:
                raise
            return saved
        return {"fields": fields, "revision": written["revision"]}

    def install(self, database_id, request):
        try:
            self.node.databases("declare_schema", **declaration(database_id, request))
        except LastDBError as error:
            if error.status != 409:
                raise
            # A concurrent install can win. The full catalog check verifies
            # what actually exists before declaring this setup ready.

    def verify(self, setup, database_id, definitions, *, allow_missing=False):
        listed = self.node.databases(
            "schemas", database=database_id, include_full=True, include_definition_ids=True)
        rows = {row["name"]: row for row in listed["schemas"]}
        verified = {}
        for name, request in definitions.items():
            row = rows.get(name)
            if row is None and allow_missing:
                continue
            if not matches(row, request):
                raise PeopleError(mismatch(setup, name))
            verified[name] = row["definition_id"]
        return verified


def load_definitions(files):
    definitions = {}
    for folder, stem in files:
        request = json.loads((ROOT / folder / f"{stem}.json").read_text())
        definitions[request["schema"]["name"]] = request
    return definitions


def mismatch(setup, name):
    if setup == "shared-albums":
        return f"{name} does not match the shared-albums version 1 setup"
    return f"{name} does not match the {setup} version 1 setup"


def declaration(database_id, request):
    """The declare_schema body. Both sockets send the catalog app_id.

    The catalog name is the stored name, such as social/Album. Access comes
    from the signed chain grant role, not a database-wide write map.
    """
    body = {"database": database_id, "app_id": request["app_id"], "schema": request["schema"]}
    if "retention" in request:
        body["retention"] = request["retention"]
    return body


def matches(row, request):
    if not row or row.get("state") != "available" or row.get("owner_app_id") != request["app_id"]:
        return False
    definition = row.get("definition_id")
    expected = request["schema"]
    keys = row.get("record_keys") or {}
    required_fields = set(expected["fields"])
    return (isinstance(definition, str) and bool(DEFINITION_ID.fullmatch(definition))
            and row.get("file_required", False) == expected.get("file_required", False)
            and required_fields.issubset(row.get("fields") or [])
            and keys.get("primary") == expected["record_keys"]["primary"]
            and 'alternates' not in keys
            and all(row.get(field) == expected[field] for field in CONTRACT_FIELDS)
            and all((row.get(kind) or {}).get(field) == expected["fields"][field][member]
                    for kind, member in (("field_types", "type"), ("field_descriptions", "description"))
                    for field in required_fields))

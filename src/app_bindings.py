"""People's saved app destinations, keyed by organization name and app ID."""

import json
import os
from pathlib import Path
import re

from lastdb import LastDBError, PeopleError


SCHEMA = "people/DatabaseApp"
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
DATABASE_ID = re.compile(r"[0-9a-f]{64}\Z")


def key(org, app):
    if not LABEL.fullmatch(org) or not LABEL.fullmatch(app):
        raise PeopleError("use a short organization name and installed app ID")
    return {"hash": org, "range": app}


def apps_root_dir():
    configured = os.environ.get("LASTDB_APPS_ROOT")
    if configured:
        return Path(configured)
    home = os.environ.get("HOME")
    if not home:
        raise PeopleError("HOME is required for managed apps")
    return Path(home) / ".local" / "share" / "lastdb-apps"


def read_json_dict(path, message):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise PeopleError(message) from error
    if not isinstance(data, dict):
        raise PeopleError(message)
    return data


def load_installed_app(app, command):
    current = apps_root_dir() / app / "current"
    receipt = read_json_dict(current / "lastdb-app-install.json", f"app '{app}' is not installed")
    if type(receipt.get("version")) is not int or receipt["version"] != 1:
        raise PeopleError(f"app '{app}' has an unsupported install receipt")
    if receipt.get("inactive") is not False:
        raise PeopleError(f"app '{app}' is inactive and cannot prepare database schemas")
    source_dir = current / "source"
    manifest = read_json_dict(source_dir / "lastdb-app.json", f"app '{app}' has an invalid manifest")
    if (manifest.get("app_id") != app or receipt.get("app_id") != app
            or not isinstance(manifest.get("version"), str)
            or receipt.get("app_version") != manifest["version"]):
        raise PeopleError(f"app '{app}' has an invalid manifest")
    links = (manifest.get("install") or {}).get("links") or []
    matched = isinstance(links, list) and any(
        isinstance(link, dict)
        and link.get("command") == command
        and isinstance(link.get("source"), str)
        and link["source"]
        and (source_dir / link["source"]).exists()
        for link in links
    )
    if not matched:
        raise PeopleError(f"app '{app}' has no command '{command}'")
    access = (receipt.get("listing") or {}).get("access")
    if not isinstance(access, dict):
        raise PeopleError(f"app '{app}' declares no LastDB access")
    return access, manifest


def collect_wanted_schemas(access):
    wanted = {}
    for side_name in ("read", "write"):
        side = access.get(side_name)
        if isinstance(side, dict):
            for name, signed_id in side.items():
                if not isinstance(name, str) or not name or not isinstance(signed_id, str) or not signed_id:
                    raise PeopleError(f"invalid schema grant entry for {name!r}")
                previous_id = wanted.get(name)
                if previous_id is not None and previous_id != signed_id:
                    raise PeopleError(f"schema '{name}' is signed to two definition ids")
                wanted[name] = signed_id
        elif isinstance(side, list):
            for name in side:
                if not isinstance(name, str) or not name:
                    raise PeopleError(f"invalid schema grant entry for {name!r}")
                wanted.setdefault(name, None)
    wide = access.get("read") == "*" or access.get("write") == "*"
    return wanted, wide


def manifest_schema_catalog(app, manifest):
    schemas = manifest.get("schemas")
    if not isinstance(schemas, list):
        raise PeopleError(f"app '{app}' manifest schemas must be a list")
    catalog = {}
    for entry in schemas:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
            raise PeopleError(f"app '{app}' has an invalid schema in its manifest")
        raw_name = entry["name"].strip()
        if "/" in raw_name:
            ns, local = raw_name.split("/", 1)
            full_name = raw_name if ns and local else f"{app}/{raw_name}"
        else:
            full_name = f"{app}/{raw_name}"
        if full_name in catalog:
            raise PeopleError(f"app '{app}' lists '{full_name}' more than once")
        catalog[full_name] = entry
    return catalog


def declare_manifest_schema(node, database_id, full_name, raw_entry):
    # A manifest schema is a contract DatabasesSchema, sent as it is.
    ns = full_name.split("/", 1)[0]
    node.databases(
        "declare_schema",
        database=database_id,
        app_id=ns,
        schema=dict(raw_entry),
        intent="catalog_sync",
    )


def prepare_installed_schemas(node, database_id, app, command):
    access, manifest = load_installed_app(app, command)
    wanted, wide = collect_wanted_schemas(access)
    if not wanted and not wide:
        return
    catalog = manifest_schema_catalog(app, manifest)
    # Prepare schemas through the databases app operation so sandboxed `people`
    # does not invoke `lastdb app prepare` against the denied owner socket.
    reply = node.databases("schemas", database=database_id, include_definition_ids=True, include_full=True)
    held = {
        row["name"]: row.get("definition_id")
        for row in reply["schemas"]
        if isinstance(row, dict) and isinstance(row.get("name"), str)
    }
    for name, signed_id in wanted.items():
        if signed_id and held.get(name) == signed_id:
            continue
        if signed_id is None and name in held:
            continue
        raw_entry = catalog.get(name)
        if raw_entry is None:
            raise PeopleError(f"schema '{name}' is missing from app '{app}' manifest")
        declare_manifest_schema(node, database_id, name, raw_entry)
    if wide:
        for name, raw_entry in catalog.items():
            if name in wanted:
                continue
            if not name.startswith(f"{app}/"):
                raise PeopleError(f"app '{app}' may not declare schema '{name}' outside namespace '{app}/'")
            if name in held:
                continue
            declare_manifest_schema(node, database_id, name, raw_entry)


def save(node, database, org, app, command):
    address = key(org, app)
    if not LABEL.fullmatch(command):
        raise PeopleError("use a valid installed command name")
    database_id = database["id"]
    fields = {"database_id": database_id, "command": command}
    previous = node.read_keys(SCHEMA, [address])[0]
    if previous and previous["fields"] != fields:
        raise PeopleError(f"{org} already has a different binding for {app}")

    prepare_installed_schemas(node, database_id, app, command)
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

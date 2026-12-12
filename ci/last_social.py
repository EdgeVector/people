"""Prove last-social-v1 on the fresh people-share publisher.

The loopback reference_relay leg runs it. A live DEV dispatch leaves this proof out.
"""

import json
import os
import re
import time

from people_app import HEX32, ROOT, owned_item, people, record_key
from share_node import exchange, owner_databases
from support import OperationError, decode_json, require, summary


SETUP = "last-social-v1"
CLIENT = "last-social"
POST = "social/Post"
NAMES = {
    "social/Album", "social/AlbumItem", "social/Photo", "social/Comment",
    "social/Post", "social/Reaction", "social/Member",
}
WHEN = "2026-12-08T00:00:00Z"
BREAKING = (
    "this declaration changes an existing field or the immutable core of an installed schema"
)
LOOPBACK = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}\Z")


def prove_last_social(programs, root, publisher):
    """Create the setup, round-trip one record of each schema, then prove the field contract."""
    if not LOOPBACK.fullmatch(os.environ.get("LASTDB_RELAY_URL", "")):
        return
    node_key = publisher_key(programs, root, publisher)
    created = people(publisher, "db", "create", "family", "--setup", SETUP)
    database = created["databaseId"]
    definitions = created["definitions"]
    require(HEX32.fullmatch(database) and created["name"] == "family"
            and created["setupName"] == SETUP and created["version"] == 1
            and set(definitions) == NAMES
            and all(HEX32.fullmatch(item) for item in definitions.values()),
            "last_social_definitions")
    finished = people(publisher, "db", "verify", database, "--setup", SETUP, "--finish")
    require(finished["definitions"] == definitions, "last_social_verify")
    round_trip(publisher, database, records(database, node_key))
    previous = definitions[POST]
    upgraded, fields = add_place(publisher, database)
    require(HEX32.fullmatch(upgraded) and upgraded != previous, "last_social_new_definition")
    checked = people(publisher, "db", "verify", database, "--setup", SETUP)
    require(checked["definitions"][POST] == upgraded
            and checked["definitions"]["social/Album"] == definitions["social/Album"]
            and set(checked["definitions"]) == NAMES, "last_social_verify_after_add")
    refused = refuse_type_change(publisher, database)
    still = people(publisher, "db", "verify", database, "--setup", SETUP)
    require(still["definitions"] == checked["definitions"], "last_social_type_change_kept_setup")
    message = ("last-social-v1 %s placed %s. Post %s gained optional place as %s (%s). "
               "Changing kind from String to Integer returned HTTP 409: %s"
               % (database, ", ".join(sorted(NAMES)), previous, upgraded,
                  ", ".join(fields), refused))
    print(message, flush=True)
    summary(message)


def publisher_key(programs, root, publisher):
    contact = root / "last-social-publisher.contact"
    key = programs.command(publisher.home, [
        "share", "contact", "--out", str(contact),
    ])["recipient_public_key"]
    require(HEX32.fullmatch(key), "last_social_node_key")
    return key


def records(database, node_key):
    post_id = uuid7()
    photo = "ab" * 32
    album = "album-family"
    album_target = {"database": database, "schema": "social/Album", "key": album}
    post_target = {"database": database, "schema": POST, "key": post_id}
    return (
        ("social/Album", album, {
            "title": "Family", "description": "The family album.",
            "cover_photo_id": photo, "created_at": WHEN,
        }),
        ("social/AlbumItem", {"hash": album, "range": photo}, {
            "photo_id": photo, "added_by": node_key, "position": 1,
        }),
        ("social/Photo", photo, photo_record()),
        ("social/Comment", {"hash": album, "range": "comment-1"}, {
            "target": album_target, "author_id": node_key,
            "social_comment_text": "Hello", "created_at": WHEN,
        }),
        (POST, post_id, {
            "title": "Hello", "body": "A family post.", "kind": "text",
            "album_id": album, "created_at": WHEN, "updated_at": WHEN,
        }),
        ("social/Reaction", {"hash": "social/Post:" + post_id, "range": node_key}, {
            "target": post_target, "kind": "like", "created_at": WHEN,
        }),
        ("social/Member", node_key, {
            "node_key": node_key, "display_name": "Owner",
            "joined_at": WHEN, "avatar_photo_id": photo,
        }),
    )


def photo_record():
    return {
        "photo_taken_at": WHEN, "photo_caption": "Porch",
        "image_width_pixels": 640, "image_height_pixels": 480,
        "file_media_type": "image/jpeg", "file_size_bytes": 1024,
        "camera_make": "Last", "camera_model": "Social",
        "geographic_latitude_degrees": 37.5, "geographic_longitude_degrees": -122.5,
    }


def round_trip(node, database, samples):
    """One write of every sample, then one keyed read, then a local compare."""
    prepared = [prepare(database, schema, key, record) for schema, key, record in samples]
    written = content_json(node, "POST", "/v1/write", {
        "mutations": [item["mutation"] for item in prepared],
    })
    require(written.get("status") == "applied" and written.get("written") == len(prepared), "last_social_write")
    page = content_json(node, "POST", "/v1/read", {"reads": [item["read"] for item in prepared]})
    results = page.get("results")
    require(isinstance(results, list) and len(results) == len(prepared), "last_social_read_pages")
    for item, result in zip(prepared, results):
        rows = result.get("records") if isinstance(result, dict) else None
        got = rows[0].get("record") if isinstance(rows, list) and len(rows) == 1 else None
        label = item["schema"].split("/")[-1].lower()
        require(got == item["record"], "last_social_read_%s" % label,
                detail="%s != %s" % (got, item["record"]))


def prepare(database, schema, key, record):
    key_value = key if isinstance(key, dict) else {"hash": key}
    update = {"schema": schema, "key_value": key_value, "mutation_type": "create", "record": record}
    return {
        "schema": schema, "record": record, "mutation": owned_item(database, update),
        "read": {"database": database, "schema": schema, "key": record_key(key_value)},
    }


def add_place(node, database):
    schema = json.loads((ROOT / "setups/last-social-v1/Post.json").read_text())
    body = schema["schema"]
    body["fields"].append("place")
    body["field_types"]["place"] = "String"
    body["field_descriptions"]["place"] = "Optional place name."
    reply = node.call("/api/databases/%s/apps/declare-schema" % database, schema)
    upgraded = reply["definition_id"]
    row = schema_row(node, database, POST)
    fields = row.get("fields") or []
    require(set(fields) >= set(body["fields"]) and row.get("field_types", {}).get("place") == "String"
            and row.get("definition_id") == upgraded, "last_social_field_union",
            detail=str(sorted(fields)))
    return upgraded, sorted(fields)


def refuse_type_change(node, database):
    schema = json.loads((ROOT / "setups/last-social-v1/Post.json").read_text())
    schema["schema"]["field_types"]["kind"] = "Integer"
    status, raw = exchange(
        node, "POST", "/api/databases/%s/apps/declare-schema" % database, schema)
    text = error_text(raw)
    require(status == 409 and BREAKING in text and "changed type" in text,
            "last_social_type_change", detail="HTTP %s %s" % (status, text[:400]))
    return text


def schema_row(node, database, name):
    reply = owner_databases(
        node, "schemas", database=database, include_full=True, include_definition_ids=True)
    rows = [row for row in reply.get("schemas") or [] if row.get("name") == name]
    require(len(rows) == 1, "last_social_schema_row")
    return rows[0]


def content_json(node, method, path, body):
    status, raw = exchange(node, method, path, body, headers={"X-LastDB-Client": CLIENT})
    if status != 200:
        require(False, "last_social_content_http_%s" % status, detail=error_text(raw)[:400])
    return decode_json(raw)


def error_text(raw):
    try:
        body = decode_json(raw)
    except OperationError:
        if isinstance(raw, (bytes, bytearray)):
            return raw.decode("utf-8", "replace")
        return str(raw)
    # Every refusal is the contract ErrorEnvelope.
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        message = error.get("message")
        return message if isinstance(message, str) else json.dumps(error)
    return json.dumps(body) if isinstance(body, dict) else ""


def uuid7():
    """A UUID version 7. The post hash is this id."""
    ms = int(time.time() * 1000) & ((1 << 48) - 1)
    rand_a = int.from_bytes(os.urandom(2), "big") & 0x0FFF
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (ms << 80) | (0x7 << 76) | (rand_a << 64) | (0b10 << 62) | rand_b
    text = f"{value:032x}"
    return "%s-%s-%s-%s-%s" % (text[:8], text[8:12], text[12:16], text[16:20], text[20:])

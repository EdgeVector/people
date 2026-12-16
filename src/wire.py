"""Where a LastDB reply becomes People's own output.

The LastDB app socket names every field in snake_case (app API 6). People's
commands, its client, its journals and the invitation acceptance that one
People sends another keep the spelling they have always had, because other
apps and other People versions read them. This module is the one place that
maps a node reply that People passes on.
"""

ACK_NAMES = {"database": "databaseId", "entry_id": "entryHash", "seq": "writerSeq"}


def database_row(row):
    """A `DatabasesListItem` as People prints it: the node's `publish.last_attempt` is `lastAttempt`."""
    row = dict(row)
    if "owner" in row:
        row["publisher"] = row.pop("owner")
    publish = row.get("publish")
    if not isinstance(publish, dict) or "last_attempt" not in publish:
        return row
    kept = {key: value for key, value in publish.items() if key != "last_attempt"}
    return {**row, "publish": {**kept, "lastAttempt": publish["last_attempt"]}}


def head_row(row):
    """A `DatabasesHead` as People prints it."""
    return {"deviceId": row.get("stream"), "writerSeq": row.get("seq"),
            "entryHash": row.get("entry_id")}


def people_ack(ack):
    """A `DatabasesGrantReply` as the invitation journal and the sealed acceptance keep it."""
    return {ACK_NAMES.get(key, key): value for key, value in ack.items()}

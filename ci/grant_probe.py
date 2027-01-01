"""Relay 403 diagnostics, and how far each node's upload spool reached."""

from direct_nodes import (
    DATABASE_ID,
    clip_public,
    cloud_sync,
    database_text,
    owner_status,
    sync_text,
)
from support import redact_secrets


def grant_state(publisher, reader, database):
    """Sync state and the database status beside a relay 403; full grant JSON below."""
    parts = [
        "grant-state pub=%s rdr=%s %s" % (
            clip_public(sync_text(publisher, database), 200),
            clip_public(sync_text(reader, database), 200),
            database_text(publisher, database),
        )
    ]
    upload = upload_error_line(publisher)
    if upload:
        parts.append(upload)
    for label, node in (("publisher", publisher), ("Ana", reader)):
        line = grant_403_for_node(node, database)
        if line:
            parts.append("%s %s" % (label, line))
    return "\n".join(parts)


def grant_403_roster(roster):
    """Per-database grant-403 lines for each node that has a relay grant denial."""
    lines = []
    for name, node in roster:
        line = grant_403_for_node(node)
        if line:
            lines.append("%s %s" % (name, line))
    return "\n".join(lines)


def grant_403_for_node(node, database=None):
    """Per-database grant-403 lines from cloud_sync.databases, not node-wide last_error."""
    cloud = cloud_sync(owner_status(node))
    if not isinstance(cloud, dict):
        return None
    databases = cloud.get("databases")
    if not isinstance(databases, dict):
        return None
    lines = []
    for database_id, item in databases.items():
        if not isinstance(database_id, str) or not isinstance(item, dict):
            continue
        if database is not None and database_id != database:
            continue
        for side in ("upload", "download"):
            progress = item.get(side)
            err = progress.get("last_error") if isinstance(progress, dict) else None
            line = grant_403_line(err)
            if line:
                lines.append("%s %s" % (database_id, line))
    return "\n".join(lines) if lines else None


def grant_403_line(last_error):
    """Full redacted relay grant 403 JSON on one line, or None."""
    if not isinstance(last_error, str) or (
            '"field":"grant"' not in last_error and '"field":"role"' not in last_error):
        return None
    text = redact_secrets(last_error.replace("\n", " ").strip())
    if not text:
        return None
    brace = text.find("{")
    body = text[brace:] if brace >= 0 else text
    return "grant-403 %s" % body


def upload_error_line(node):
    """Publisher last_error when Direct Sync upload failed."""
    cloud = cloud_sync(owner_status(node))
    if not isinstance(cloud, dict):
        return None
    err = cloud.get("last_error")
    if not isinstance(err, str) or not any(
            token in err for token in ("/relay/v5/cloud-log", "/relay/v5/direct-r2", "Direct Sync")):
        return None
    text = redact_secrets(err.replace("\n", " ").strip())
    return "upload-error %s" % text if text else None


def chain_roster(roster, database):
    """One line per node: how far the relay acknowledged its upload spool."""
    return "\n".join("%s chain uploaded=%s" % (name, uploaded_count(node, database))
                     for name, node in roster)


def uploaded_count(node, database):
    """The spool position the relay acknowledged for this database, from /api/v2/status."""
    if not isinstance(database, str) or not DATABASE_ID.fullmatch(database):
        return "-"
    cloud = cloud_sync(owner_status(node))
    databases = cloud.get("databases") if isinstance(cloud, dict) else None
    item = databases.get(database) if isinstance(databases, dict) else None
    upload = item.get("upload") if isinstance(item, dict) else None
    value = upload.get("spool_confirmed_through") if isinstance(upload, dict) else None
    return str(value) if type(value) is int and value >= 0 else "-"

"""Compact sync, ops, and database sync state for one people-direct node.

Secrets are removed with redact_secrets before any clip. Every LastDB fact here
comes from a supported interface: the owner API (`GET /api/v2/status`) and
`lastdb ops --json`. Nothing reads LastDB's own files in the node home, so a
LastDB format change cannot break this report. failure_evidence adds the daemon
log lines (the stderr file this CI opens itself) and the per-database sync
errors from the owner status.
"""

import json
import os
from pathlib import Path
import re
import stat

from support import OperationError, redact_secrets


# Signed-history database ids are Hex32 (64 lowercase hex), not UUIDs.
DATABASE_ID = re.compile(r"[0-9a-f]{64}")
LOG_NAME = re.compile(r"[A-Za-z0-9._-]{1,64}")
# PrivateFormat strips messages; match severity= so WARN turns still count.
# HTTP statuses are bounded so a timestamp does not match 4xx or 5xx.
LOG_HINT = re.compile(
    r"severity=|log-sync|append|received|retry|unauthorized|error|(?<![0-9])[45][0-9]{2}(?![0-9])",
    re.IGNORECASE,
)


def node_dump(roster, database):
    parts = []
    for name, node in roster:
        try:
            parts.append(compact_node(name, node, database))
        except Exception:
            parts.append("%s dump=failed" % name)
    return " ".join(parts)


def compact_node(name, node, database):
    # Keep publisher last_error and Hex32 disk bits; attach() still clips the dump.
    return ("%s %s" % (name, node_entry(node, database)))[:120]


def node_entry(node, database):
    if not live(node):
        return "%s sync=down ops=down" % database_text(node, database)
    return "%s %s %s" % (database_text(node, database), ops_text(node), sync_text(node, database))


def live(node):
    process = getattr(node, "process", None)
    return process is not None and process.poll() is None


def sync_text(node, database):
    cloud = cloud_sync(owner_status(node))
    if cloud is None:
        return "sync=unread"
    raw_err = cloud.get("last_error")
    # Grant 403 bodies are printed in full on a separate grant-403 line;
    # do not clip them into the compact sync= err= field (120 chars hid
    # caller / has_publisher / subjects).
    if isinstance(raw_err, str) and ('"field":"grant"' in raw_err or '"field":"role"' in raw_err):
        err = "grant-403"
    elif isinstance(raw_err, str):
        err = clip_public(raw_err, 120)
    else:
        err = "-"
    text = "sync=%s/%s/%s err=%s n=%s" % (
        bit(cloud.get("connected")), bit(cloud.get("captures_accepted")),
        bit(cloud.get("payment_hold")), err, count_of(cloud.get("databases")))
    progress = database_progress(cloud.get("databases"), database)
    return text if progress is None else "%s %s" % (text, progress)


def cloud_sync(body):
    if not isinstance(body, dict):
        return None
    status = body.get("status")
    cloud = status.get("cloud_sync") if isinstance(status, dict) else None
    return cloud if isinstance(cloud, dict) else None


def owner_status(node):
    try:
        return node.call("/api/v2/status")
    except (OSError, OperationError):
        return None


def database_progress(databases, database):
    if not isinstance(database, str) or not isinstance(databases, dict) or database not in databases:
        return None
    item = databases[database]
    if not isinstance(item, dict):
        return "db=?"
    upload = item.get("upload") if isinstance(item.get("upload"), dict) else {}
    download = item.get("download") if isinstance(item.get("download"), dict) else {}
    return "db=%s/%s/%s" % (
        num(upload.get("spool_head")), num(upload.get("spool_confirmed_through")),
        num(download.get("applied_through")))


def ops_text(node):
    try:
        body = node.programs.command(node.home, ["ops", "--json"], timeout=10)
    except (OperationError, OSError):
        return "ops=unread"
    calls = body.get("calls") if isinstance(body, dict) else None
    if not isinstance(calls, list):
        return "ops=absent"
    kept = [one_call(row) for row in calls if wanted(row)]
    return "ops=" + (",".join(item for item in kept[:3] if item) or "-")


def wanted(row):
    if not isinstance(row, dict) or not isinstance(row.get("call"), str):
        return False
    call = row["call"]
    refused = row.get("refused") if isinstance(row.get("refused"), dict) else {}
    if "x/databases" in call or "/app/v6/write" in call:
        return True
    if not refused:
        return False
    return any(word in call for word in ("sync", "backup", "mutation", "share"))


def one_call(row):
    # Keep a short path. The failure redaction would otherwise swallow a long route.
    call = row["call"][:28] if re.fullmatch(r"[A-Za-z0-9_./:-]{1,160}", row["call"]) else "?"
    count = row.get("count")
    text = "%s:%s" % (call, count if type(count) is int else "?")
    refused = row.get("refused") if isinstance(row.get("refused"), dict) else {}
    parts = []
    for code, item in refused.items():
        if isinstance(code, str) and code.isdigit() and type(item) is int and item:
            parts.append("!%s:%s" % (code, item))
        if len(parts) == 2:
            break
    return text + "".join(parts)


def database_item(node, database):
    """`status.cloud_sync.databases.<id>` from the owner API, None when absent, "down" when unread."""
    cloud = cloud_sync(owner_status(node))
    if cloud is None:
        return "down"
    databases = cloud.get("databases")
    item = databases.get(database) if isinstance(databases, dict) else None
    return item if isinstance(item, dict) else None


def database_text(node, database):
    """db=<listed>/<turn error> for the database, from the owner status of a live node."""
    if not isinstance(database, str) or not DATABASE_ID.fullmatch(database):
        return "db=-"
    if not live(node):
        return "db=down"
    item = database_item(node, database)
    if item == "down":
        return "db=unread"
    if item is None:
        return "db=-/-"
    marks = clip_public(item.get("last_turn_error"), 12)
    if isinstance(item.get("needs_upgrade"), dict):
        marks = "needs_upgrade"
    return "db=listed/%s" % marks


def clip_public(value, limit):
    """Redact first, then keep the front. A clip must not leave a token prefix."""
    return clip_end(value, limit, tail=False)


def clip_tail(value, limit):
    """Redact first, then keep the end of one log line."""
    return clip_end(value, limit, tail=True)


def clip_end(value, limit, tail):
    if not isinstance(value, str) or not value:
        return "-"
    redacted = redact_secrets(value.replace("\n", " ").strip())
    if not redacted:
        return "-"
    return redacted[-limit:] if tail else redacted[:limit]


def bit(value):
    if value is True:
        return "1"
    if value is False:
        return "0"
    return "-"


def count_of(value):
    return str(len(value)) if isinstance(value, dict) else "-"


def num(value):
    return str(value) if type(value) is int else "-"


def failure_evidence(roster, database):
    """Per node: matching daemon lines, then the database's sync errors from the owner status.

    The daemon lines stay when the status read fails.
    """
    parts = [node_evidence(name, node, database) for name, node in roster]
    try:
        cloud = ana_cloud(roster)
    except Exception:
        cloud = "Ana cloud=unread"
    if cloud:
        parts.append(cloud)
    try:
        from grant_probe import chain_roster, grant_403_roster, grant_state
        by_name = {name: node for name, node in roster}
        if "publisher" in by_name and "Ana" in by_name:
            parts.append(grant_state(by_name["publisher"], by_name["Ana"], database))
        parts.append(chain_roster(roster, database))
        grant_lines = grant_403_roster(roster)
        if grant_lines:
            parts.append(grant_lines)
    except Exception:
        parts.append("grant-state=failed")
    return "\n".join(parts)[:48000]


def node_evidence(name, node, database):
    try:
        log = log_text(node)
    except Exception:
        log = "log=failed"
    try:
        errors = sync_errors(node, database)
    except Exception:
        errors = "db=failed"
    return "%s %s %s" % (name, log, errors)


def log_text(node):
    name = os.environ.get("PEOPLE_DIRECT_DAEMON_LOG", "")
    if not LOG_NAME.fullmatch(name):
        return "log=off"
    raw, truncated = tail_bytes(Path(node.home) / name, 262144)
    if raw is None:
        return "log=-"
    text = raw.decode("utf-8", "replace")
    if truncated:
        cut = text.find("\n")
        text = text[cut + 1:] if cut >= 0 else ""
    lines = text.splitlines()
    matched = [clip_tail(line, 300) for line in lines if LOG_HINT.search(line)]
    matched = [line for line in matched if line != "-"]
    body = " || ".join(matched[-15:]) if matched else "-"
    return "log=%s/%s %s %s" % (len(matched), len(lines), "tail" if truncated else "all", body)


def tail_bytes(path, limit):
    try:
        info = path.lstat()
    except OSError:
        return None, False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return None, False
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None, False
    try:
        size = os.fstat(descriptor).st_size
        truncated = size > limit
        if truncated:
            os.lseek(descriptor, size - limit, os.SEEK_SET)
        return os.read(descriptor, limit), truncated
    except OSError:
        return None, False
    finally:
        os.close(descriptor)


def sync_errors(node, database):
    """The database's sync errors and waits, from the owner status (never from home files)."""
    if not isinstance(database, str) or not DATABASE_ID.fullmatch(database):
        return "db=-"
    if not live(node):
        return "db=down"
    item = database_item(node, database)
    if item == "down":
        return "db=unread"
    if item is None:
        return "db=absent"
    parts = ["db=listed"]
    for name, value in (
        ("turn_error", item.get("last_turn_error")),
        ("upload_error", (item.get("upload") or {}).get("last_error")),
        ("download_error", (item.get("download") or {}).get("last_error")),
    ):
        if isinstance(value, str) and value:
            parts.append("%s=%s" % (name, clip_public(value, 1200)))
    for name in ("needs_upgrade", "catch_up"):
        value = item.get(name)
        if isinstance(value, dict):
            try:
                text = json.dumps(value, separators=(",", ":"), sort_keys=True)
            except (TypeError, ValueError):
                text = "?"
            parts.append("%s=%s" % (name, clip_public(text, 600)))
    return " ".join(parts)


def ana_cloud(roster):
    """Ana's owner-socket cloud sync section. Other nodes keep the compact sync line."""
    node = None
    for name, item in roster:
        if name == "Ana":
            node = item
    if node is None:
        return ""
    cloud = cloud_sync(owner_status(node))
    if cloud is None:
        return "Ana cloud=unread"
    try:
        text = json.dumps(cloud, separators=(",", ":"), sort_keys=True)
    except (TypeError, ValueError):
        return "Ana cloud=unread"
    return "Ana cloud=%s" % clip_public(text, 1500)

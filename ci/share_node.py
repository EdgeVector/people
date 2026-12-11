"""Owner-socket steps the People command does not provide.

People grants and mints consent codes on the signed chain. These
helpers cover proposals, their decisions, and the refused /v1/write on the owner socket. They
never print a key or a credential. LastDB Cloud share_link / share-config paths are
gone; open hand-off is a People consent code.
"""

import http.client
import json
import re
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

from harness import while_restarting
from node import Connection, OwnedNode
from people_app import owned_item, record_key
from support import CREDENTIALS_FILE, OperationError, decode_json, require, summary, timeout_detail


SCHEMA = "dev-notes/Note"
# The refusal of the one write call for a member that may neither write nor propose.
NO_PERMISSION = "this node holds no permission to write in this database"


def report(message):
    print(message, flush=True)
    summary(message)


def error_head(raw):
    """Leading static words of the ErrorEnvelope message. Digits and tokens are left out."""
    if not isinstance(raw, (bytes, bytearray)):
        raw = str(raw).encode()
    try:
        body = decode_json(raw)
    except OperationError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and isinstance(error.get("message"), str) and error["message"]:
        raw = error["message"].encode()
    text = raw.decode("utf-8", "replace")
    match = re.match(r"[A-Za-z _:'-]{0,160}", text)
    return (match.group(0).rstrip(" :") if match else "") or "unrecognized"


def pinned(code, status, raw):
    raise OperationError(code, socket_refusal={"status": status, "reason": code, "error_head": error_head(raw)})


def exchange(node, method, path, body=None, *, empty=False, headers=None):
    request_headers = {"X-LastDB-Client": "cloud-backup-ci"}
    if body is not None or empty:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    if empty:
        payload = b""
    elif body is None:
        payload = None
    else:
        payload = json.dumps(body, separators=(",", ":")).encode()
    def call():
        with closing(Connection(node.socket)) as connection:
            connection.request(method, path, payload, request_headers)
            with connection.getresponse() as reply:
                raw = reply.read(65537)
                require(len(raw) <= 65536, "share_socket_size")
                return reply.status, raw
    return while_restarting(call)


def decoded(status, raw, code, *, ok=True):
    """Decode one 200 reply. `ReadReply` has no ok field; every `DatabasesReply` has `ok: true`."""
    if status != 200:
        pinned(code, status, raw)
    value = decode_json(raw)
    require(isinstance(value, dict) and (value.get("ok") is True or not ok), code)
    return value


def until(stage, read, done):
    """Retry for 150 seconds and keep the last refusal plus last sample."""
    deadline = time.monotonic() + 150
    last = None
    last_value = None
    while time.monotonic() < deadline:
        try:
            value = read()
        except OperationError as error:
            last = error
        except (OSError, http.client.HTTPException):
            # The node restarts itself in place and cut this read off. The poll reads again.
            pass
        else:
            last_value = value
            if done(value):
                return value
        time.sleep(2)
    detail = timeout_detail(last, last_value)
    if last is not None:
        raise OperationError(stage, socket_refusal=last.socket_refusal, cli_refusal=last.cli_refusal,
                             command_output=detail or last.command_output)
    raise OperationError(stage, command_output=detail)


def owner_databases(node, action, **fields):
    """One owner-socket POST /v1/x/databases action (signed-history grant surface).

    The body is exactly one `DatabasesRequest` form; every `DatabasesReply` is 200 with `ok: true`.
    """
    body = {"action": action, **{key: value for key, value in fields.items() if value is not None}}
    status, raw = exchange(node, "POST", "/v1/x/databases", body)
    return decoded(status, raw, f"databases_{action}")


def chain_grants(node, database):
    reply = owner_databases(node, "grants", database=database)
    require(reply.get("databaseId") == database, "chain_grants_database")
    return reply


def await_empty_grants(node, database):
    """Wait until the folded chain has no members (fresh birth)."""
    return until("chain_grants_ready", lambda: chain_grants(node, database),
                 lambda row: (row.get("members") or []) == [] and row.get("any") in (None,))


OUTSIDE_GRANT_LENGTH_MS = 86_400_000  # 24h, the People default


def owner_grant(node, database, grantee, role, length_ms=OUTSIDE_GRANT_LENGTH_MS):
    """Append a publisher-signed grant on the owner socket (outside People).

    Every grant has a grant end; this one ends `length_ms` from now."""
    until_ms = int(time.time() * 1000) + length_ms
    ack = owner_databases(node, "grant", database=database, grantee=grantee, role=role,
                          until_ms=until_ms)
    require(ack.get("databaseId") == database and ack.get("role") == role
            and ack.get("until_ms") == until_ms
            and isinstance(ack.get("entryHash"), str) and type(ack.get("writerSeq")) is int,
            "owner_grant_ack")
    return ack


def grant_public_read(node, database):
    """Deliver mode: grant#any read on the signed chain."""
    return owner_grant(node, database, "any", "read")


def declare(node, database):
    app_id, name = SCHEMA.split("/")
    fields = {"text": "Sample text."}
    return node.call(f"/api/databases/{database}/apps/declare-schema", {
        "app_id": app_id,
        "schema": {
            "name": name, "descriptive_name": name, "purpose_statement": "Disposable DEV note.",
            "schema_type": "Hash", "record_keys": {"primary": {"kind": "hash"}, "alternates": {}},
            "fields": ["text"], "field_types": {"text": "String"}, "field_descriptions": fields,
        },
    })["definition_id"]


def note(text, key):
    return {"schema": SCHEMA, "key_value": {"hash": key}, "mutation_type": "create",
            "record": {"text": text}}


def proposal(definition, key, text):
    return {"type": "mutation", "schema": SCHEMA, "definition_id": definition,
            "key_value": {"hash": key, "range": None},
            "mutation_type": "create", "expected": {"type": "absent"}, "record": {"text": text}}


def replacement(definition, key, text, revision):
    """A replace proposal that names the record revision the member last read."""
    return {**proposal(definition, key, text), "mutation_type": "replace",
            "expected": {"type": "revision", "revision": revision}}


def shaped(record):
    """One contract `Record`: `record` and `revision` are required; the node omits a missing author."""
    require(isinstance(record.get("record"), dict) and isinstance(record.get("revision"), str)
            and record["revision"], "record_row")
    row = {"fields": record["record"], "revision": record["revision"]}
    for name in ("created_by", "updated_by"):
        value = record.get(name)
        require(value is None or isinstance(value, str) and value, "record_author")
        if value is not None:
            row[name] = value
    return row


def keyed(node, database, keys):
    """One aligned page per key. An empty page is an absent record."""
    reads = [{"database": database, "schema": SCHEMA, "key": record_key(key)} for key in keys]
    status, raw = exchange(node, "POST", "/v1/read", {"reads": reads})
    if status != 200:
        pinned("record_read", status, raw)
    pages = decoded(status, raw, "record_read", ok=False).get("results")
    require(isinstance(pages, list) and len(pages) == len(keys), "record_read_pages")
    found = []
    for page in pages:
        records = page.get("records") if isinstance(page, dict) and "error" not in page else None
        require(isinstance(records, list) and len(records) <= 1, "record_read_page")
        found.append(shaped(records[0]) if records else None)
    return found


def write_member(node, database, update, mutation_id=None):
    """POST /v1/write to a database this node received. The node asks what its key may do there.

    "applied" (200): the member holds `write` and publishes directly on its own stream.
    "pending" (202): the member holds `submit` and the write is a proposal the publisher decides.
    "refused" (403): the member may neither write nor propose. Anything else fails.
    """
    headers = {"Idempotency-Key": mutation_id} if mutation_id else None
    status, raw = exchange(node, "POST", "/v1/write", {"mutations": [owned_item(database, update)]},
                           headers=headers)
    if status == 200:
        value = decode_json(raw)
        require(value.get("status") == "applied", "member_write_applied")
        return "applied"
    if status == 202:
        value = decode_json(raw)
        require(value.get("status") == "pending" and (mutation_id is None or value.get("mutation_id") == mutation_id),
                "member_write_pending")
        return "pending"
    if status == 403 and NO_PERMISSION.encode() in raw:
        return "refused"
    pinned("member_write_rejected", status, raw)


def submit_proposal(node, database, update):
    """Propose one change with the one write call. Only `pending` under the id this helper chose succeeds."""
    mutation_id = str(uuid.uuid4())
    if write_member(node, database, update, mutation_id) != "pending":
        raise OperationError("proposal_rejected", command_output=("the node refused a member that may propose", ""))
    return mutation_id


def refuse_proposal(node, database, update, code):
    """A member that may not propose is refused by the one write call. `pending` fails."""
    if write_member(node, database, update) != "refused":
        raise OperationError(code, command_output=("the node queued a proposal for a member that may not propose", ""))


def connect(programs, publisher):
    """Enroll the publisher's own fresh identity with the DEV cloud, then restart it.

    `backup connect --dev` is LastDB's self-serve native enrollment: the node key
    signs a registration at the LastDB Cloud DEV API, which returns a per-device key that
    the home saves. No shared account, API key or phrase is involved. The node
    refuses share and grant routes (409 no_cloud_account) until the credentials
    are saved. The relay itself authenticates by node-key signature.
    """
    if publisher.local_relay_publisher:
        no_cloud_account(publisher)
        return
    publisher.stop()
    try:
        receipt = programs.command(publisher.home, ["backup", "connect", "--dev", "--json"], timeout=60)
    except OperationError as error:
        raise OperationError(
            "dev_native_enrollment_refused",
            cli_refusal=error.cli_refusal,
            command_output=("a fresh identity could not enroll with the DEV cloud: "
                            "POST /api/auth/cli/register must accept a zero-PII signed registration", ""),
        ) from error
    require(receipt["environment"] == "dev" and receipt["account_id"] == publisher.account
            and receipt["credentials_saved"] is True and receipt["registration_attempted"] is True,
            "dev_connection")
    publisher.keep_saved_credentials = True
    publisher.start()


def local_node(programs, root, name):
    home = root / name
    initialized = programs.command(None, [
        "admin", "backup", "init", "--into", str(home),
        "--recovery-phrase-out", str(home / "recovery-phrase.txt"), "--json",
    ], timeout=20)
    node = OwnedNode(home, programs, account=initialized["account_id"])
    no_cloud_account(node)
    return node


def no_cloud_account(node):
    require(not (node.home / CREDENTIALS_FILE).exists(), "node_cloud_account")


def node_key(programs, node, root, label):
    key = programs.command(node.home, ["share", "contact", "--out", str(root / f"{label}.contact")])[
        "recipient_public_key"]
    require(isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key), "node_key")
    return key


HEX32 = re.compile(r"[0-9a-f]{64}\Z")


def hex32_id(value, code="hex32_id"):
    """Database and stream/device ids are 64 lowercase hex (not UUID)."""
    require(isinstance(value, str) and HEX32.fullmatch(value), code)
    return value


def read_relays(node, database):
    """`relays` is read-only in #1805: `{databaseId, urls}` from the signed entry."""
    reply = owner_databases(node, "relays", database=database)
    require(reply.get("databaseId") == database and isinstance(reply.get("urls"), list),
            "relays_read")
    return reply


def bootstrap_relay(node, database):
    """People/LastDB bootstrap of the first relay URL from the signed relays entry."""
    reply = owner_databases(node, "bootstrap_relay", database=database)
    require(reply.get("databaseId") == database and isinstance(reply.get("url"), str) and reply["url"],
            "bootstrap_relay")
    return reply


def ensure_relay(node, database):
    """Bootstrap the first relay URL from a signed relays entry, if the chain holds one.

    The node syncs through LASTDB_RELAY_URL or its saved cloud credentials. #1805
    has no owner-socket action that authors a relays entry.
    """
    listed = read_relays(node, database)
    if not listed["urls"]:
        return {"databaseId": database}
    boot = bootstrap_relay(node, database)
    require(boot["url"].rstrip("/") == listed["urls"][0].rstrip("/"), "bootstrap_matches_relays")
    return boot


def proposal_statuses(node, database, ids):
    """The member node's decision state for each id, in order, read on the owner socket.

    The proposal went in on the owner socket, so its status is read there too.
    This recipe then needs no packed SDK, which the people-direct job does not build.
    """
    found = []
    for mutation_id in ids:
        status, raw = exchange(node, "POST", f"/api/databases/{database}/write/status",
                               {"mutation_id": mutation_id})
        if status != 200:
            pinned("proposal_status", status, raw)
        reply = decode_json(raw)
        require(reply.get("ok") is True and reply.get("mutation_id") == mutation_id, "proposal_status_reply")
        found.append(reply["status"])
    return found


def decided(statuses):
    return all(item in ("published", "not_accepted") for item in statuses)


def await_decisions(node, database, ids, stage):
    """Wait until the publisher has decided every id. The member sees the decision after it pulls."""
    return until(stage, lambda: proposal_statuses(node, database, ids), decided)


def submit_and_wait(node, database, update, stage):
    """Propose one change and wait until the publisher accepted it. not_accepted fails."""
    mutation_id = submit_proposal(node, database, update)
    found = await_decisions(node, database, [mutation_id], stage)
    if found != ["published"]:
        raise OperationError(stage, command_output=("statuses=%s" % " ".join(str(item) for item in found), ""))
    return mutation_id

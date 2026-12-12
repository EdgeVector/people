"""People's connection to a local LastDB.

Record reads and writes use `POST /v1/read` and `POST /v1/write`. Named
databases and sharing use `POST /v1/x/databases`. The installer places the
schemas in `lastdb-app.json`. People does not declare those while it runs.

The launcher sets `LASTDB_SOCKET_PATH` to the app socket and `LASTDB_APP` to
the app id. The app id is sent as `X-LastDB-App` on `/v1/` calls. Without
them, People asks `lastdb status --json` for the home's owner socket (key
`socket`) and sends no app id header.
`declare_schema` sends the catalog `app_id` on either socket.
"""

from __future__ import annotations

from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile


class PeopleError(Exception):
    pass


class LastDBError(PeopleError):
    def __init__(self, method, path, status, body, retry_after=None):
        self.method, self.path = method, path
        self.status = status
        self.body = body
        self.code, self.detail = error_detail(body)
        if self.detail is None:
            self.detail = body if isinstance(body, str) else "request failed"
        # Seconds from Retry-After, or from a retry_after field. None means no hint.
        self.retry_after = retry_after
        super().__init__(f"{method} {path} returned HTTP {status} ({self.detail})")


def error_detail(body):
    if not isinstance(body, dict):
        return None, None
    error = body.get("error")
    if isinstance(error, dict):
        return error.get("code"), error.get("message") or error.get("code")
    return error, error


# Signed-history grant and relay calls on POST /v1/x/databases. The node owns
# the enrollment wait. no_cloud_account is HTTP 409 conflict; 503s are busy.
# A first snapshot that is still pending is retryable. Current nodes answer
# HTTP 409 with FIRST_SNAPSHOT_MESSAGE and no dedicated code. After lastdb#2374
# the same sentence is HTTP 503 with the existing code busy and Retry-After.
# The first_snapshot_pending code is still recognized and is not required.
NO_CLOUD_ACCOUNT = "this node has no cloud account"
DATABASE_ENROLLING = "the database is still enrolling with the cloud; retry"
CHAIN_UNCONFIRMED = "signed grant was not confirmed"
FIRST_SNAPSHOT_PENDING = "first_snapshot_pending"
FIRST_SNAPSHOT_MESSAGE = "this database must publish its first snapshot before signing authority entries"
BUSY = "busy"


def no_cloud_account(error):
    """HTTP 409. This node has no cloud account. Do not retry."""
    return (isinstance(error, LastDBError) and error.status == 409
            and (error.code == "no_cloud_account" or error.detail == NO_CLOUD_ACCOUNT))


def chain_unconfirmed(error):
    """HTTP 503 after enrollment. The signed chain answer could not be confirmed."""
    return (isinstance(error, LastDBError) and error.status == 503
            and (error.code in ("grant_unconfirmed", "signed_history_unconfirmed",
                                "share_configuration_unconfirmed")
                 or error.detail == CHAIN_UNCONFIRMED))


def first_snapshot_pending(error):
    """The grant has to wait for the database's first snapshot.

    The sentence matches on every status: HTTP 409 today, HTTP 503 code busy
    after lastdb#2374. The retired first_snapshot_pending code still matches.
    """
    if not isinstance(error, LastDBError):
        return False
    if error.code == FIRST_SNAPSHOT_PENDING:
        return True
    return error.detail == FIRST_SNAPSHOT_MESSAGE


def grant_busy(error):
    """HTTP 503 code busy from the databases grant path. Retry it."""
    return (isinstance(error, LastDBError) and error.status == 503
            and error.code == BUSY and error.path == "/v1/x/databases")


def retry_after_seconds(header, body):
    """Seconds to wait, from a Retry-After header or an error retry_after field."""
    if isinstance(header, str) and header.strip().isdigit():
        return int(header.strip())
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    hint = error.get("retry_after")
    if type(hint) is int and hint >= 0:
        return hint
    millis = error.get("retry_after_ms")
    if type(millis) is int and millis >= 0:
        return (millis + 999) // 1000
    return None


def raise_chain_refusal(error):
    """Raise a signed-history refusal. People does not wait.

    A first snapshot that is still pending, still enrolling, and any other
    HTTP 503 except an unconfirmed chain write, tells the user to run the same
    command again. An unconfirmed sentence is raised unchanged. Every other
    status, including no cloud account, is raised unchanged.
    """
    if first_snapshot_pending(error):
        raise PeopleError("the database must publish its first snapshot before signing authority entries; "
                          "run the same command again") from error
    if not isinstance(error, LastDBError) or error.status != 503 or chain_unconfirmed(error):
        raise error
    if error.code == "database_enrolling" or error.detail == DATABASE_ENROLLING:
        detail = "the database is still enrolling with the cloud"
    else:
        detail = error.detail if isinstance(error.detail, str) and error.detail else "the grant call failed"
        detail = detail.rstrip(".")
    raise PeopleError(f"{detail}; run the same command again") from error


class LocalConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=95):
        super().__init__("localhost", timeout=timeout)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def point_key(key):
    """A hash key, plus a range when the schema has one."""
    if isinstance(key, str):
        return {"hash": key}
    body = {"hash": key["hash"]}
    if key.get("range"):
        body["range"] = key["range"]
    return body


def record_mutation(schema, key, fields, previous):
    """One conditional write. Create when unread; replace or delete at the read revision."""
    mutation = {"schema": schema, "key": point_key(key)}
    if fields is None:
        revision = previous.get("revision") if previous else None
        if not revision:
            raise PeopleError("a delete needs the revision from a read")
        return {**mutation, "op": "delete", "revision": revision}
    if not previous:
        return {**mutation, "op": "create", "record": fields}
    revision = previous.get("revision")
    if not revision:
        raise PeopleError("a replace needs the revision from a read")
    return {**mutation, "op": "replace", "revision": revision, "record": fields}


def read_result(item):
    if not isinstance(item, dict):
        raise PeopleError("LastDB returned an invalid read result")
    if "error" in item:
        raise LastDBError("POST", "/v1/read", 400, item)
    cursor = item.get("next_cursor")
    if "records" in item and "keys" not in item:
        return {"records": [record_row(row) for row in item["records"]], "next_cursor": cursor}
    if "keys" in item and "records" not in item and isinstance(item["keys"], list):
        return {"keys": item["keys"], "next_cursor": cursor}
    raise PeopleError("LastDB returned a read result with no records or keys")


def record_row(record):
    fields = record.get("record") if isinstance(record, dict) else None
    revision = record.get("revision") if isinstance(record, dict) else None
    if not isinstance(fields, dict) or not isinstance(revision, str) or not revision:
        raise PeopleError("LastDB returned an invalid record")
    row = {"fields": fields, "revision": revision, "key": record.get("key"), "file": record.get("file")}
    # The node sets these. A missing key stays omitted. Null is not a value.
    for name in ("created_by", "updated_by"):
        value = record.get(name)
        if value is None:
            continue
        if not isinstance(value, str) or not value:
            raise PeopleError("LastDB returned an invalid record")
        row[name] = value
    return row


def node_sockets(executable, home):
    """The owner and app sockets of `home`, as this LastDB build names them.

    `lastdb status --json` prints both paths whether or not the node runs. It
    exits 1 when the node is stopped, so the exit status is not checked.
    """
    result = subprocess.run(
        [str(executable), "--data-dir", str(home), "status", "--json", "--timeout", "5"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    try:
        report = json.loads(result.stdout)
    except ValueError:
        report = None
    paths = [report.get(key) if isinstance(report, dict) else None for key in ("socket", "app_socket")]
    if not all(isinstance(path, str) and path for path in paths):
        raise PeopleError(f"`lastdb status --json` named no socket for {home}; "
                          "upgrade LastDB or set LASTDB_SOCKET_PATH")
    return Path(paths[0]), Path(paths[1])


class LastDB:
    def __init__(self, home, executable):
        self.home = Path(home).resolve()
        configured = os.environ.get("LASTDB_SOCKET_PATH")
        self._socket = Path(configured) if configured else None
        self.executable = Path(executable).resolve()
        self.app_id = os.environ.get("LASTDB_APP")

    @property
    def socket(self):
        """The launcher's socket, else the owner socket `lastdb status` names. Asked once."""
        if self._socket is None:
            self._socket = node_sockets(self.executable, self.home)[0]
        return self._socket

    @socket.setter
    def socket(self, path):
        self._socket = Path(path)

    def check_compatibility(self):
        """Read only version metadata on the selected capability socket."""
        with closing(LocalConnection(self.socket, timeout=5)) as connection:
            connection.request("GET", "/api/version", headers={"X-LastDB-Client": "people"})
            response = connection.getresponse()
            raw = response.read(16385)
            status = response.status
        if status != 200 or len(raw) > 16384:
            raise PeopleError("could not verify LastDB owner API; start a compatible LastDB node and retry")
        try:
            version = json.loads(raw)
        except ValueError:
            raise PeopleError("LastDB returned invalid owner version metadata") from None
        if not isinstance(version, dict) or version.get("ok") is not True:
            raise PeopleError("LastDB returned invalid owner version metadata")
        current, minimum = (version.get(key) for key in ("api_version", "min_supported_api_version"))
        if not (type(current) is int and type(minimum) is int and 0 < minimum <= current <= 0xffffffff):
            raise PeopleError("LastDB returned invalid owner API compatibility metadata")
        if not minimum <= 55 <= current:
            raise PeopleError(f"People requires LastDB owner API 55; this node supports {minimum}..{current}. "
                              "Upgrade LastDB and People to matching releases before installing People")
        extensions = version.get("extensions")
        if not isinstance(extensions, list) or "mailbox" not in extensions:
            raise PeopleError("People 1.1 requires the LastDB mailbox app extension; "
                              "upgrade LastDB before installing this People release")
        return {"ready": True, "ownerApiVersion": current, "minSupportedOwnerApiVersion": minimum}

    def state_dir(self):
        """People's own files. The launcher names this directory in LASTDB_APP_DATA."""
        configured = os.environ.get("LASTDB_APP_DATA")
        return Path(configured) if configured else self.home

    def scratch(self):
        root = os.environ.get("LASTDB_APP_DATA")
        return tempfile.TemporaryDirectory(prefix="people-contact-", dir=root or None)

    def call(self, method, path, body=None, *, request_id=None, expect_ok=True, statuses=(200,)):
        payload = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        headers = {"X-LastDB-Client": "people", "Content-Type": "application/json"}
        if request_id is not None:
            headers["Idempotency-Key"] = request_id
        if self.app_id and path.startswith("/v1/"):
            headers["X-LastDB-App"] = self.app_id
        with closing(LocalConnection(self.socket)) as connection:
            connection.request(method, path, payload, headers)
            with connection.getresponse() as response:
                raw = response.read(8 * 1024 * 1024 + 1)
                status = response.status
                retry_after = response.getheader("Retry-After")
        if len(raw) > 8 * 1024 * 1024:
            raise PeopleError("LastDB reply exceeds the People response limit")
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            result = raw.decode(errors="replace").strip()
        if status not in statuses or not isinstance(result, dict) or (expect_ok and result.get("ok") is not True):
            raise LastDBError(method, path, status, result,
                              retry_after=retry_after_seconds(retry_after, result))
        return result

    def databases(self, action, **fields):
        """One `POST /v1/x/databases` action. A refusal becomes LastDBError.

        `request_id` is the Idempotency-Key header. `create` forwards it.
        Success is the owner route's JSON, including HTTP 202 from `submit`.
        """
        request_id = fields.pop("request_id", None)
        body = {"action": action}
        body.update({key: value for key, value in fields.items() if value is not None})
        return self.call("POST", "/v1/x/databases", body, request_id=request_id, statuses=(200, 202))

    def read(self, reads):
        if not 1 <= len(reads) <= 64:
            raise PeopleError("a read holds 1 to 64 items")
        body = self.call("POST", "/v1/read", {"reads": reads}, expect_ok=False)
        results = body.get("results")
        if not isinstance(results, list) or len(results) != len(reads):
            raise PeopleError("LastDB returned an incomplete read")
        return [read_result(item) for item in results]

    def write(self, mutations):
        if not mutations:
            raise PeopleError("a write holds at least one mutation")
        body = self.call("POST", "/v1/write", {"mutations": mutations}, expect_ok=False)
        revisions = body.get("revisions")
        if (body.get("written") != len(mutations) or not isinstance(revisions, list)
                or len(revisions) != len(mutations)
                or any(not isinstance(item, str) or not item for item in revisions)):
            raise PeopleError("LastDB returned an incomplete write")
        return {"written": len(mutations), "revisions": revisions}

    def get_record(self, schema, key):
        records = self.read([{"schema": schema, "key": {"hash": key}}])[0]["records"]
        return records[0] if records else None

    def read_range(self, schema, hash_key, *, limit=None, cursor=None, keys_only=False):
        item = {"schema": schema, "range": {"hash": hash_key}}
        if limit is not None:
            item["limit"] = limit
        if cursor:
            item["cursor"] = cursor
        if keys_only:
            item["keys_only"] = True
        return self.read([item])[0]

    def read_keys(self, schema, keys):
        if not keys:
            return []
        pages = self.read([{"schema": schema, "key": point_key(key)} for key in keys])
        return [page["records"][0] if page["records"] else None for page in pages]

    def write_record(self, schema, key, fields, previous):
        written = self.write([record_mutation(schema, key, fields, previous)])
        return {"revision": written["revisions"][0]}

    def verify_contact(self, path, expected_key):
        # `share verify-contact` canonicalizes `--data-dir` before inspecting
        # the contact file, even though it never opens the identity home. Run
        # it against an app-accessible scratch dir so macOS Seatbelt does not
        # deny <home>.
        with self.scratch() as directory:
            result = subprocess.run(
                [str(self.executable), "--data-dir", str(Path(directory).resolve()),
                 "share", "verify-contact", str(path), "--recipient-key", expected_key],
                capture_output=True, text=True, timeout=20,
            )
        if result.returncode:
            raise PeopleError(result.stderr.strip() or "LastDB share failed")
        return json.loads(result.stdout)

    def verify_saved_contact(self, code, expected_key):
        with self.scratch() as directory:
            path = Path(directory) / "recipient.contact"
            path.write_text(code, encoding="ascii")
            return self.verify_contact(path, expected_key)

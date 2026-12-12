"""People's connection to a local LastDB.

Every request and reply is a type of the strict LastDB API contract (app API
version 2). Record reads and writes use `POST /v1/read` and `POST /v1/write`.
Named databases and sharing use `POST /v1/x/databases`. The installer places
the schemas in `lastdb-app.json`. People does not declare those while it runs.

The launcher sets `LASTDB_SOCKET_PATH` to the app socket and `LASTDB_APP` to
the app id. The app id is sent as `X-LastDB-App` on `/v1/` calls. Without
them, People asks `lastdb status --json` for the home's owner socket (key
`socket`) and sends no app id header.
`declare_schema` sends the catalog `app_id` on either socket. A refusal at any
status is the contract `ErrorEnvelope`.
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

# The node speaks exactly one version of each; there is no supported range.
API_VERSION = 65
APP_API_VERSION = 2


class PeopleError(Exception):
    pass


class LastDBError(PeopleError):
    """A contract `ErrorEnvelope`: `code`, `message`, and optional `index`, `reason`, `detail`."""

    def __init__(self, method, path, status, body, retry_after=None):
        self.method, self.path = method, path
        self.status = status
        self.body = body
        error = body.get("error") if isinstance(body, dict) else None
        if not isinstance(error, dict):
            error = {}
        self.code = error.get("code") if isinstance(error.get("code"), str) else None
        message = error.get("message")
        self.detail = message if isinstance(message, str) and message else "request failed"
        self.index = error.get("index")
        self.reason = error.get("reason")
        self.error_detail = error.get("detail") if isinstance(error.get("detail"), dict) else None
        # Seconds from Retry-After, or from the detail's retry_after_ms. None means no hint.
        self.retry_after = retry_after
        super().__init__(f"{method} {path} returned HTTP {status} ({self.detail})")


# Signed-history grant and relay calls on POST /v1/x/databases. The node owns
# the enrollment wait. No cloud account is HTTP 409 no_cloud_account and is
# final. An unconfirmed signed entry, and a first snapshot that is still
# unpublished, are HTTP 503 busy; the message names which.
CHAIN_UNCONFIRMED = "signed grant was not confirmed"
FIRST_SNAPSHOT_MESSAGE = "this database must publish its first snapshot before signing authority entries"
BUSY = "busy"


def no_cloud_account(error):
    """HTTP 409 no_cloud_account. This node has no cloud account. Do not retry."""
    return isinstance(error, LastDBError) and error.status == 409 and error.code == "no_cloud_account"


def chain_unconfirmed(error):
    """HTTP 503. The signed chain answer could not be confirmed."""
    return (isinstance(error, LastDBError) and error.status == 503
            and (error.code == "share_configuration_unconfirmed" or error.detail == CHAIN_UNCONFIRMED))


def first_snapshot_pending(error):
    """HTTP 503 busy: the grant has to wait for the database's first snapshot."""
    return (isinstance(error, LastDBError) and error.status == 503 and error.code == BUSY
            and error.detail == FIRST_SNAPSHOT_MESSAGE)


def grant_busy(error):
    """HTTP 503 code busy from the databases grant path. Retry it."""
    return (isinstance(error, LastDBError) and error.status == 503
            and error.code == BUSY and error.path == "/v1/x/databases")


def retry_after_seconds(header, body):
    """Seconds to wait, from a Retry-After header or the error detail's retry_after_ms."""
    if isinstance(header, str) and header.strip().isdigit():
        return int(header.strip())
    error = body.get("error") if isinstance(body, dict) else None
    detail = error.get("detail") if isinstance(error, dict) else None
    millis = detail.get("retry_after_ms") if isinstance(detail, dict) else None
    if type(millis) is int and millis >= 0:
        return (millis + 999) // 1000
    return None


def raise_chain_refusal(error):
    """Raise a signed-history refusal. People does not wait.

    A first snapshot that is still pending, and any other HTTP 503 except an
    unconfirmed chain write, tells the user to run the same command again. An
    unconfirmed refusal is raised unchanged. Every other status, including no
    cloud account, is raised unchanged.
    """
    if first_snapshot_pending(error):
        raise PeopleError("the database must publish its first snapshot before signing authority entries; "
                          "run the same command again") from error
    if not isinstance(error, LastDBError) or error.status != 503 or chain_unconfirmed(error):
        raise error
    detail = error.detail.rstrip(".") if error.detail else "the grant call failed"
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
    if set(item) == {"error"}:
        # One read's own ErrorEnvelope inside a 200 ReadReply.
        raise LastDBError("POST", "/v1/read", 200, item)
    cursor = item.get("next_cursor")
    if cursor is not None and not isinstance(cursor, str):
        raise PeopleError("LastDB returned an invalid read cursor")
    if set(item) == {"records", "next_cursor"} and isinstance(item["records"], list):
        return {"records": [record_row(row) for row in item["records"]], "next_cursor": cursor}
    if set(item) == {"keys", "next_cursor"} and isinstance(item["keys"], list):
        return {"keys": item["keys"], "next_cursor": cursor}
    raise PeopleError("LastDB returned a read result that is not a ReadRecordsPage or ReadKeysPage")


def record_row(record):
    """A contract `Record`: key, revision, record, file, inline_file, optional created_by/updated_by."""
    if not isinstance(record, dict) or not {"key", "revision", "record", "file", "inline_file"} <= set(record):
        raise PeopleError("LastDB returned an invalid record")
    fields, revision = record["record"], record["revision"]
    if not isinstance(fields, dict) or not isinstance(revision, str) or not revision:
        raise PeopleError("LastDB returned an invalid record")
    row = {"fields": fields, "revision": revision, "key": record["key"], "file": record["file"]}
    # The node sets these. A missing member stays omitted. Null is not a value.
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
        """Read only the contract VersionReply on the selected socket. The version must match exactly."""
        with closing(LocalConnection(self.socket, timeout=5)) as connection:
            connection.request("GET", "/api/version", headers={"X-LastDB-Client": "people"})
            response = connection.getresponse()
            raw = response.read(16385)
            status = response.status
        if status != 200 or len(raw) > 16384:
            raise PeopleError("could not verify the LastDB API version; start a compatible LastDB node and retry")
        try:
            version = json.loads(raw)
        except ValueError:
            raise PeopleError("LastDB returned an invalid VersionReply") from None
        if not isinstance(version, dict) or version.get("ok") is not True:
            raise PeopleError("LastDB returned an invalid VersionReply")
        current, app_api = version.get("api_version"), version.get("app_api_version")
        if type(current) is not int or type(app_api) is not int:
            raise PeopleError("LastDB returned an invalid VersionReply")
        if (current, app_api) != (API_VERSION, APP_API_VERSION):
            raise PeopleError(f"People requires LastDB API {API_VERSION} and app API {APP_API_VERSION}; "
                              f"this node speaks API {current} and app API {app_api}. "
                              "Upgrade LastDB and People to matching releases")
        extensions = version.get("extensions")
        if not isinstance(extensions, list) or "mailbox" not in extensions:
            raise PeopleError("People requires the LastDB mailbox app extension")
        return {"ready": True, "apiVersion": current, "appApiVersion": app_api}

    def state_dir(self):
        """People's own files. The launcher names this directory in LASTDB_APP_DATA."""
        configured = os.environ.get("LASTDB_APP_DATA")
        return Path(configured) if configured else self.home

    def scratch(self):
        root = os.environ.get("LASTDB_APP_DATA")
        return tempfile.TemporaryDirectory(prefix="people-contact-", dir=root or None)

    def call(self, method, path, body=None, *, request_id=None, expect_ok=True, statuses=(200,)):
        """One contract exchange. A reply outside `statuses` is an ErrorEnvelope and raises LastDBError.

        `expect_ok` requires the `ok: true` member that owner, databases and mailbox replies carry;
        ReadReply and WriteResult have no `ok`.
        """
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
        if status not in statuses:
            raise LastDBError(method, path, status, result,
                              retry_after=retry_after_seconds(retry_after, result))
        if not isinstance(result, dict) or (expect_ok and result.get("ok") is not True):
            raise PeopleError(f"LastDB returned an invalid reply to {method} {path}")
        return result

    def databases(self, action, **fields):
        """One `POST /v1/x/databases` action: a `DatabasesRequest` in, a `DatabasesReply` out.

        A refusal becomes LastDBError. `request_id` is the Idempotency-Key header.
        """
        request_id = fields.pop("request_id", None)
        body = {"action": action}
        body.update({key: value for key, value in fields.items() if value is not None})
        return self.call("POST", "/v1/x/databases", body, request_id=request_id)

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
        # 200 WriteResult only: People writes where its key may write directly. A 202
        # WritePending (a proposal) is not a write People made.
        body = self.call("POST", "/v1/write", {"mutations": mutations}, expect_ok=False)
        revisions = body.get("revisions")
        if (body.get("status") != "applied" or body.get("written") != len(mutations)
                or not isinstance(revisions, list)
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

"""People's connection to a local LastDB through the generated app API client."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
from lastdb_app_python import APP_API_VERSION, ApiError, ContractError, TransportError, connect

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
        self.retryable = error.get("retryable") is True
        self.error_detail = error.get("detail") if isinstance(error.get("detail"), dict) else None
        # Seconds from Retry-After, or from the error's retry_after_ms. None means no hint.
        self.retry_after = retry_after
        super().__init__(f"{method} {path} returned HTTP {status} ({self.detail})")


# Signed-history grant and relay calls on the `databases` app operation. The node owns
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
    """HTTP 503 code busy from the databases grant operation. Retry it."""
    return (isinstance(error, LastDBError) and error.status == 503
            and error.code == BUSY and error.path == "/app/v6/x/databases")


def retry_after_seconds(header, body):
    """Seconds to wait, from a Retry-After header or the error's retry_after_ms."""
    if isinstance(header, str) and header.strip().isdigit():
        return int(header.strip())
    error = body.get("error") if isinstance(body, dict) else None
    millis = error.get("retry_after_ms") if isinstance(error, dict) else None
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
    """Translate a contract-validated ReadResult into People's record view."""
    if item.get("kind") == "error":
        raise LastDBError("POST", "/app/v6/read", 200, item)
    cursor = item.get("next_cursor")
    if item.get("kind") == "records":
        return {"records": [record_row(row) for row in item["records"]], "next_cursor": cursor}
    if item.get("kind") == "keys":
        return {"keys": item["keys"], "next_cursor": cursor}
    raise PeopleError("LastDB returned an unsupported read result")


def record_row(record):
    """Map a contract `Record` to People's internal field names."""
    row = {"fields": record["record"], "revision": record["revision"],
           "key": record["key"], "file": record["file"], "inline_file": record["inline_file"]}
    for name in ("created_by", "updated_by"):
        if name in record:
            row[name] = record[name]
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
        self._client = None

    @property
    def socket(self):
        """The launcher's socket, else the owner socket `lastdb status` names. Asked once."""
        if self._socket is None:
            self._socket = node_sockets(self.executable, self.home)[0]
        return self._socket

    @socket.setter
    def socket(self, path):
        self._socket = Path(path)
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = connect(socket_path=str(self.socket), app_id=self.app_id or "people", timeout=95)
        return self._client

    def _call(self, operation_id, request=None, *, headers=None):
        try:
            return self.client.call(operation_id, request, headers=headers)
        except ApiError as error:
            retry_after = error.retry_after
            if retry_after is None:
                retry_after = retry_after_seconds(None, error.envelope)
            raise LastDBError(error.method, error.path, error.status, error.envelope,
                              retry_after=retry_after) from error
        except (ContractError, TransportError) as error:
            raise PeopleError(f"LastDB {operation_id} failed ({error})") from error

    def check_compatibility(self):
        try:
            version = self.client.check_version()
        except ApiError as error:
            raise LastDBError(error.method, error.path, error.status, error.envelope,
                              retry_after=error.retry_after) from error
        except (ContractError, TransportError) as error:
            raise PeopleError(f"People requires a LastDB node that speaks app API {APP_API_VERSION} ({error})") from error
        app_api = version["app_api_version"]
        extensions = version["extensions"]
        if "mailbox" not in extensions:
            raise PeopleError("People requires the LastDB mailbox app extension")
        return {"ready": True, "appApiVersion": app_api}

    def state_dir(self):
        """People's own files. The launcher names this directory in LASTDB_APP_DATA."""
        configured = os.environ.get("LASTDB_APP_DATA")
        return Path(configured) if configured else self.home

    def call(self, operation_id, body=None, *, request_id=None):
        """Call one generated app operation by id; application code supplies no route path."""
        headers = {"X-LastDB-Client": "people"}
        if request_id is not None:
            headers["Idempotency-Key"] = request_id
        return self._call(operation_id, body, headers=headers)

    def databases(self, action, **fields):
        """One `databases` action: a `DatabasesRequest` in, a `DatabasesReply` out.

        A refusal becomes LastDBError. `request_id` is the Idempotency-Key header.
        """
        request_id = fields.pop("request_id", None)
        body = {"action": action}
        body.update({key: value for key, value in fields.items() if value is not None})
        return self.call("databases", body, request_id=request_id)

    def read(self, reads):
        if not reads:
            return []
        items = [dict(row, kind="range", range=dict(row["range"], kind="all"))
                 if "range" in row else dict(row, kind="key") for row in reads]
        results = []
        for start in range(0, len(items), 64):
            results.extend(self.call("read", {"reads": items[start:start + 64]})["results"])
        if len(results) != len(items):
            raise PeopleError("LastDB returned incomplete read results")
        return [read_result(item) for item in results]

    def write(self, mutations):
        if not mutations or len(mutations) > 1024:
            raise PeopleError("a write holds between 1 and 1024 mutations")
        # People requires an applied write; a pending proposal does not create its record.
        body = self.call("write", {"mutations": mutations})
        if body.get("status") != "applied":
            raise PeopleError("LastDB queued this write; People requires an applied write")
        return {"written": body["written"], "revisions": body["revisions"]}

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

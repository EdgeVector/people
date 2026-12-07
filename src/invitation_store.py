"""Private, durable People invitation journal, separate from shared databases."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from lastdb import PeopleError
from mailbox import checked_hex


MAX_OPERATIONS = 1000
MAX_RECORD_BYTES = 512 * 1024


def operation_id(value=None):
    value = value or str(uuid.uuid4())
    try:
        parsed = uuid.UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise PeopleError("use a canonical UUID for the invitation operation") from None
    if parsed.int == 0 or str(parsed) != value:
        raise PeopleError("use a canonical UUID for the invitation operation")
    return value


class Journal:
    def __init__(self, node):
        # Multiple dev nodes may use one installed app tree. Keep their private
        # operation journals separate; another node must never process this one.
        scope = hashlib.sha256(str(node.home).encode()).hexdigest()
        self.root = node.state_dir() / "invitations-v1" / scope
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def path(self, operation):
        return self.root / f"{operation_id(operation)}.json"

    @contextmanager
    def locked(self, operation):
        path = self.root / f"{operation_id(operation)}.lock"
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    @contextmanager
    def join_locked(self, invite_id):
        path = self.root / f"join-{checked_hex(invite_id, 'invite identity')}.lock"
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(descriptor, "a") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield

    def load(self, operation):
        path = self.path(operation)
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_RECORD_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > MAX_RECORD_BYTES:
            raise PeopleError("invitation journal exceeds its size limit")
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise PeopleError("invitation journal is invalid; refusing recovery") from None
        if not isinstance(value, dict) or value.get("operationId") != operation:
            raise PeopleError("invitation journal identity differs; refusing recovery")
        return value

    def save(self, state):
        path = self.path(state["operationId"])
        raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > MAX_RECORD_BYTES:
            raise PeopleError("invitation journal exceeds its size limit")
        if not path.exists() and len(self.operations()) >= MAX_OPERATIONS:
            raise PeopleError("invitation journal is full; retain existing recovery state")
        descriptor, temporary = tempfile.mkstemp(prefix=".writing-", dir=self.root)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            folder = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        finally:
            if Path(temporary).exists():
                os.unlink(temporary)

    def operations(self):
        # One bounded directory of this app's own operation files; no workspace walk.
        result = []
        for path in self.root.iterdir():
            if path.suffix == ".json":
                result.append(operation_id(path.stem))
                if len(result) > MAX_OPERATIONS:
                    raise PeopleError("invitation journal has too many operations")
        return sorted(result)

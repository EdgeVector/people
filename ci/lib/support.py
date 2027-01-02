#!/usr/bin/env python3
"""Private, bounded I/O and the two-node run for the DEV checks.

Carried from LastDB's scripts/cloud_backup/support.py.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

import http.client

from harness import summary_line


CHUNK = 1024 * 1024
# The saved cloud credentials of a LastDB home (CLOUD_CREDENTIALS_FILE in lastdb_node).
CREDENTIALS_FILE = "cloud-credentials.json"


# A long base64 or hex token can be a key, a phrase payload, or an invitation.
# A node key is exactly 64 lowercase hex characters and is public in recipe output.
SECRET_TOKEN = re.compile(r"[A-Za-z0-9+/_=-]{40,}")
NODE_KEY = re.compile(r"[0-9a-f]{64}\Z")


class OperationError(Exception):
    """An error code. Command text is attached only so failure() can redact it."""

    def __init__(self, code, service_field=None, *, cli_refusal=None, socket_refusal=None,
                 command_output=None):
        super().__init__(code)
        self.service_field = service_field
        self.cli_refusal = cli_refusal
        self.socket_refusal = socket_refusal
        self.command_output = command_output


def redact_secrets(text):
    """Replace a long token. A node key is public and stays."""
    def keep(match):
        token = match.group(0)
        return token if NODE_KEY.fullmatch(token) else "[redacted]"

    return SECRET_TOKEN.sub(keep, text)


def redact_command_text(text, limit=600):
    """Drop long tokens, then keep the tail. A cut token must not leave a short secret."""
    return redact_secrets(text)[-limit:]


def failure(error):
    """The public failure fields of one error; the code stays the compared value."""
    value = {"failure": str(error)}
    if error.service_field is not None:
        value["service_field"] = error.service_field
    if error.cli_refusal is not None:
        value["cli_refusal"] = error.cli_refusal
    if error.socket_refusal is not None:
        value["socket_refusal"] = error.socket_refusal
    output = error.command_output
    if output is not None:
        stderr, stdout = output
        raw = stderr if stderr else stdout
        # people-direct appends daemon lines and database sync errors after this marker.
        # Other recipes stay on the short tail.
        # Direct evidence keeps the full dump. Other recipes keep enough for a
        # relay status+body and a raw sharing-status JSON (previously 600).
        # Grant-403 lines carry the full relay grant JSON; keep a longer tail.
        if isinstance(raw, str) and "\ndirect-logs\n" in raw:
            limit = 65536
        elif isinstance(raw, str) and "grant-403 " in raw:
            limit = 8000
        else:
            limit = 2000
        value["detail"] = redact_command_text(raw, limit)
    return value


def require(condition, code, detail=None):
    if not condition:
        raise OperationError(code, command_output=(detail, "") if detail else None)


def pairs(items):
    result = {}
    for key, value in items:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def decode_json(raw):
    def reject(_value):
        raise OperationError("nonfinite_json")

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=reject)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise OperationError("invalid_json") from error


def stable(before, after):
    return (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) == (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    )


def private_file(path, hardlinks=False):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        metadata = os.fstat(descriptor)
        require(
            stat.S_ISREG(metadata.st_mode)
            and metadata.st_uid == os.getuid()
            and metadata.st_mode & 0o077 == 0
            and (metadata.st_nlink >= 1 if hardlinks else metadata.st_nlink == 1),
            "private_file",
        )
        return os.fdopen(descriptor, "rb"), metadata
    except BaseException:
        os.close(descriptor)
        raise


def read_json(path, max_bytes=262144):
    stream, before = private_file(Path(path))
    with stream:
        require(before.st_size <= max_bytes, "json_size")
        raw = stream.read(max_bytes + 1)
        require(len(raw) <= max_bytes and stable(before, os.fstat(stream.fileno())), "json_changed")
    return decode_json(raw)


def _unwrap_dev_environments(value):
    require(isinstance(value, dict), "dev_environments_json")
    environments = value.get("environments")
    if isinstance(environments, dict):
        dev = environments.get("dev")
        if isinstance(dev, dict):
            return dev
    return value


def _dev_environments_file(environ):
    xdg = (environ.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg) / "lastdb/dev-environments.json"
    home = (environ.get("HOME") or "").strip()
    return Path(home) / ".config/lastdb/dev-environments.json" if home else None


def dev_environments(env=None):
    """Resolve DEV endpoints from env var, local config file, or LastDB source fallback."""
    environ = os.environ if env is None else env
    raw = (environ.get("LASTDB_DEV_ENVIRONMENTS_JSON") or "").strip()
    if raw:
        require(len(raw.encode("utf-8")) <= 65536, "dev_environments_size")
        return _unwrap_dev_environments(decode_json(raw))
    local_path = _dev_environments_file(environ)
    if local_path is not None and local_path.is_file():
        require(local_path.stat().st_size <= 65536, "dev_environments_size")
        return _unwrap_dev_environments(decode_json(local_path.read_bytes()))
    source = (environ.get("LASTDB_SOURCE") or "").strip()
    source_path = Path(source) / "lastdb_node/environments.json" if source else None
    if source_path is not None and source_path.is_file():
        require(source_path.stat().st_size <= 65536, "compiled_profile")
        environments = decode_json(source_path.read_bytes()).get("environments")
        if isinstance(environments, dict) and isinstance(environments.get("dev"), dict):
            return environments["dev"]
    raise OperationError("dev_environments_missing")


def environment_profile(name, env=None):
    if name == "dev":
        return dict(dev_environments(env))
    environ = os.environ if env is None else env
    source = (environ.get("LASTDB_SOURCE") or "").strip()
    path = Path(source) / "lastdb_node/environments.json" if source else None
    require(path is not None and path.is_file() and path.stat().st_size <= 65536, "lastdb_source_missing")
    environments = decode_json(path.read_bytes()).get("environments")
    require(isinstance(environments, dict) and isinstance(environments.get(name), dict), "environment_missing")
    return dict(environments[name])


def dev_endpoint():
    endpoint = environment_profile("dev").get("cloud_api")
    require(
        isinstance(endpoint, str)
        and re.fullmatch(r"https://[a-z0-9]+\.execute-api\.[a-z0-9-]+\.amazonaws\.com", endpoint),
        "compiled_dev_endpoint",
    )
    return endpoint


RUNNING = []


def wake_running():
    """Ask every running sharing node to look at Direct Sync now.

    Direct Sync waits up to ten minutes between idle looks. LastDB proofs
    POST /api/v2/cloud/wake on each poll. App reads do not do that.
    """
    for node in list(RUNNING):
        try:
            node.wake()
        except (OperationError, OSError, http.client.HTTPException):
            pass


@contextmanager
def running(node, *, remove_saved=False):
    try:
        node.start()
        RUNNING.append(node)
        yield
        node.stop(remove_saved=remove_saved)
    finally:
        if node in RUNNING:
            RUNNING.remove(node)
        node.cleanup_stop()


def retry(stage, command, complete, *, seconds=150):
    deadline = time.monotonic() + seconds
    last_error = None
    last_value = None
    while time.monotonic() < deadline:
        wake_running()
        try:
            result = command()
        except OperationError as error:
            last_error = error
        else:
            last_value = result
            if complete(result):
                return result
        time.sleep(2)
    detail = timeout_detail(last_error, last_value)
    raise OperationError(
        stage,
        cli_refusal=last_error.cli_refusal if last_error else None,
        socket_refusal=last_error.socket_refusal if last_error else None,
        command_output=detail if detail else (
            last_error.command_output if last_error else None),
    )


def timeout_detail(last_error, last_value):
    """Status + body for a timed-out wait. Secrets are redacted."""
    parts = []
    if last_error is not None:
        if last_error.socket_refusal:
            refusal = last_error.socket_refusal
            parts.append("socket=%s:%s" % (refusal.get("status"), refusal.get("error_head")
                                           or refusal.get("reason")))
        if last_error.cli_refusal:
            parts.append("cli=%s" % redact_command_text(str(last_error.cli_refusal), 200))
        if last_error.command_output:
            stderr, stdout = last_error.command_output
            raw = stderr if stderr else stdout
            if raw:
                parts.append(redact_command_text(str(raw), 400))
    if last_value is not None:
        if isinstance(last_value, dict) and isinstance(last_value.get("grant_403"), str):
            # Full relay grant JSON on its own line (not clipped into last=).
            parts.append(redact_secrets(last_value["grant_403"]))
        try:
            text = json.dumps(last_value, separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            text = str(last_value)
        parts.append("last=%s" % redact_command_text(text, 400))
    return ("\n".join(parts), "") if parts else None


def summary(message):
    summary_line(message, echo=False)


def accepted_ci():
    """True for main Actions, or a workflow_dispatch that names its LastDB source (any ref).

    pull_request events stay refused. The workflow sets LASTDB_SOURCE_COMMIT to the
    source commit of the LastDB release it downloaded. A workflow_dispatch from a PR
    branch is how that branch proves live DEV sharing before merge.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    if os.environ.get("GITHUB_REF") == "refs/heads/main":
        return True
    if os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch":
        return False
    sha = (os.environ.get("LASTDB_SOURCE_COMMIT") or "").strip().lower()
    return bool(re.fullmatch(r"[0-9a-f]{40}", sha))


def _run_two_node_operation(operation, allow_reference_relay, cloud_environment):
    from node import OwnedNode, Programs

    os.umask(0o077)
    parser = argparse.ArgumentParser(description=operation.__module__)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    if allow_reference_relay:
        parser.add_argument("--reference-relay", action="store_true")
    parser.set_defaults(reference_relay=False)
    args = parser.parse_args()
    if args.reference_relay:
        relay = os.environ.get("LASTDB_RELAY_URL", "")
        require(os.environ.get("GITHUB_ACTIONS") == "true" and relay == os.environ.get("RELAY_URL")
                and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", relay),
                "share_reference_relay_only")
    else:
        require(accepted_ci(), "share_accepted_ci_only")
        if cloud_environment == "prod":
            from people_app_environment import app_environment
            require(app_environment() == "prod", "app_prod_target_required")
        else:
            require(cloud_environment == "dev", "share_environment_invalid")
            dev_endpoint()
    programs = Programs(args.bin_dir.resolve(strict=True), args.version, dict(os.environ))
    with tempfile.TemporaryDirectory(prefix="ldb-share-", dir="/tmp") as temporary:
        root = Path(temporary).resolve()

        def fresh(name):
            # A new identity made offline. Nothing is shared with another run or
            # another leg: no account, API key or recovery phrase comes from a secret.
            home = root / name
            initialized = programs.command(
                None,
                ["admin", "backup", "init", "--into", str(home),
                 "--recovery-phrase-out", str(home / "recovery-phrase.txt"), "--json"],
                timeout=20,
            )
            return OwnedNode(home, programs, account=initialized["account_id"],
                             local_relay_publisher=args.reference_relay and name == "publisher")

        publisher, recipient = fresh("publisher"), fresh("recipient")
        with running(publisher, remove_saved=True), running(recipient):
            operation(programs, root, publisher, recipient)
    message = "Both generated daemons stopped cleanly and their temporary homes were removed."
    print(message, flush=True)
    summary(message)


def run_operation(operation, *, allow_reference_relay=False, cloud_environment="dev"):
    try:
        _run_two_node_operation(operation, allow_reference_relay, cloud_environment)
    except OperationError as error:
        print(json.dumps(failure(error)), flush=True)
        raise SystemExit(1) from None

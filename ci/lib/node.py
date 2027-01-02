#!/usr/bin/env python3
"""Run only the exact LastDB executable pair and own one Mini daemon.

Carried from LastDB's scripts/cloud_backup/node.py.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import time

from harness import (
    poll_until,
    stop_process,
    verify_shutdown_receipt,
)
from owner_api import call_path, require_app_api_compatible
from support import CHUNK, CREDENTIALS_FILE, OperationError, decode_json, read_json, require, stable


def command_words(command):
    """The subcommand words of a CLI call, without the binary, flags or values."""
    words, arguments = [], list(command[1:])
    while arguments and arguments[0] == "--data-dir":
        arguments = arguments[2:]
    for argument in arguments[:3]:
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", argument):
            break
        words.append(argument)
    return " ".join(words)


def error_head(message):
    """Leading static words of an error chain without ids, paths or numbers."""
    head = re.match(rb"[A-Za-z _:'-]{0,160}", message)[0].rstrip(b" :")
    return head.decode("ascii") or None


def cli_refusal(stderr, exit_code, command=None):
    """Project only closed source labels; never return a captured byte or path."""
    result = {"exit_code": exit_code, "reason": "unrecognized"}
    if command:
        result["command"] = command_words(command)
    lines = bytes(stderr).splitlines()
    if exit_code == -signal.SIGABRT:
        if b"fatal runtime error: stack overflow, aborting" in lines:
            return {**result, "reason": "rust_stack_overflow"}
        if b"LastDB panic" in lines:
            return {**result, "reason": "lastdb_panic"}
    errors = [line[len(b"error: "):] for line in lines if line.startswith(b"error: ")]
    if len(errors) != 1:
        return result
    message = errors[0]
    result["error_head"] = error_head(message)
    routed = re.match(rb"(/api/[a-z0-9/-]{1,64}) returned HTTP/1\.1 ([0-9]{3})[^:]*: (.*)", message)
    if routed:
        result["route"] = routed[1].decode("ascii")
        result["http_status"] = int(routed[2])
        try:
            body = decode_json(routed[3])
        except OperationError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        detail = error.get("message") if isinstance(error, dict) else None
        text = detail.encode() if isinstance(detail, str) else routed[3] if body is None else b""
        result["error_head"] = error_head(text)
    return result


def execute(command, environment, input_bytes=None, timeout=120):
    process = subprocess.Popen(command, env=environment, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               start_new_session=True)
    output = {"stdout": bytearray(), "stderr": bytearray()}
    limits = {"stdout": 4 * CHUNK, "stderr": 65536}
    deadline = time.monotonic() + timeout
    try:
        require(input_bytes is None or len(input_bytes) <= 4096, "stdin_size")
        if input_bytes:
            process.stdin.write(input_bytes)
        process.stdin.close()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, "stdout")
            selector.register(process.stderr, selectors.EVENT_READ, "stderr")
            while selector.get_map():
                require(time.monotonic() < deadline, "cli_deadline")
                for key, _mask in selector.select(min(0.25, max(0, deadline - time.monotonic()))):
                    block = os.read(key.fileobj.fileno(), 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                    else:
                        target = output[key.data]
                        require(len(target) + len(block) <= limits[key.data], "cli_output_size")
                        target.extend(block)
        process.wait(timeout=max(0.1, deadline - time.monotonic()))
        if process.returncode != 0:
            raise OperationError("product_cli_refused",
                                 cli_refusal=cli_refusal(output["stderr"], process.returncode, command))
        return bytes(output["stdout"])
    except subprocess.TimeoutExpired as error:
        raise OperationError("cli_deadline") from error
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=10)
        process.stdout.close()
        process.stderr.close()
        if not process.stdin.closed:
            process.stdin.close()


def executable(path):
    require(not path.is_symlink(), "binary_symlink")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    value = hashlib.sha256()
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_mode & 0o111
                and 0 < before.st_size <= 512 * CHUNK, "binary_file")
        for block in iter(lambda: stream.read(CHUNK), b""):
            value.update(block)
        require(stable(before, os.fstat(stream.fileno())), "binary_changed")
    return {"sha256": value.hexdigest(), "bytes": before.st_size}


class Programs:
    def __init__(self, directory, version, environment):
        require(directory.is_absolute() and directory.resolve() == directory
                and directory.is_dir(), "binary_directory")
        self.directory, self.version, self.environment = directory, version, environment
        self.identities = {}
        # app-ci-rules-ok: Check the CLI and daemon versions and hashes together before boot.
        for name in ("lastdb", "lastdbd"):
            path = directory / name
            self.identities[name] = executable(path)
            raw = execute([str(path), "--version"], environment, timeout=20)
            require(raw.decode("utf-8").strip() == f"{name} {version}", "binary_version")

    def verify(self):
        for name, identity in self.identities.items():
            require(executable(self.directory / name) == identity, "binary_pair_changed")

    def command(self, home, arguments, input_bytes=None, extra=None, timeout=120):
        self.verify()
        environment = dict(self.environment)
        environment.update(extra or {})
        command = [str(self.directory / "lastdb")]
        if home is not None:
            command.extend(("--data-dir", str(home)))
        command.extend(arguments)
        return decode_json(execute(command, environment, input_bytes, timeout))

    def sockets(self, home):
        """The owner and app sockets `lastdb status --json` names for `home`.

        The command prints the paths whether or not the node runs and exits 1
        when it is stopped, so its exit status is not checked.
        """
        self.verify()
        result = subprocess.run(
            [str(self.directory / "lastdb"), "--data-dir", str(home), "status", "--json", "--timeout", "5"],
            env=self.environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        )
        report = decode_json(result.stdout)
        paths = [report.get(key) for key in ("socket", "app_socket")]
        require(all(isinstance(path, str) and path for path in paths), "status_socket")
        return Path(paths[0]), Path(paths[1])


# An older LastDB source has no process launcher. Keep the lifecycle recipe
# working there; a newer source shares its launcher with the SDK.
def sdk_processes():
    source = os.environ.get("LASTDB_SOURCE")
    if not source or not (Path(source) / "scripts/dev/processes.py").is_file():
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("lastdb_dev_processes", Path(source) / "scripts/dev/processes.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SDK_PROCESSES = sdk_processes()


class OwnedNode:
    def __init__(self, home, programs, account, *, isolated_copy=False,
                 keep_saved_credentials=False, local_relay_publisher=False):
        self.local_relay_publisher = local_relay_publisher
        self.home, self.programs = home, programs
        require(type(keep_saved_credentials) is bool, "keep_saved_credentials_flag")
        self.keep_saved_credentials = keep_saved_credentials
        require(isinstance(account, str) and len(account) == 32 and all(c in "0123456789abcdef" for c in account),
                "owned_account")
        self.account = account
        require_app_api_compatible()
        self.socket, self.app_socket = programs.sockets(home)
        self.process, self.start_ms, self.instance_id = None, None, None
        self.daemon_log = None
        self.clean_stops, self.forced = 0, False
        self.isolated_copy = isolated_copy
        require(max(len(str(path).encode()) for path in (self.socket, self.app_socket)) + len(".tmp") < 104,
                "socket_path_size")

    def call(self, path, body=None):
        return call_path(
            self.socket, "GET" if body is None else "POST", path, body,
            headers={"X-LastDB-Client": "cloud-backup-ci"}, timeout=30,
        )

    def wake(self):
        """Ask Direct Sync to look now. LastDB proofs POST /api/v2/cloud/wake."""
        return call_path(
            self.socket, "POST", "/api/v2/cloud/wake", None,
            headers={"X-LastDB-Client": "cloud-backup-ci"}, timeout=30,
        )

    def offline(self):
        if not self.keep_saved_credentials:
            require(not os.path.lexists(self.home / CREDENTIALS_FILE), "restored_home_cloud_off")

    def disconnect(self, *, remove_saved=False):
        if remove_saved:
            (self.home / CREDENTIALS_FILE).unlink(missing_ok=True)

    def daemon_log_path(self):
        """people-direct sets PEOPLE_DIRECT_DAEMON_LOG. Other recipes leave stderr discarded."""
        name = os.environ.get("PEOPLE_DIRECT_DAEMON_LOG", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", name):
            return None
        return self.home / name

    def open_daemon_log(self):
        path = self.daemon_log_path()
        if path is None:
            return None
        try:
            if path.is_symlink():
                raise OperationError("daemon_log")
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        except OperationError:
            raise
        except OSError:
            raise OperationError("daemon_log") from None
        return os.fdopen(descriptor, "ab", buffering=0)

    def close_daemon_log(self):
        log = self.daemon_log
        self.daemon_log = None
        if log is None:
            return
        try:
            log.close()
        except OSError:
            return

    def boot_daemon(self):
        """Start this participant on its own home. Only people-direct requests an output file."""
        self.close_daemon_log()
        environment = dict(
            self.programs.environment,
            LASTDB_ISOLATED_COPY="1" if self.isolated_copy else "0",
            LASTDB_TTL_SWEEP="0",
        )
        relay = environment.get("LASTDB_RELAY_URL") or ""
        if self.local_relay_publisher or relay.startswith("http://127.0.0.1:"):
            environment["LASTDB_ENV"] = "dev"
            environment["LASTDB_TELEMETRY"] = "off"
            environment["LASTDB_DEV_LOCAL_RELAY"] = "1"
        self.daemon_log = self.open_daemon_log()
        # Standard output goes to the same file: the node says there when it restarts in place.
        output = subprocess.DEVNULL if self.daemon_log is None else self.daemon_log
        try:
            # app-ci-rules-ok: Sharing requires independent homes, relay settings and restarts for each participant.
            argv = [str(self.programs.directory / "lastdbd"), "--data-dir", str(self.home)]
            if SDK_PROCESSES is not None:
                return SDK_PROCESSES.launch_process(argv, environment, output, detached=True)
            return subprocess.Popen(
                argv,
                env=environment, stdin=subprocess.DEVNULL, stdout=output,
                stderr=output, start_new_session=True,
            )
        except BaseException:
            self.close_daemon_log()
            raise

    def start(self):
        require(self.process is None and not self.socket.exists(), "owned_boot_state")
        self.offline()
        self.programs.verify()
        self.process = self.boot_daemon()

        def check_boot():
            require(self.process.poll() is None, "daemon_start_exit")
            if not self.socket.exists():
                return False
            try:
                return self.health()
            except (OSError, http.client.HTTPException):
                return False

        poll_until(120, check_boot, interval=0.2, timeout_error=OperationError("daemon_start_deadline"))
        self.place_people_schemas()

    def place_people_schemas(self):
        """Place each manifest schema on the owner socket, as the installer does.

        The declare route stores the name as `<app_id>/<local>`. The request is
        the contract `AppDeclareSchemaRequest`; retention, if a schema has it,
        sits beside `schema`. People does not declare schemas.
        """
        manifest_path = Path(__file__).resolve().parents[2] / "lastdb-app.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for schema in manifest["schemas"]:
            body = dict(schema)
            retention = body.pop("retention", None)
            request = {"app_id": manifest["app_id"], "schema": body}
            if retention is not None:
                request["retention"] = retention
            self.call("/api/v2/apps/declare-schema", request)

    def health(self):
        paths = ("/api/v2/health", "/api/v2/system/identity", "/api/v2/status", "/api/v2/system/boot", "/api/v2/db/storage")
        with ThreadPoolExecutor(max_workers=len(paths)) as pool:
            health, identity, status, boot, native = list(pool.map(self.call, paths))
        require(self.process is not None and self.process.poll() is None, "daemon_health_exit")
        instance = health["instance_id"]
        prefix = str(self.process.pid) + "-"
        require(health["status"] == "ok" and isinstance(instance, str) and instance.startswith(prefix)
                and instance[len(prefix):].isdigit() and int(instance[len(prefix):]) > 0
                and self.instance_id in (None, instance), "daemon_health_instance")
        require(identity["user_hash"] == self.account and status["status"]["build"]["version"] == self.programs.version
                and boot["pid"] == self.process.pid and boot["build"] == self.programs.version, "daemon_identity")
        start = boot["process_start_ms"]
        require(type(start) is int and start > 0 and start % 1000 == 0 and self.start_ms in (None, start)
                and status["status"]["process_start_ms"] == start, "daemon_start_identity")
        self.start_ms, self.instance_id = start, instance
        require(native["native_disk"]["writer_failed"] is False, "daemon_native_health")
        self.offline()
        return True

    def stop(self, *, remove_saved=False):
        if self.process is None:
            self.close_daemon_log()
            return
        try:
            self._stop_process(remove_saved=remove_saved)
        finally:
            self.close_daemon_log()

    def _stop_process(self, *, remove_saved):
        process = self.process
        if process.poll() is None:
            boot = self.call("/api/v2/system/boot")
            # A node that restarts itself in place keeps both: its process id and its start time.
            require(boot["pid"] == process.pid and boot["process_start_ms"] == self.start_ms, "daemon_stop_identity")
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=210)
            except subprocess.TimeoutExpired as error:
                raise OperationError("daemon_clean_stop_deadline") from error
        require(process.returncode == 0 and self.start_ms is not None, "daemon_clean_exit")
        receipt = read_json(self.home / ".shutdown_flush_ready", 4096)
        # The owner API reports milliseconds. The shutdown receipt records Unix seconds.
        require(verify_shutdown_receipt(receipt, process.pid, self.start_ms // 1000) and receipt.get("version") == 1,
                "daemon_flush_receipt")
        require(not self.socket.exists()
                and not (self.home / "current-session.json").exists(),
                "daemon_shutdown_complete")
        self.process, self.start_ms, self.instance_id = None, None, None
        self.clean_stops += 1
        self.disconnect(remove_saved=remove_saved)
        self.offline()

    def cleanup_stop(self):
        if self.process is None:
            self.close_daemon_log()
            return
        self.forced = stop_process(self.process, timeout=210, kill_timeout=10) or self.forced
        self.process = None
        self.disconnect()
        self.close_daemon_log()

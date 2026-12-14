"""Adapter for the released LastDB app and owner API contract."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, unquote

from harness import UnixConnection
from support import CHUNK, OperationError


def contract():
    """Load the strict contract generated from the workflow's exact LastDB source pin."""
    source = Path(os.environ.get("LASTDB_SOURCE", ""))
    require_app_api_compatible(source)
    module_path = source / "scripts" / "lib" / "lastdb_contract.py"
    if not module_path.is_file():
        raise OperationError("lastdb_owner_contract_missing")
    module_dir = str(module_path.parent)
    if module_dir not in sys.path:
        sys.path.insert(0, module_dir)
    importlib.invalidate_caches()
    return importlib.import_module("lastdb_contract")


def require_app_api_compatible(source=None):
    """Reject a release without the app contract People declares before socket I/O."""
    source = source or Path(os.environ.get("LASTDB_SOURCE", ""))
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / "lastdb-app.json").read_text(encoding="utf-8"))
    snapshot_path = source / "contracts" / "snapshots" / "lastdb-app-api.openapi.json"
    if not snapshot_path.is_file():
        raise OperationError("lastdb_app_api_snapshot_missing")
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    expected = manifest.get("app_api_version")
    actual = snapshot.get("x-lastdb-app-api-version")
    if type(expected) is not int or type(actual) is not int or actual != expected:
        raise OperationError("lastdb_app_api_version_unsupported")


def _send(socket_path, method, path, body, headers, timeout):
    payload = body
    if payload is not None and not isinstance(payload, (bytes, bytearray)):
        payload = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request_headers = dict(headers or {})
    if payload is not None:
        request_headers.setdefault("Content-Type", "application/json")
    connection = UnixConnection(socket_path, timeout=timeout)
    try:
        connection.request(method, path, payload, request_headers)
        response = connection.getresponse()
        raw = response.read(4 * CHUNK + 1)
        if len(raw) > 4 * CHUNK:
            raise OperationError("socket_json_size")
        reply_headers = {name.lower(): value for name, value in response.getheaders()}
        return response.status, raw, reply_headers
    finally:
        connection.close()


def _path_params(route, path):
    names = route["path_params"]
    pattern = re.escape(route["path"])
    for name in names:
        pattern = pattern.replace(re.escape("{" + name + "}"), f"(?P<{name}>[^/]+)")
    match = re.fullmatch(pattern, path)
    if not match:
        raise contract().ContractError(f"path does not match {route['path']!r}")
    return {name: unquote(value) for name, value in match.groupdict().items()}


def _query_params(generated, operation_id, query_string):
    if not query_string:
        return None
    route = generated.route(operation_id)
    query = {}
    for name, value in parse_qsl(query_string, keep_blank_values=True):
        if name in query:
            raise generated.ContractError(f"{operation_id}: duplicate query parameter {name!r}")
        schema = route["query"].get(name, {})
        kind = schema.get("type")
        if kind == "boolean":
            if value.lower() not in ("true", "false"):
                raise generated.ContractError(f"{operation_id}: invalid boolean query parameter {name!r}")
            query[name] = value.lower() == "true"
        elif kind == "integer":
            try:
                query[name] = int(value)
            except ValueError as error:
                raise generated.ContractError(
                    f"{operation_id}: invalid integer query parameter {name!r}") from error
        elif kind == "number":
            try:
                query[name] = float(value)
            except ValueError as error:
                raise generated.ContractError(
                    f"{operation_id}: invalid number query parameter {name!r}") from error
        else:
            query[name] = value
    return query


def exchange_path(socket_path, method, path, body=None, *, headers=None, timeout=30, check=True):
    """Send an operation selected by method and path; the pin validates both messages."""
    generated = contract()
    operation_id = generated.operation_for(method, path)
    route = generated.route(operation_id)
    route_path, _separator, query_string = path.partition("?")
    path_params = _path_params(route, route_path)
    query = _query_params(generated, operation_id, query_string)
    allowed_headers = {name.lower() for name in route["headers"]} | {"content-type", "x-lastdb-client"}
    for name in headers or {}:
        if name.lower() not in allowed_headers:
            raise generated.ContractError(f"{operation_id}: header {name} is not in the contract")
    if check:
        generated.check_request(operation_id, body)
    target = generated.url(operation_id, path_params, query)
    status, raw, reply_headers = _send(socket_path, method, target, body, headers, timeout)
    try:
        reply = json.loads(raw)
    except ValueError as error:
        raise generated.ContractError(f"{operation_id}: HTTP {status} reply is not JSON") from error
    generated.check_reply(operation_id, status, reply, body)
    return operation_id, status, reply, raw, reply_headers


def call_path(socket_path, method, path, body=None, *, headers=None, timeout=30):
    operation_id, status, reply, _raw, _headers = exchange_path(
        socket_path, method, path, body, headers=headers, timeout=timeout)
    if status >= 400:
        error = reply.get("error") if isinstance(reply, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise OperationError("socket_http_status", socket_refusal={
            "operation": operation_id, "status": status,
            "reason": code if isinstance(code, str) else "unrecognized",
        })
    return reply


def call_operation(socket_path, operation_id, request=None, *, expected_status=200, headers=None, timeout=30):
    generated = contract()
    route = generated.route(operation_id)
    if route["path_params"]:
        raise generated.ContractError(f"{operation_id}: operation call requires path parameters")
    _operation, status, reply, _raw, _headers = exchange_path(
        socket_path, route["method"], route["path"], request, headers=headers, timeout=timeout)
    if status == expected_status and status >= 400:
        return None
    if status >= 400:
        raise generated.ApiError(operation_id, status, reply)
    if status != expected_status:
        raise ValueError(f"{operation_id}: HTTP {status}, expected {expected_status}")
    return reply

"""Small CI adapter for the generated LastDB app API client."""

import json

from lastdb_app_python import ApiError, connect


def call(node, app_id, operation_id, request=None, *, expected_status=200):
    client = connect(socket_path=str(node.app_socket), app_id=app_id, timeout=30)
    try:
        status, reply = client.call_with_status(
            operation_id, request, headers={"X-LastDB-Client": app_id})
        if status != expected_status:
            raise ValueError(f"{operation_id}: HTTP {status}, expected {expected_status}")
        return reply
    except ApiError as error:
        if error.status == expected_status and expected_status != 200:
            return None
        raise


def owner_call(node, operation_id, request=None, *, expected_status=200, client_name="people-ci"):
    """Call an app-surface operation with the explicit owner socket identity."""
    client = connect(socket_path=str(node.socket), app_id="", timeout=30)
    try:
        status, reply = client.call_with_status(
            operation_id, request, headers={"X-LastDB-Client": client_name})
    except ApiError as error:
        if error.status == expected_status:
            return None
        raise
    if status != expected_status:
        raise ValueError(f"owner {operation_id}: HTTP {status}, expected {expected_status}")
    return reply


def exchange(node, operation_id, request=None, *, app_id="", app_socket=False, headers=None):
    """Return status, Retry-After seconds, and encoded JSON for a generated operation."""
    path = node.app_socket if app_socket else node.socket
    client = connect(socket_path=str(path), app_id=app_id, timeout=30)
    sent = {"X-LastDB-Client": app_id or "people-ci"}
    if headers:
        sent.update(headers)
    try:
        status, value = client.call_with_status(operation_id, request, headers=sent)
        return status, None, json.dumps(value, separators=(",", ":")).encode()
    except ApiError as error:
        retry_after = str(error.retry_after) if error.retry_after is not None else None
        return error.status, retry_after, json.dumps(error.envelope, separators=(",", ":")).encode()

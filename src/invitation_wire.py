"""People's signed invitation conversation over the generic encrypted mailbox."""

import base64
import re
import secrets
import time
import uuid

from lastdb import PeopleError
from mailbox import address, checked_hex, digest


PREFIX = "people-invite-v1."
INVITE = "people-invite-v1"
REQUEST = "people-invite-request-v1"
ACCEPT = "people-invite-accept-v1"
LIFETIME_MS = 24 * 60 * 60 * 1000
MAX_LINK_BYTES = 24 * 1024
ROLES = ("read", "submit", "write")


def now_ms():
    return int(time.time() * 1000)


def link_for(statement):
    return PREFIX + base64.urlsafe_b64encode(statement.encode()).decode().rstrip("=")


def statement_for(link):
    if not isinstance(link, str) or len(link) > MAX_LINK_BYTES or not link.startswith(PREFIX):
        raise PeopleError("enter a People invitation link")
    body = link[len(PREFIX):]
    try:
        return base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True).decode()
    except (ValueError, UnicodeError):
        raise PeopleError("invalid People invitation link") from None


def new_payload(identity, database, role, app_id):
    issued = now_ms()
    secret, voucher = secrets.token_hex(32), secrets.token_hex(32)
    return {
        "version": 1, "inviteId": secrets.token_hex(32), "publisher": identity["node_key"],
        "encryptionKey": identity["encryption_key"], "deviceId": identity["device_id"],
        "environment": identity["environment"], "databaseId": database, "role": role,
        "appId": app_id, "issuedAt": issued, "expiresAt": issued + LIFETIME_MS,
        "secret": secret, "voucher": voucher,
        "requestAddress": address("people-invite-request-v1", secret),
        "responseAddress": address("people-invite-response-v1", secret),
    }


def checked_invite(signer, value):
    if value.get("version") != 1 or signer != value.get("publisher"):
        raise PeopleError("invitation publisher differs from its signature")
    for field in ("inviteId", "publisher", "encryptionKey", "deviceId", "databaseId", "secret", "voucher",
                  "requestAddress", "responseAddress"):
        checked_hex(value.get(field), field)
    if value.get("role") not in ROLES or value.get("environment") not in ("dev", "prod"):
        raise PeopleError("invalid invitation role or environment")
    if value.get("appId") is not None:
        checked_app(value["appId"])
    issued, expires = value.get("issuedAt"), value.get("expiresAt")
    if not (type(issued) is int and type(expires) is int and issued > 0
            and 0 < expires - issued <= LIFETIME_MS):
        raise PeopleError("invalid invitation lifetime")
    for field, domain in (("requestAddress", REQUEST), ("responseAddress", "people-invite-response-v1")):
        if value[field] != address(domain, value["secret"]):
            raise PeopleError("invitation address differs from its secret")
    return value


def checked_app(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 64 or not value[0].isalnum()
            or not value.isascii() or any(not (char.isalnum() or char in "_.-") for char in value)):
        raise PeopleError("invalid invitation app identifier")
    return value


def checked_database_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) or value.lower() == "personal":
        raise PeopleError("a local database name needs 1 to 64 letters, numbers, hyphens or underscores")
    try:
        uuid.UUID(value)
    except ValueError:
        return value
    raise PeopleError("a local database name cannot be a UUID")


def schema_belongs_to_app(row, app_id):
    # The native schema listing carries authoritative ownership separately
    # from its name. Never accept an unqualified display name on its own.
    owner = row.get("owner_app_id")
    if owner is not None:
        return owner == app_id
    name = row.get("name")
    return isinstance(name, str) and name.startswith(app_id + "/")


def check_binding(state, payload):
    invite = state["invite"]
    if (payload.get("version") != 1 or payload.get("inviteId") != invite["inviteId"]
            or payload.get("inviteHash") != digest(state["statement"].encode())):
        raise PeopleError("mailbox response names a different invitation")


def check_request(state, signer, payload):
    check_binding(state, payload)
    if signer != payload.get("nodeKey"):
        raise PeopleError("join identity differs from its signature")
    checked_hex(payload.get("encryptionKey"), "recipient encryption key")
    token = payload.get("secret")
    if not isinstance(token, str) or not secrets.compare_digest(token, state["invite"]["secret"]):
        raise PeopleError("join request has no invitation permission")
    if not isinstance(payload.get("requestId"), str) or not payload["requestId"]:
        raise PeopleError("join request identity is missing")


def retryable_preparation(state):
    failure = state.get("failure") or {}
    return (state.get("kind") == "owner" and state.get("status") == "failed"
            and failure.get("stage") == "preparing" and failure.get("reason") in ("eligibility", "transport")
            and not any(key in state for key in ("claim", "grantParameters", "grantAck", "responseObject")))


def public_state(state):
    invite = state["invite"]
    kept = {"operationId": state["operationId"], "inviteId": invite["inviteId"],
            "status": state["status"], "databaseId": invite["databaseId"], "role": invite["role"],
            "expiresAt": invite["expiresAt"], "appId": invite.get("appId"),
            "publisher": invite["publisher"], "identityTrust": "introduced_by_invite"}
    # Only stage booleans leave the private journal; never request/response bytes.
    kept["progress"] = {
        "requestUploaded": state.get("requestUploaded") is True,
        "recipientBound": "claim" in state,
        "grantRecorded": "grantAck" in state,
        "grantPublished": state.get("publicationConfirmed") is True,
        "responsePrepared": "responseObject" in state,
        "attached": state.get("attached") is True,
    }
    if now_ms() >= invite["expiresAt"] and (state["status"] not in ("complete", "cancelled", "failed")
                                          or retryable_preparation(state)):
        kept["status"] = "expired"
    if kept["status"] == "failed" and retryable_preparation(state):
        kept["retryable"] = True
    if state["kind"] == "owner" and kept["status"] == "open":
        kept["invitation"] = state["invitation"]
    if state.get("recipient"):
        kept["recipient"] = state["recipient"]
    if state.get("publicationConfirmed"):
        kept["grantPublished"] = True
        kept["grantEntryHash"] = state["grantAck"]["entryHash"]
    if state.get("error"):
        kept["error"] = state["error"]
        if state.get("diagnostic"):
            kept["diagnostic"] = state["diagnostic"]
    return kept

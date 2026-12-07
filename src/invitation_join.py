"""Accountless recipient request, acceptance verification and local readiness."""

from lastdb import PeopleError
from mailbox import checked_hex, digest
from invitation_wire import ACCEPT, REQUEST, check_binding, now_ms, schema_belongs_to_app


def initialize(service, state, identity):
    invite = state["invite"]
    request = {
        "version": 1, "inviteId": invite["inviteId"],
        "inviteHash": digest(state["statement"].encode()), "requestId": state["operationId"],
        "secret": invite["secret"], "nodeKey": identity["node_key"],
        "encryptionKey": identity["encryption_key"],
    }
    state["recipient"] = identity["node_key"]
    state["deviceId"] = identity["device_id"]
    state["requestObject"] = service.mailbox.seal(
        REQUEST, request, invite["encryptionKey"], invite["requestAddress"], now_ms())
    state["status"] = "waiting"
    service.journal.save(state)


def process(service, state):
    identity = service.identity()
    if identity["node_key"] != state["recipient"] or identity["device_id"] != state["deviceId"]:
        raise PeopleError("this join belongs to another recipient device")
    invite = state["invite"]
    if now_ms() >= invite["expiresAt"]:
        state["status"] = "expired"
        service.journal.save(state)
        return
    if state["status"] == "waiting":
        request_and_receive(service, state)
    if state["status"] == "downloading":
        materialize(service, state)


def request_and_receive(service, state):
    invite = state["invite"]
    if not state.get("requestUploaded"):
        service.mailbox.upload(state["requestObject"], invite["voucher"])
        state["requestUploaded"] = True
        service.journal.save(state)
    obj = service.mailbox.fetch(invite["responseAddress"])
    if obj is None:
        return
    signer, response = service.mailbox.open(ACCEPT, obj, invite["responseAddress"])
    check_binding(state, response)
    if (signer != invite["publisher"] or response.get("recipient") != state["recipient"]
            or response.get("requestId") != state["operationId"]
            or response.get("databaseId") != invite["databaseId"]
            or response.get("role") != invite["role"]
            or response.get("expiresAt") != invite["expiresAt"]):
        raise PeopleError("acceptance differs from this recipient's invitation request")
    if response.get("status") == "cancelled":
        state["status"] = "cancelled"
        service.journal.save(state)
        return
    grant = response.get("grant") or {}
    checked_hex(grant.get("entryHash"), "published grant entry")
    if (grant.get("databaseId") != invite["databaseId"] or grant.get("role") != invite["role"]
            or grant.get("until_ms") != invite["expiresAt"]):
        raise PeopleError("acceptance names a different grant")
    link = response.get("link")
    if not isinstance(link, str) or not link.startswith("lastdb-read-v1."):
        raise PeopleError("acceptance contains invalid join material")
    state["acceptance"], state["status"] = response, "downloading"
    service.journal.save(state)


def materialize(service, state):
    invite = state["invite"]
    if not state.get("attached"):
        database = service.node.databases("accept", link=state["acceptance"]["link"],
                                          name=state.get("name"))["database"]
        if database.get("id") != invite["databaseId"] or database.get("publisher") != invite["publisher"]:
            raise PeopleError("LastDB accepted a different publisher or database")
        state["attached"] = True
        service.journal.save(state)
    rows = service.node.databases("list").get("databases") or []
    database = next((row for row in rows if row.get("id") == invite["databaseId"]), None)
    if (not database or database.get("publisher") != invite["publisher"]
            or database.get("state") != "ready" or (database.get("may") or {}).get("read") is not True):
        return
    # Native materialization has verified the ordinary log/grant. A publisher
    # grants after schemas and initial records, so that stream prefix is usable.
    if invite.get("appId"):
        schemas = service.node.databases("schemas", database=invite["databaseId"]).get("schemas") or []
        if not any(schema_belongs_to_app(row, invite["appId"]) for row in schemas):
            return
    state["status"] = "ready"
    state.pop("error", None)
    service.journal.save(state)

"""Share, Deliver and Org through publisher-signed chain grants.

People asks LastDB to author grant entries. Grants only add: a person holds
the strongest role among their grants still in force, and access ends only
when a grant's end passes. There is no revoke. Every grant People writes
has a grant period (the grant length, default 24 hours) and a renew-until a
year ahead: the owner's LastDB node renews it one period at a time, so People
never renews by hand. A role change is a new grant and applies from the next
period. Removing a member sets renew-until to now (LastDB `remove_member`):
renewal stops and access ends at the current grant end. The signed chain is
the only authority. People may carry signed heads for comparison and
bootstrap the first relay URL from a publisher-signed relays entry. A grant
that exists only in People is never treated as access.

Invites are People consent codes: a hand-off string the publisher mints after
a chain grant, and the recipient pastes into their People app. LastDB Cloud and the
relay never see an invite; they only see signed grant entries on the chain.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import re
import time
import uuid

from consent import OPEN_PREFIX, decode_consent, encode_consent, open_link_identity
from lastdb import LastDBError, PeopleError, no_cloud_account, raise_chain_refusal
from wire import database_row, head_row


TRANSPORT_ERRORS = (OSError, http.client.HTTPException)
NO_RELAYS_ENTRY = "no signed relays entry"
PENDING_SCHEMA = "people/SharingUpdate"
ROLES = frozenset({"read", "submit", "write"})
DEFAULT_GRANT_LENGTH = "24h"
GRANT_UNITS = {"s": 1_000, "m": 60_000, "h": 3_600_000, "d": 86_400_000}
GRANT_LENGTH_MAX_MS = 366 * 86_400_000
# How long the owner's node keeps renewing a grant People writes. Any later grant moves it on.
RENEW_FOR_MS = 365 * 86_400_000


def parse_grant_length(text):
    """Grant length such as 24h, 7d, 10m or 90s, in milliseconds."""
    match = re.fullmatch(r"([1-9][0-9]{0,6})([smhd])", text or "")
    if not match:
        raise PeopleError("give a grant length such as 24h, 7d, 10m or 90s")
    length = int(match.group(1)) * GRANT_UNITS[match.group(2)]
    if length > GRANT_LENGTH_MAX_MS:
        raise PeopleError("a grant length is at most 366 days")
    return length


def may(database, permission):
    """Whether the node says its key may do `permission` in this database now.

    The node's list of databases reports the contract `DatabasesMay` for every database from
    the grants it holds (`write` = direct on the member's stream, `propose` = proposal,
    `read` = read only, `grant` = may sign grants).
    People asks nothing else about a database to know what it can do there.
    """
    return (database.get("may") or {}).get(permission) is True


def can_manage_sharing(database):
    """People shares a whole-database share in which this node's key may make grants.

    The default database (the one a call reaches when it names none) is never offered.
    """
    return may(database, "grant") and not database.get("default")


def member_row(node_key, role):
    """Display shape derived from a folded chain role. Not a side-channel grant."""
    return {"nodeKey": node_key, "role": role, "state": "active"}


def grant_ends(reply):
    """Each member's grant end (`until_ms`) from the folded chain grants."""
    ends = {row["signer"]: row["until_ms"] for row in reply["members"]
            if isinstance(row.get("signer"), str) and type(row.get("until_ms")) is int}
    if reply.get("any") == "read" and type(reply.get("any_until_ms")) is int:
        ends["any"] = reply["any_until_ms"]
    return ends


def renewing(reply):
    """Each member's renew-until (`renew_until_ms`) from the folded chain grants."""
    ends = {row["signer"]: row["renew_until_ms"] for row in reply["members"]
            if isinstance(row.get("signer"), str) and type(row.get("renew_until_ms")) is int}
    if reply.get("any") == "read" and type(reply.get("any_renew_until_ms")) is int:
        ends["any"] = reply["any_renew_until_ms"]
    return ends


def members_from_grants(reply):
    members = []
    for row in reply["members"]:
        key, role = row.get("signer"), row.get("role")
        if not isinstance(key, str) or role not in ROLES:
            raise PeopleError("LastDB returned an invalid grant member")
        members.append(member_row(key, role))
    if reply.get("any") == "read":
        members.append(member_row("any", "read"))
    return members


class Sharing:
    def __init__(self, node, people, grant_length_ms):
        self.node = node
        self.people = people
        self.grant_length_ms = grant_length_ms

    def create(self, name, *, request_id=None):
        """Create a whole-database share. `request_id` is a retry key: the same key
        returns the same database. The id is in the reply, not the key."""
        return database_row(self.node.databases("create", name=name, request_id=request_id)["database"])

    def databases(self):
        return [database_row(row) for row in self.node.databases("list")["databases"]]

    def owned(self, selector):
        matches = [row for row in self.databases()
                   if selector in (row.get("id"), row.get("name"))]
        if len(matches) != 1 or not can_manage_sharing(matches[0]):
            raise PeopleError(f"{selector} needs an owned database with a supported sharing format")
        return matches[0]

    def grants(self, database_id):
        """Folded GrantState from the signed chain. People does not invent this."""
        reply = self.chain_call(lambda: self.node.databases("grants", database=database_id))
        if reply.get("database") != database_id:
            raise PeopleError("LastDB returned grants for a different database")
        return reply

    def heads(self, database_id):
        """Publisher-signed heads for comparison only. Never grant authority."""
        reply = self.chain_call(lambda: self.node.databases("heads", database=database_id))
        if reply.get("database") != database_id:
            raise PeopleError("LastDB returned heads for a different database")
        return reply

    def relays(self, database_id):
        reply = self.chain_call(lambda: self.node.databases("relays", database=database_id))
        if reply.get("database") != database_id:
            raise PeopleError("LastDB returned relays for a different database")
        return reply

    def bootstrap_relay(self, database_id):
        """First relay URL from the publisher-signed relays entry."""
        reply = self.chain_call(lambda: self.node.databases("bootstrap_relay", database=database_id))
        if reply.get("database") != database_id or not isinstance(reply.get("url"), str) or not reply["url"]:
            raise PeopleError("LastDB did not bootstrap a relay URL from the signed relays entry")
        return reply

    def configuration(self, database_id):
        """Owner view: chain members, heads for comparison, and relay list."""
        grants = self.grants(database_id)
        heads = [head_row(row) for row in self.heads(database_id)["heads"]]
        kept = {
            "databaseId": database_id,
            "members": members_from_grants(grants),
            "grantEnds": grant_ends(grants),
            "renewUntil": renewing(grants),
            "heads": heads,
            "relays": self.relays(database_id)["urls"],
        }
        if "any" in grants:
            kept["any"] = grants["any"]
        tip = grants.get("seq")
        if tip is not None:
            kept["writerSeq"] = tip
        entry = grants.get("entry_id")
        if entry is not None:
            kept["entryHash"] = entry
        elif heads:
            # No grant entry yet (birth/relays only). Policy-only confirms still
            # need a durable tip; use the highest publisher stream head.
            top = max(heads, key=lambda row: row.get("writerSeq") or 0)
            if isinstance(top.get("entryHash"), str) and top["entryHash"]:
                kept["entryHash"] = top["entryHash"]
                if tip is None and top.get("writerSeq") is not None:
                    kept["writerSeq"] = top["writerSeq"]
        return kept

    def all_configurations(self, selector):
        databases = [self.owned(selector)] if selector else [
            row for row in self.databases() if can_manage_sharing(row)
        ]
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(self.configuration_row, databases))

    def configuration_row(self, database):
        database_id = database["id"]
        row = {"databaseId": database_id, "name": database["name"]}
        try:
            return {**row, **self.configuration(database_id)}
        except LastDBError as error:
            return {**row, "status": "unavailable", "httpStatus": error.status}
        except TRANSPORT_ERRORS:
            return {**row, "status": "unavailable"}

    def grant(self, database_id, grantee, role):
        """Append a publisher-signed grant through LastDB. It lasts one grant period and the
        owner's node renews it until renew-until."""
        if role not in ("read", "submit", "write"):
            raise PeopleError("choose read, submit, or write")
        renew_until_ms = int(time.time() * 1000) + RENEW_FOR_MS
        ack = self.chain_call(lambda: self.node.databases(
            "grant", database=database_id, grantee=grantee, role=role,
            period_ms=self.grant_length_ms, renew_until_ms=renew_until_ms))
        return checked_ack(ack, database_id, role, self.grant_length_ms, renew_until_ms)

    def remove_member(self, database_id, grantee):
        """Removing a member: LastDB sets renew-until to now. Access ends at the current grant end."""
        ack = self.chain_call(lambda: self.node.databases(
            "remove_member", database=database_id, grantee=grantee))
        if (ack.get("database") != database_id or type(ack.get("until_ms")) is not int
                or type(ack.get("renew_until_ms")) is not int
                or not isinstance(ack.get("entry_id"), str) or not ack["entry_id"]
                or type(ack.get("seq")) is not int):
            raise PeopleError("LastDB returned a mismatched remove_member acknowledgement")
        return {"databaseId": database_id, "entryHash": ack["entry_id"], "writerSeq": ack["seq"],
                "untilMs": ack["until_ms"], "renewUntilMs": ack["renew_until_ms"]}

    def apply_ops(self, database_id, ops, policy):
        previous = self.node.get_record(PENDING_SCHEMA, database_id)
        if previous and previous["fields"]["request"]:
            raise PeopleError("finish the pending sharing change first")
        current = self.configuration(database_id)
        request = {"requestId": str(uuid.uuid4()), "ops": ops,
                   "expectedEntryHash": current.get("entryHash"), "circles": policy}
        receipt = self.save_update(database_id, previous, request)
        if receipt is None:
            raise PeopleError("sharing changed while you edited it; review the current grants")
        return receipt

    def save_update(self, database_id, previous, request):
        encoded = json.dumps(request, separators=(",", ":"))
        written = self.node.write_record(PENDING_SCHEMA, database_id, {"request": encoded}, previous)
        saved = {"revision": written["revision"], "fields": {"request": encoded}}
        return self.finish_update(database_id, saved)

    def resume_pending(self, database_id):
        saved = self.node.get_record(PENDING_SCHEMA, database_id)
        if saved and saved["fields"]["request"]:
            self.finish_update(database_id, saved)

    def pending_edit(self, database_id):
        saved = self.node.get_record(PENDING_SCHEMA, database_id)
        if not saved or not saved["fields"]["request"]:
            return None
        request = json.loads(saved["fields"]["request"])
        return {"ops": request["ops"], "expectedEntryHash": request.get("expectedEntryHash")}

    def finish_update(self, database_id, saved):
        request = json.loads(saved["fields"]["request"])
        try:
            receipt = self.apply(database_id, request)
        except LastDBError as error:
            if error.status == 409 and not no_cloud_account(error):
                self.clear_update(database_id, saved)
                return None
            if error.status not in (400, 403, 404):
                raise
            self.clear_update(database_id, saved)
            raise
        if "circles" in request:
            from circles import store_policy
            store_policy(self.node, database_id, request["circles"])
        self.clear_update(database_id, saved)
        return receipt

    def clear_update(self, database_id, saved):
        try:
            self.node.write_record(PENDING_SCHEMA, database_id, {"request": ""}, saved)
        except LastDBError as error:
            if error.status != 409:
                raise

    def apply(self, database_id, update):
        expected = update.get("expectedEntryHash")
        current = self.configuration(database_id)
        tip = current.get("entryHash")
        if expected != tip:
            raise LastDBError(
                "POST", "/app/v6/x/databases", 409,
                {"error": {"code": "conflict",
                           "message": "grant chain moved since this update was planned"}})
        receipt = None
        for op in update["ops"]:
            if op["op"] == "grant":
                receipt = self.grant(database_id, op["nodeKey"], op["role"])
            elif op["op"] == "remove":
                receipt = self.remove_member(database_id, op["nodeKey"])
            else:
                raise PeopleError("unknown sharing operation")
        return receipt

    def chain_call(self, operation):
        """One signed-history call. The node waits for enrollment. People does not."""
        try:
            return operation()
        except LastDBError as error:
            raise_chain_refusal(error)
            raise

    def mint_consent(self, database_id, tip):
        """Mint a People consent code. LastDB only supplies the open-link material."""
        response = self.chain_call(lambda: self.node.databases("share_link", database=database_id))
        link = response.get("link")
        if (response.get("database") != database_id or not isinstance(link, str)
                or not link.startswith(OPEN_PREFIX)):
            raise PeopleError("LastDB returned a mismatched open link")
        # The open-link payload already names this node's publisher key. Read
        # it there: People runs no LastDB command for a key, and a command that
        # reads the home from disk fails under the macOS app sandbox.
        publisher, link_database = open_link_identity(link)
        if link_database != database_id:
            raise PeopleError("LastDB returned a mismatched open link")
        payload = {
            "v": 1,
            "databaseId": database_id,
            "publisher": publisher,
            "entryHash": tip["entryHash"],
            "open": link,
        }
        if "writerSeq" in tip:
            payload["writerSeq"] = tip["writerSeq"]
        return {
            "databaseId": database_id,
            "entryHash": tip["entryHash"],
            "writerSeq": tip.get("writerSeq"),
            "publisher": publisher,
            "consent": encode_consent(payload),
        }

    def accept(self, consent, publisher, name):
        payload = decode_consent(consent)
        # The consent wrapper is unsigned. Trust only the open-link publisher and
        # the independently verified --publisher key, then the registration reply.
        link_publisher, link_database = open_link_identity(payload["open"])
        if link_publisher != publisher:
            raise PeopleError("open link publisher differs from the trusted publisher")
        if link_database != payload["databaseId"]:
            raise PeopleError("open link database differs from the consent code")
        database = database_row(self.chain_call(lambda: self.node.databases(
            "accept", link=payload["open"], name=name))["database"])
        if database.get("id") != payload["databaseId"]:
            raise PeopleError("LastDB accepted a different database")
        if database.get("publisher") != publisher:
            raise PeopleError("accepted database publisher differs from the trusted publisher")
        # Member discovers the first relay from the publisher-signed relays entry.
        try:
            self.bootstrap_relay_when_open(payload["databaseId"])
        except LastDBError as error:
            if not no_cloud_account(error):
                raise
        return database

    def bootstrap_relay_when_open(self, database_id, wait_seconds=20):
        """Bootstrap the relay after accept, when the publisher signed a relays entry.

        The accept already registered the database. LastDB authors no relays entry
        on a cloud relay today, so the node answers HTTP 404 "no signed relays entry
        is held for this database". The member then syncs through its own account's
        relay, so that answer ends the bootstrap and the accept stands. While the
        store is still opening, the same 404 says "not open on this node": wait for
        it for a short, bounded time and then raise.
        """
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                return self.bootstrap_relay(database_id)
            except LastDBError as error:
                if error.status != 404:
                    raise
                if NO_RELAYS_ENTRY in str(error.detail):
                    return None
                if time.monotonic() >= deadline:
                    raise
            time.sleep(1)


def checked_ack(ack, database_id, role, period_ms, renew_until_ms):
    """The node answers a grant in the names of the request and of the signed grant:
    `until_ms`, `period_ms`, `renew_until_ms`."""
    until_ms = ack.get("until_ms")
    if (ack.get("database") != database_id or ack.get("role") != role
            or ack.get("period_ms") != period_ms or ack.get("renew_until_ms") != renew_until_ms
            or type(until_ms) is not int
            or not isinstance(ack.get("entry_id"), str) or not ack["entry_id"]
            or type(ack.get("seq")) is not int):
        raise PeopleError("LastDB returned a mismatched grant acknowledgement")
    return {"databaseId": database_id, "entryHash": ack["entry_id"],
            "writerSeq": ack["seq"], "role": role, "untilMs": until_ms}


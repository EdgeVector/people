"""Generic app-scoped LastDB mailbox operations. No private keys enter People."""

import base64
import hashlib
import json

from lastdb import PeopleError


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def address(domain, secret):
    return digest(domain.encode() + b"\0" + bytes.fromhex(secret))


def voucher_hash(voucher):
    return address("lastdb-invite-voucher-v1", voucher)


def checked_hex(value, label):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value) or value == "0" * 64):
        raise PeopleError(f"invalid {label}")
    return value


class Mailbox:
    def __init__(self, node, environment=None):
        self.node = node
        self.environment = environment

    def call(self, action, **fields):
        if self.environment and action in ("fetch", "upload", "register_voucher"):
            fields["environment"] = self.environment
        return self.node.call("POST", "/v1/x/mailbox", {"action": action, **fields})

    def identity(self):
        reply = self.call("identity")
        for field in ("node_key", "encryption_key", "device_id"):
            checked_hex(reply.get(field), field)
        if reply.get("environment") not in ("dev", "prod"):
            raise PeopleError("mailbox returned an invalid environment")
        return reply

    def sign(self, purpose, payload):
        statement = self.call("sign", purpose=purpose, payload=payload).get("statement")
        if not isinstance(statement, str) or not statement:
            raise PeopleError("mailbox returned an invalid signed statement")
        return statement

    def verify(self, purpose, statement):
        reply = self.call("verify", purpose=purpose, statement=statement)
        checked_hex(reply.get("signer"), "statement signer")
        if not isinstance(reply.get("payload"), dict):
            raise PeopleError("mailbox returned an invalid verified statement")
        return reply["signer"], reply["payload"]

    def seal(self, purpose, payload, recipient, target, issued_at):
        statement = self.sign(purpose, payload)
        plaintext = base64.b64encode(statement.encode()).decode()
        reply = self.call("seal", header={"version": 1, "kind": "mailbox", "address": target,
                                         "issued_at_ms": str(issued_at)},
                          recipient_key=recipient, plaintext=plaintext)
        if not isinstance(reply.get("object"), str) or not reply["object"]:
            raise PeopleError("mailbox returned an invalid sealed message")
        return reply["object"]

    def open(self, purpose, obj, expected_address):
        reply = self.call("open", object=obj)
        header = reply.get("header") or {}
        if header.get("kind") != "mailbox" or header.get("address") != expected_address:
            raise PeopleError("mailbox message names a different address")
        try:
            statement = base64.b64decode(reply["plaintext"], validate=True).decode()
        except (KeyError, ValueError, UnicodeError):
            raise PeopleError("invalid mailbox message") from None
        return self.verify(purpose, statement)

    def fetch(self, target):
        reply = self.call("fetch", kind="mailbox", address=target)
        obj = reply.get("object")
        if obj is not None and (not isinstance(obj, str) or not obj):
            raise PeopleError("mailbox returned an invalid object")
        return obj

    def upload(self, obj, voucher=None):
        return self.call("upload", object=obj, **({"voucher": voucher} if voucher else {}))

    def register(self, voucher, target, expires_at):
        return self.call("register_voucher", voucher_hash=voucher_hash(voucher),
                         address=target, ends_at_ms=expires_at)

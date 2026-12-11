"""Real negative qualification of the cleaned native paid target guard."""

import base64
from contextlib import closing
import json
import os
import secrets
import time

from node import Connection
from people_app_environment import app_environment
from support import decode_json, require, summary


def mailbox(node, action, **fields):
    with closing(Connection(node.home / "apps.sock")) as connection:
        connection.request("POST", "/v1/x/mailbox", json.dumps({"action": action, **fields}).encode(),
                           {"Content-Type": "application/json", "X-LastDB-Client": "people-ci",
                            "X-LastDB-App": "people"})
        with connection.getresponse() as response:
            raw = response.read(65537)
            require(len(raw) <= 65536, "paid_target_response_size")
            return response.status, decode_json(raw)


def prove_paid_target_boundary(node):
    requested = os.environ.get("LASTDB_CI_REQUIRE_PAID_TARGET_GUARD", "0")
    require(requested in ("0", "1"), "paid_target_guard_requirement_invalid")
    if requested == "0":
        summary("Paid target-mismatch qualification is deferred to the cleaned signed runtime; not claimed here.")
        return
    # The private workflow enables this only for its exact cleaned signed
    # runtime. The foundation release lacks this guard and must not run it.
    target = app_environment()
    opposite = "prod" if target == "dev" else "dev"
    code, identity = mailbox(node, "identity")
    require(code == 200, "paid_target_identity")
    address, now = secrets.token_hex(32), int(time.time() * 1000)
    code, sealed = mailbox(node, "seal", recipient_key=identity["encryption_key"],
                           header={"version": 1, "kind": "mailbox", "address": address, "issued_at_ms": str(now)},
                           plaintext=base64.b64encode(b"paid-target-boundary").decode())
    require(code == 200 and isinstance(sealed.get("object"), str), "paid_target_valid_object")
    requests = (
        ("register_voucher", {"voucher_hash": secrets.token_hex(32), "address": address, "ends_at_ms": now + 3600000}),
        ("upload", {"object": sealed["object"]}),
    )
    for action, fields in requests:
        code, result = mailbox(node, action, environment=opposite, **fields)
        error = result.get("error") or {}
        require(code == 400 and isinstance(error, dict) and error.get("code") == "invalid_request"
                and error.get("message") == "mailbox environment does not match the connected account",
                "paid_target_" + action + "_refused")
    summary("Paid voucher registration and upload refused the opposite environment before cloud effects.")

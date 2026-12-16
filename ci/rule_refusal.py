"""A change the publisher's record rule does not accept.

The publisher's node decides a proposal with one rule: a `submit` member may create
a record and change one it created, and the record must be in the state the proposal
expects. A `write` grant publishes directly and does not propose. Since
EdgeVector/lastdb#2041 a member's node runs the same rule on its own proposal before
it signs it. A change the publisher would not accept is refused at once, and nothing
is sent:

- HTTP 403, `{"error": {"code": "not_record_creator"}}`: a `submit` member's change to a
  record another node created;
- HTTP 409, `{"error": {"code": "expected_state_mismatch"}}`: the record is not in the
  state the change expects.

The change goes in with the generated `write` operation, as every change does.

The node knows no proposal for that id (`unknown`). A node built before that change sends
the proposal, and the publisher signs `not_accepted`. The recipes run against the newest
stable release and against the newest nightly, so they take either answer and report
which one they saw.
"""

import json
import uuid

from people_app import owned_item
from share_node import await_decisions, pinned, proposal_statuses
from lib.app_api import exchange as generated_exchange
from support import OperationError

REFUSALS = {"not_record_creator": 403, "expected_state_mismatch": 409}


def refused_by_rule(status, raw, code):
    """True when the reply is the node's own refusal `code`."""
    if status != REFUSALS[code]:
        return False
    try:
        body = json.loads(raw)
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") == code


def send_doomed(node, database, update, code, stage):
    """Ask `node` for a change the record rule does not accept.

    Returns the mutation id, and True when the node itself refused the change with `code`.
    False means the node queued a proposal (HTTP 202) for the publisher to decide.
    """
    mutation_id = str(uuid.uuid4())
    status, _retry_after, raw = generated_exchange(
        node, "write", {"database": database, "mutations": [owned_item(update)]},
        headers={"Idempotency-Key": mutation_id})
    if status == 202:
        return mutation_id, False
    if not refused_by_rule(status, raw, code):
        pinned("%s_rejected" % stage, status, raw)
    known = proposal_statuses(node, database, [mutation_id])
    if known != ["unknown"]:
        raise OperationError("%s_refused_but_known" % stage, command_output=("status=%s" % known[0], ""))
    return mutation_id, True


def doomed(node, database, update, code, stage):
    """Ask for a change the record rule does not accept, and wait for its end.

    Returns a sentence part that says where the change ended.
    """
    mutation_id, refused = send_doomed(node, database, update, code, stage)
    if refused:
        return "was refused by the member's own node (%s) and never sent" % code
    found = await_decisions(node, database, [mutation_id], "%s_decided" % stage)
    if found != ["not_accepted"]:
        raise OperationError("%s_outcome" % stage, command_output=("status=%s" % found[0], ""))
    return "was sent and ended not_accepted"

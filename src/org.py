"""Org: the `write` role, and the plain text that says what a member can do."""

# Only the publisher's node signs a change that counts. A `write` or `submit`
# member's change is a proposal, and the publisher's node decides it by the
# member's role: `write` may change any record, `submit` may create records and
# change the ones it created.
MEMBER_TEXT = {
    "write": "Your changes are proposals. The publisher's node accepts a change to any record.",
    "submit": "Your changes are proposals. The publisher's node accepts new records "
              "and changes to records you created.",
}


def member_write_access(row):
    """What this node can do in a database where its key may propose and not write, in one sentence."""
    may = row.get("may") or {}
    if may.get("write") is True or may.get("propose") is not True:
        return None
    return MEMBER_TEXT.get(row.get("role"))

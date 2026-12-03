"""Describe what the database grants to this member."""

# On a publisher-led share, the publisher decides each proposal by the member's role.
MEMBER_TEXT = {
    "write": "Your changes are proposals. The publisher's node accepts a change to any record.",
    "submit": "Your changes are proposals. The publisher's node accepts new records "
              "and changes to records you created.",
}


def member_write_access(row):
    """The current authority reported by LastDB, in one sentence."""
    may = row.get("may") or {}
    if row.get("policy") == "multi_writer" and may.get("write") is True:
        return "You can publish changes directly. Organization members can read the published records."
    if may.get("write") is True or may.get("propose") is not True:
        return None
    return MEMBER_TEXT.get(row.get("role"))

"""Describe what the database grants to this member."""

# Grants decide publication: write publishes directly; submit sends proposals.
MEMBER_TEXT = {
    "write": "You can publish changes directly. Organization members can read the published records.",
    "submit": "Your changes are proposals. The publisher's node accepts new records "
              "and changes to records you created.",
}


def member_write_access(row):
    """The current authority reported by LastDB, in one sentence."""
    may = row.get("may") or {}
    if may.get("grant") is True or row.get("default"):
        return None
    if may.get("write") is True:
        return MEMBER_TEXT["write"]
    if may.get("propose") is True:
        return MEMBER_TEXT["submit"]
    return None

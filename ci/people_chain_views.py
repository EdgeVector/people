"""Prove signed-chain state through the node's local API (no LastDB Cloud mutation-log)."""

from share_node import chain_grants, owner_databases, until
from support import require


def expect_member(node, database, node_key, role="read"):
    """Wait until the folded chain lists this member at the expected role."""

    def done(row):
        members = row.get("members") or []
        return any(item.get("node_key") == node_key and item.get("role") == role
                   for item in members if isinstance(item, dict))

    return until("chain_member_role", lambda: chain_grants(node, database), done)


def self_role(node, database):
    """The role this node's grants give it in a database, from the node's list."""
    reply = owner_databases(node, "list")
    rows = reply.get("databases") if isinstance(reply, dict) else None
    require(isinstance(rows, list), "chain_list_databases")
    for row in rows:
        if isinstance(row, dict) and row.get("id") == database:
            return row.get("role")
    return None


def expect_self_role(node, database, role):
    """Wait until this node reads its role from the signed grant chain."""
    return until("chain_self_role", lambda: self_role(node, database), lambda held: held == role)

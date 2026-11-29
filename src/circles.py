"""Resolve private circle membership into publisher-signed grant operations.

People computes desired roles from circles. LastDB authors the chain entries.
Chain grants are authoritative; People-local CirclePolicy is intent only.
Grants only add, and the owner's LastDB node renews each grant one period at
a time. Choosing a different role writes a grant at that role; renewal carries
the newest role, so a weaker role applies from the next period. A person who
leaves every circle and has no direct grant is removed (`remove_member`):
renewal stops and access ends at the current grant end. People never renews
by hand.
"""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import re
import time

from lastdb import PeopleError
from sharing import member_row


STRENGTH = {"read": 0, "submit": 1, "write": 2}


SCHEMA = "people/CirclePolicy"
FULL = "all"
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
class GrantReview(PeopleError):
    def __init__(self, changes):
        super().__init__("Review grants changed outside People before updating this database.")
        self.changes = changes


class SavedSharingUpdate(PeopleError):
    pass


class Circles:
    def __init__(self, node, people, sharing):
        self.node = node
        self.people = people
        self.sharing = sharing

    def schemas(self, database):
        rows = self.node.databases("schemas", database=database, include_definition_ids=True)
        return {row["name"]: row["definition_id"] for row in rows["schemas"]
                if row.get("definition_id") and row.get("state") == "Available"}

    def load(self, database):
        previous = self.node.get_record(SCHEMA, database)
        saved = json.loads(previous["fields"]["circles"]) if previous else []
        return {"circles": saved, "direct": {}} if isinstance(saved, list) else saved

    def describe(self, database):
        return self.load(database)["circles"]

    def plan(self, database, definitions, circles, *, review=None, direct_change=None):
        if self.sharing.pending_edit(database):
            raise SavedSharingUpdate("A sharing request is waiting for confirmation.")
        policy = self.load(database)
        prior_circles = policy["circles"]
        current = self.sharing.configuration(database)
        before = resolve(prior_circles)
        desired = resolve(circles)
        before.update({key: before.get(key, []) for key in policy["direct"]})
        keys = set(desired)
        if self.people.by_keys(sorted(keys)).keys() != keys:
            raise PeopleError("save verified contacts before sharing with them")
        members = [row for row in current["members"] if row["nodeKey"] != "any"]
        direct = dict(policy["direct"])
        if direct_change:
            direct_key = direct_change["nodeKey"]
            if direct_key not in self.people.by_keys([direct_key]):
                raise PeopleError("save this person's verified contact before sharing")
            apply_direct_intent(direct, direct_change, definitions)
        ends = current.get("grantEnds") or {}
        conflicts = outside_changes(members, before, policy, definitions, ends)
        if conflicts:
            choices = review or {}
            if set(choices) != {row["nodeKey"] for row in conflicts}:
                raise GrantReview(conflicts)
            for row in conflicts:
                key = row["nodeKey"]
                if choices[key] == "keepDirect":
                    direct[key] = scope_for_role(row["current"]["role"])
                elif choices[key] != "usePeople":
                    raise PeopleError("Choose how to resolve each outside grant.")
        for member in members:
            key = member["nodeKey"]
            if key in desired and key not in before and member["state"] == "active":
                direct[key] = scope_for_role(member["role"])
        if direct_change and direct_change["operation"] == "removePersonGrant" \
                and direct_change["nodeKey"] in desired:
            raise PeopleError("this person has access through a circle; remove them from it first")
        for key in direct:
            desired.setdefault(key, [])
        desired_roles = {key: role_from_scopes(scope, direct.get(key), definitions)
                         for key, scope in desired.items()}
        confirmed = {key: row["role"] for key, row in policy.get("confirmed", {}).items()}
        ops = grant_ops(members, desired_roles, current.get("renewUntil") or {}, confirmed)
        replacement = projected_members(members, desired_roles)
        if len(replacement) > 98:
            raise PeopleError("This database allows 98 roster entries.")
        next_policy = {"circles": circles, "direct": direct,
                       "confirmed": confirmed_intent(members, desired_roles, ends)}
        return {"previous": members, "members": replacement, "ops": ops, "policy": next_policy,
                "entryHash": current.get("entryHash"), "writerSeq": current.get("writerSeq")}

    def apply(self, database, plan):
        if plan["ops"]:
            receipt = self.sharing.apply_ops(database, plan["ops"], plan["policy"])
        else:
            store_policy(self.node, database, plan["policy"])
            receipt = {key: plan[key] for key in ("entryHash", "writerSeq")
                       if isinstance(plan.get(key), (str, int))}
        tip = {key: receipt[key] for key in ("entryHash", "writerSeq")
               if isinstance(receipt.get(key), (str, int))}
        return {**tip, "circles": plan["policy"]["circles"]}

    @contextmanager
    def lock(self):
        path = self.node.state_dir() / "people-circle-edit.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise PeopleError("another circle edit is in progress; retry when it finishes") from error
            yield


def store_policy(node, database, circles):
    previous = node.get_record(SCHEMA, database)
    encoded = json.dumps(circles, separators=(",", ":"))
    if not previous or previous["fields"]["circles"] != encoded:
        node.write_record(SCHEMA, database, {"circles": encoded}, previous)


def normalize(requests, definitions):
    if not isinstance(requests, list) or len(requests) > 50:
        raise PeopleError("provide up to 50 circles")
    result = {}
    for circle in requests:
        name, keys, scope = circle["name"], circle["members"], circle["writeSchemas"]
        if not isinstance(name, str) or not (1 <= len(name.strip()) <= 64) or name.strip() in result:
            raise PeopleError("circle names must be unique and at most 64 characters")
        if not isinstance(keys, list) or any(not isinstance(key, str) or not DIGEST.fullmatch(key) for key in keys):
            raise PeopleError("circle members must be verified node keys")
        if scope != FULL:
            if not isinstance(scope, list) or any(not isinstance(item, str) or item not in definitions for item in scope):
                raise PeopleError("select writable schemas installed in this database")
            scope = sorted(set(scope))
        name = name.strip()
        result[name] = {"name": name, "members": sorted(set(keys)), "writeSchemas": scope}
    return list(result.values())


def resolve(circles):
    result = {}
    for circle in circles:
        scope = circle["writeSchemas"]
        for key in circle["members"]:
            previous = result.get(key, [])
            result[key] = FULL if FULL in (scope, previous) else sorted(set(previous) | set(scope))
    return result


def scope_for_role(role):
    """A direct grant remembers read, submit, or write. The setup map decides schemas."""
    if role == "write":
        return "write"
    return "all" if role == "submit" else []


def role_for_scope(scope):
    if scope == "write":
        return "write"
    return "submit" if scope else "read"


def apply_direct_intent(direct, change, definitions):
    if change["operation"] == "removePersonGrant":
        direct.pop(change["nodeKey"], None)
        return
    key, scope = change["nodeKey"], change["writeSchemas"]
    if scope != "write":
        scope = normalize([{"name": "Direct grant", "members": [key], "writeSchemas": scope}],
                          definitions)[0]["writeSchemas"]
        scope = scope if scope == FULL else named_scope(scope, [])
    direct[key] = scope


def grant_value(member):
    return {"state": member["state"], "role": member["role"]}


def confirmed_intent(members, desired_roles, ends):
    """People's intent per person. When People asks for a weaker role while a stronger grant
    is in force, that grant is recorded as `fading` with its end: it is not an outside change."""
    held = {row["nodeKey"]: row["role"] for row in members}
    confirmed = {}
    for key, role in desired_roles.items():
        entry = {"state": "active", "role": role}
        stronger = held.get(key)
        if stronger and STRENGTH[stronger] > STRENGTH[role] and type(ends.get(key)) is int:
            entry["fading"] = {"role": stronger, "untilMs": ends[key]}
        confirmed[key] = entry
    return confirmed


def outside_changes(members, before, policy, definitions, ends):
    """Chain grants that differ from People's last confirmed intent.

    A grant that exists only in People is ignored here: the chain is authority.
    A stronger grant that People recorded as fading (it asked for a weaker role
    while that grant was in force) is not a change until its recorded end.
    """
    confirmed = policy.get("confirmed", {})
    changes = []
    for row in members:
        key = row["nodeKey"]
        if key not in before:
            continue
        previous = confirmed.get(key)
        if previous is None:
            scope = combine_scope(before[key], policy["direct"].get(key), definitions)
            previous = {"state": "active", "role": role_for_scope(scope)}
        else:
            fading = previous.get("fading") or {}
            previous = grant_value(previous)
            if (row["role"] == fading.get("role") and type(ends.get(key)) is int
                    and ends[key] <= fading.get("untilMs", 0)):
                continue
        current = grant_value(row)
        if previous != current:
            changes.append({"nodeKey": key, "confirmed": previous, "current": current})
    return changes


def role_from_scopes(circle, direct, definitions):
    if direct == "write":
        return "write"
    return role_for_scope(combine_scope(circle, direct, definitions))


def grant_ops(members, desired_roles, renew_until, confirmed):
    """A grant for each person whose desired role is not the one being renewed, or whose
    renewal has stopped, and a removal for each person People no longer shares with.

    `renew_until` maps a member to its renew-until; `confirmed` maps a person to the role
    People last granted. A grant still being renewed at the desired role needs no entry:
    the owner's node renews it. A weaker role People granted waits for the stronger
    grant to end, so it is not granted again.
    """
    now = int(time.time() * 1000)
    current = {row["nodeKey"]: row["role"] for row in members}
    ops = []
    for key, role in sorted(desired_roles.items()):
        renewed = renew_until.get(key, 0) > now and role in (current.get(key), confirmed.get(key))
        if not renewed:
            ops.append({"op": "grant", "nodeKey": key, "role": role})
    for key in sorted(set(current) - set(desired_roles)):
        if renew_until.get(key, 0) > now:
            ops.append({"op": "remove", "nodeKey": key})
    return ops


def projected_members(members, desired_roles):
    """The roster after the ops: each person holds the strongest of their grants."""
    rows = {row["nodeKey"]: row["role"] for row in members}
    for key, role in desired_roles.items():
        if key not in rows or STRENGTH[role] > STRENGTH[rows[key]]:
            rows[key] = role
    return [member_row(key, rows[key]) for key in sorted(rows)]


def combine_scope(circle, direct, definitions):
    if FULL in (circle, direct):
        return FULL
    if isinstance(direct, dict):
        return named_scope(circle, direct["names"])
    if direct:
        # A grant made outside People can list definition IDs. Keep it as written.
        if not circle:
            return direct
        registered = {definition: name for name, definition in definitions.items()}
        if any(registered.get(item) not in circle for item in direct):
            raise PeopleError("review the direct grant before combining it with a circle")
    return named_scope(circle, [])


def named_scope(circle, direct):
    names = sorted(set(circle) | set(direct))
    return {"names": names} if names else []

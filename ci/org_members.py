"""An org-sized roster for the org recipes: many members, set through People's own commands.

An org is not a code path. It is a shared database with many members and the roles
People's presets give them. LastDB and the relay see only the grants. The recipes
keep a few real nodes and add key-only members: each is a fresh identity made offline
(`lastdb admin backup init`) with its contact file (`lastdb share contact`), and no
daemon runs for it. People saves each contact and grants it a role:

- `read` and `submit` (Share) members through one circle per role, linked to the database;
- `write` (Org) members through `people grant set --write write`, one command each.
  A circle link cannot give `write`.
"""

from concurrent.futures import ThreadPoolExecutor
import re
import time

from node import execute
from people_app import people
from share_node import report
from support import OperationError, decode_json, require


NODE_KEY = re.compile(r"[0-9a-f]{64}\Z")
# The write scope `people grant set --write` takes for each chain role.
SCOPE = {"read": "read", "submit": "all", "write": "write"}
CIRCLES = {"read": "org-readers", "submit": "org-contributors"}


def fail(code, detail):
    raise OperationError(code, command_output=(detail, ""))


def key_only(programs, root, counts):
    """Fresh offline identities, as `{role: [(name, node key, contact file)]}`."""
    programs.verify()
    base = root / "members"
    base.mkdir(mode=0o700)
    lastdb = str(programs.directory / "lastdb")
    roles = [role for role in ("read", "submit", "write") for _ in range(counts.get(role, 0))]

    def make(item):
        index, role = item
        home = base / ("m%03d" % index)
        contact = base / ("m%03d.contact" % index)
        execute([lastdb, "admin", "backup", "init", "--into", str(home),
                 "--recovery-phrase-out", str(home / "recovery-phrase.txt"), "--json"],
                programs.environment, timeout=60)
        raw = execute([lastdb, "--data-dir", str(home), "share", "contact", "--out", str(contact)],
                      programs.environment, timeout=60)
        key = decode_json(raw)["recipient_public_key"]
        require(isinstance(key, str) and NODE_KEY.fullmatch(key), "org_member_key")
        return role, ("%s %03d" % (role.capitalize(), index), key, contact)

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=4) as pool:
        made = list(pool.map(make, enumerate(roles)))
    members = {role: [row for made_role, row in made if made_role == role] for role in counts}
    keys = [key for rows in members.values() for _name, key, _contact in rows]
    require(len(set(keys)) == len(roles), "org_member_keys_distinct")
    report("Made %d key-only member identities offline in %.0fs. No daemon runs for them."
           % (len(roles), time.monotonic() - started))
    return members


def save_contacts(publisher, members):
    started = time.monotonic()
    count = 0
    for rows in members.values():
        for name, key, contact in rows:
            saved = people(publisher, "person", "add", name, "--node-key", key, "--contact", str(contact))
            require(saved.get("nodeKey") == key, "org_contact_saved")
            count += 1
    report("People saved %d verified contacts in %.0fs." % (count, time.monotonic() - started))


MOVED = "sharing changed since the preview"


def sharing_change(publisher, database, *arguments, grant_length=None):
    """Apply one People sharing change and require that the database confirmed it.

    The owner's node renews grants while People works, so the grant chain can move
    between People's read and its write. People then refuses the stale preview
    (the owner runs the command again) or leaves the update pending (`people db
    retry` resumes it). Those are People's documented paths, so the recipe follows
    them, at most four times. Any other refusal fails the run.
    """
    result = None
    for _attempt in range(4):
        try:
            if result is None:
                result = people(publisher, *arguments, "--apply", grant_length=grant_length)
            else:
                result = people(publisher, "db", "retry", database, grant_length=grant_length)
        except OperationError as error:
            if result is not None or MOVED not in ((error.command_output or ("",))[0] or ""):
                raise
            time.sleep(1)
            continue
        rows = [row for row in result.get("databases") or [] if row.get("databaseId") == database]
        if result.get("applied") is True and not result.get("pending") \
                and all(row.get("status") == "confirmed" for row in rows):
            return result
        time.sleep(1)
    rows = (result or {}).get("databases") or []
    fail("org_sharing_change_pending", "command=%s statuses=%s errors=%s" % (
        " ".join(arguments[:2]), [row.get("status") for row in rows],
        [str(row.get("error"))[:120] for row in rows if row.get("error")]))


def grant_role(publisher, database, key, role, grant_length=None):
    """One person's own grant at a chain role, through `people grant set`."""
    return sharing_change(publisher, database, "grant", "set", database, key, "--write", SCOPE[role],
                          grant_length=grant_length)


def apply_presets(publisher, database, members, *, grant_length=None, suffix=""):
    """Give every key-only member its role: a circle for readers, one for contributors,
    and the Org preset (`--write write`) for each writer."""
    started = time.monotonic()
    for role, circle in CIRCLES.items():
        keys = [key for _name, key, _contact in members.get(role, [])]
        if keys:
            sharing_change(publisher, database, "circle", "set", circle + suffix, "--members", ",".join(keys),
                           "--link", "%s=%s" % (database, SCOPE[role]), grant_length=grant_length)
    for _name, key, _contact in members.get("write", []):
        grant_role(publisher, database, key, "write", grant_length)
    counts = {role: len(rows) for role, rows in members.items()}
    report("People applied its presets to %d key-only members in %.0fs: %d read and %d submit through "
           "two circles, %d write through the Org preset."
           % (sum(counts.values()), time.monotonic() - started, counts.get("read", 0),
              counts.get("submit", 0), counts.get("write", 0)))


def expected_roles(members, real):
    """`{node key: role}` for the key-only members and the real nodes (`{key: role}`)."""
    roles = {key: role for role, rows in members.items() for _name, key, _contact in rows}
    roles.update(real)
    return roles


def sharing_view(publisher, database):
    sharing = people(publisher, "db", "show", database).get("sharing") or {}
    if sharing.get("status") == "unavailable":
        fail("org_roster_unavailable", "httpStatus=%s" % sharing.get("httpStatus"))
    return sharing


def roster(publisher, database):
    """`{node key: role}` of the active members, from `people db show`."""
    return {row.get("nodeKey"): row.get("role") for row in sharing_view(publisher, database).get("members") or []
            if row.get("state") == "active" and row.get("nodeKey") != "any"}


def tally(roles):
    counts = {"read": 0, "submit": 0, "write": 0}
    for role in roles.values():
        counts[role] = counts.get(role, 0) + 1
    return counts


def expect_roster(publisher, database, expected, stage):
    """The signed grants name exactly the expected members and roles, in both People views."""
    found = roster(publisher, database)
    if found != expected:
        wrong = sorted(key for key in set(found) | set(expected) if found.get(key) != expected.get(key))
        fail(stage, "members=%d expected=%d differing=%d first=%s found=%s expected_role=%s" % (
            len(found), len(expected), len(wrong), wrong[0][:12], found.get(wrong[0]), expected.get(wrong[0])))
    listed = {row.get("nodeKey"): row.get("role") for row in people(publisher, "grant", "list", database)
              if row.get("databaseId") == database}
    if listed != expected:
        fail(stage + "_grant_list", "listed=%d expected=%d" % (len(listed), len(expected)))
    return tally(found)

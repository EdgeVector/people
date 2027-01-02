"""Owner changes to sharing. Each one previews first and applies only on request."""

import json
import os
import time
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from circle_store import encoded
from circles import role_named
from lastdb import PeopleError
from sharing import member_row


# A new circle's ID comes from its name, so a preview and its apply agree.
CIRCLE_IDS = uuid5(NAMESPACE_URL, "people/circle")
RESOLUTIONS = {"keep": "keepDirect", "people": "usePeople"}
PUBLIC_READ = "any"


def same_circle(row, selector):
    return selector == row["id"] or selector.casefold() == row["name"].casefold()


def new_circle_id(name, taken):
    """Derive an unused ID from the name. A renamed circle keeps the ID its old name gave it."""
    attempt = 0
    while True:
        identity = str(uuid5(CIRCLE_IDS, f"{name.casefold()}#{attempt}"))
        if identity not in taken:
            return identity
        attempt += 1


def parse_review(app, entries):
    """Turn `DATABASE:PERSON=keep|people` choices into a review keyed by database ID."""
    parsed = []
    for entry in entries or []:
        target, _, choice = entry.rpartition("=")
        database, _, person = target.partition(":")
        if choice not in RESOLUTIONS or not database or not person:
            raise PeopleError("write --resolve as DATABASE:PERSON=keep or DATABASE:PERSON=people")
        parsed.append((database, person, RESOLUTIONS[choice]))
    if not parsed:
        return {}
    rows = app.sharing.databases()
    keys = app.resolve_people([person for _, person, _ in parsed], known=False)
    review = {}
    for (database, _, choice), key in zip(parsed, keys):
        review.setdefault(app.selected(database, rows)["id"], {})[key] = choice
    return review


def circle_set(app, name, *, members=None, links=(), unlink=(), rename=None, review=None,
               apply=False, token=None, defer=False):
    """Create a circle or replace the named parts of an existing one."""
    circles = app.reusable_circles.load().circles
    current = next((row for row in circles if same_circle(row, name)), None)
    rows = app.sharing.databases()
    roles = dict(current["links"]) if current else {}
    for link in links:
        database, separator, role = link.partition("=")
        if not separator:
            raise PeopleError("write --link as DATABASE=read, DATABASE=submit or DATABASE=write")
        roles[app.owned_whole(database, rows)["id"]] = role_named(role)
    for database in unlink:
        roles.pop(database if database in roles else app.selected(database, rows)["id"], None)
    circle = {
        "id": current["id"] if current else new_circle_id(name, {row["id"] for row in circles}),
        "name": rename or (current["name"] if current else name),
        "members": (app.resolve_people(members) if members is not None
                    else current["members"] if current else []),
        "links": roles,
    }
    result = app.reusable_circles.change({"circle": circle, "review": review}, apply=apply, token=token,
                                         defer=defer)
    return {**result, "circle": circle}


def circle_remove(app, selector, *, review=None, apply=False, token=None, defer=False):
    circle = app.circle(selector)
    result = app.reusable_circles.change({"circle": circle, "remove": True, "review": review},
                                         apply=apply, token=token, defer=defer)
    return {**result, "circle": circle}


def grant_direct(app, operation, database, person, role, *, review=None, apply=False, token=None):
    """Give one person their own grant on an owned whole-database share. Grants only add."""
    if public_read_selector(app, person):
        return grant_any(app, database, role, remove=False, apply=apply, token=token)
    change = {"operation": operation, "databaseId": app.owned_whole(database)["id"],
              "nodeKey": app.resolve_people([person])[0], "role": role_named(role)}
    return app.sharing_requests.owner_change(change, review, apply=apply, token=token)


def grant_remove(app, database, person, *, review=None, apply=False, token=None):
    """Remove one person's own grant: LastDB stops renewal, and access ends at the current grant end."""
    if public_read_selector(app, person):
        return grant_any(app, database, None, remove=True, apply=apply, token=token)
    change = {"operation": "removePersonGrant", "databaseId": app.owned_whole(database)["id"],
              "nodeKey": app.resolve_people([person])[0]}
    return app.sharing_requests.owner_change(change, review, apply=apply, token=token)


def public_read_selector(app, person):
    """Literal `any` is public read, unless a saved contact already uses that name."""
    if person != PUBLIC_READ:
        return False
    named = [row for row in app.people.address_book()
             if row["display_name"].casefold() == PUBLIC_READ]
    if named:
        raise PeopleError("a saved contact is named any; use that person's node key, "
                          "or rename the contact to grant public read")
    return True


def grant_any(app, database, role, *, remove, apply=False, token=None):
    """Public read on grant#any through the People CLI (same LastDB grant path as person grants)."""
    if not remove and role_named(role) != "read":
        raise PeopleError("public read (any) allows only --role read")
    row = app.owned_whole(database)
    database_id = row["id"]
    change = {"operation": "removePersonGrant", "databaseId": database_id, "nodeKey": PUBLIC_READ}
    if not remove:
        change = {**change, "operation": "setPersonGrant", "role": "read"}
    with app.circles.lock():
        if app.sharing.pending_edit(database_id):
            raise PeopleError("finish the pending sharing update for the affected database before changing it again")
        config = app.sharing.configuration(database_id)
        preview, ops, until_ms = any_preview(row, change, config, remove=remove)
        if not apply:
            return {**preview, "applied": False}
        if token not in (None, preview["token"]):
            raise PeopleError("sharing changed since the preview; review the changes again")
        return any_apply(app, row, preview, ops, until_ms, remove=remove)


def any_preview(row, change, config, *, remove):
    database_id = row["id"]
    members = list(config["members"])
    has_any = config.get("any") == "read"
    now = int(time.time() * 1000)
    renewing = (config.get("renewUntil") or {}).get(PUBLIC_READ, 0) > now
    ends = config.get("grantEnds") or {}
    tip = {key: config[key] for key in ("entryHash", "writerSeq") if key in config}
    until_ms = ends.get(PUBLIC_READ) if type(ends.get(PUBLIC_READ)) is int else None
    if remove:
        if not has_any:
            raise PeopleError("this database has no public read grant")
        ops = [] if not renewing else [{"op": "remove", "nodeKey": PUBLIC_READ}]
        before = next(member for member in members if member["nodeKey"] == PUBLIC_READ)
        changes = [{"nodeKey": PUBLIC_READ, "before": before, "after": None}]
    else:
        ops = [] if has_any and renewing else [{"op": "grant", "nodeKey": PUBLIC_READ, "role": "read"}]
        active = member_row(PUBLIC_READ, "read")
        # Roster unchanged when public read is already active; a grant only restarts renewal.
        changes = ([] if has_any else
                   [{"nodeKey": PUBLIC_READ, "before": None, "after": active}])
    fingerprint = sha256(encoded([change, tip, ops]).encode()).hexdigest()
    preview = {
        "token": fingerprint, "subjectName": PUBLIC_READ, "change": change,
        "contactNames": {PUBLIC_READ: PUBLIC_READ},
        "databases": [{"databaseId": database_id, "name": row.get("name"), **tip, "changes": changes}],
    }
    if until_ms is not None and remove:
        preview["untilMs"] = until_ms
    return preview, ops, until_ms


def any_apply(app, row, preview, ops, until_ms, *, remove):
    database_id = row["id"]
    if not ops:
        result = {**preview, "applied": True,
                  "databases": [{**preview["databases"][0], "status": "confirmed"}]}
        if remove and until_ms is not None:
            result["untilMs"] = until_ms
            result["databases"][0]["untilMs"] = until_ms
        return result
    if remove:
        receipt = app.sharing.remove_member(database_id, PUBLIC_READ)
        tip = {key: receipt[key] for key in ("entryHash", "writerSeq", "untilMs", "renewUntilMs")}
        return {**preview, "applied": True, "untilMs": tip["untilMs"], "renewUntilMs": tip["renewUntilMs"],
                "databases": [{"databaseId": database_id, "name": row.get("name"),
                               "status": "confirmed", **tip}]}
    receipt = app.sharing.grant(database_id, PUBLIC_READ, "read")
    tip = {key: receipt[key] for key in ("entryHash", "writerSeq") if key in receipt}
    return {**preview, "applied": True,
            "databases": [{"databaseId": database_id, "name": row.get("name"),
                           "status": "confirmed", **tip}]}


def retry(app, database=None, review=None):
    """Resume saved sharing updates for one database, or for every database that has one."""
    database_id = app.sharing.owned(database)["id"] if database else None
    reusable = app.reusable_circles
    with app.circles.lock():
        if database_id:
            app.sharing.resume_pending(database_id)
        pending = reusable.load().pending
        if not [item for item in pending if database_id in (None, item)]:
            return {"applied": True, "databases": [], "pending": pending}
        args = {"review": review, **({"databaseId": database_id} if database_id else {})}
        preview = reusable.edit_locked(args)
        return {**reusable.edit_locked({**args, "token": preview["token"]}, apply=True), "applied": True}


def invite(app, database, person=None, *, name=None, contact=None, open_link=False, out=None):
    """Mint a People consent code after a chain grant (or Deliver grant#any)."""
    receipt = mint_invite(app, database, person, name, contact, open_link)
    if out is None:
        return receipt
    # The consent lets its recipient open the database. Keep the file owner-readable only.
    descriptor = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        os.fchmod(descriptor, 0o600)
        stream.write(receipt["consent"])
    kept = {key: receipt[key] for key in ("databaseId", "entryHash", "writerSeq", "publisher")
            if key in receipt}
    return {**kept, "out": str(out)}


def mint_invite(app, database, person, name, contact, open_link):
    database = app.sharing.owned(database)
    if open_link:
        if person is not None or contact is not None or name is not None:
            raise PeopleError("use --open alone to mint a Deliver consent code")
        return app.open_consent(database)
    if person is None:
        raise PeopleError("name the person to invite, or pass --open for Deliver")
    if contact is not None:
        if name is None:
            raise PeopleError("give --name with --contact")
        key = app.remember_file(person, name, contact)["nodeKey"]
    else:
        key = app.resolve_people([person])[0]
    return app.invite_consent(database, key)


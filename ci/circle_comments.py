"""Comment ownership, schema upgrade, and proposal settlement for people-circles.

Proposals settle on the signed chain. Status comes from the write status call and
local record reads — not LastDB Cloud mutation-log inbox/list APIs.
"""

import uuid

from circle_report import (
    cell, check, comment_line, delete_line, fail, mark, require_absent, saw, status_text,
    wait, wait_pages,
)
from people_app import observe_access, owned_item, pick, read_records, sdk, write_owned
from rule_refusal import send_doomed
from support import OperationError, summary


def _recipe():
    import people_circles as recipe
    return recipe


def standard_comment(database, definition, key, text, author):
    recipe = _recipe()
    update = recipe.mutation(recipe.STANDARD_COMMENT, definition, key, text)
    update["key_value"] = {"hash": "seed-album", "range": key}
    update["record"] = {
        "target": {"database": database, "schema": recipe.ALBUM, "key": "seed"},
        "author_id": author,
        "created_at": "2026-11-14T00:00:00Z",
        "social_comment_text": text,
    }
    return update


def standard_rows(node, database):
    recipe = _recipe()
    rows = read_records(node, database, recipe.STANDARD_COMMENT, [
        {"hash": "seed-album", "range": "publisher"}, {"hash": "seed-album", "range": "receiver"},
    ])
    return {row["key"]["range"]: row for row in rows}


def texts(rows):
    found = {}
    if not isinstance(rows, dict):
        return found
    for key, row in rows.items():
        fields = row.get("fields") if isinstance(row, dict) else None
        value = fields.get("social_comment_text") if isinstance(fields, dict) else None
        if isinstance(value, str):
            found[key] = value
    return found


def replace_comment(update, row, text):
    return {
        **update, "mutation_type": "replace", "expected": {"type": "revision", "revision": row["revision"]},
        "record": {**row["fields"], "social_comment_text": text},
    }


def member_author(row, node_key, author_field, code):
    fields = row.get("fields") if isinstance(row, dict) else None
    author = fields.get("author_id") if isinstance(fields, dict) else None
    match = (isinstance(row, dict) and row.get("created_by") == node_key
             and row.get("updated_by") == node_key and author == author_field)
    check(match, code, "%s author_id=%s" % (cell("own", row, "social_comment_text"), mark(author)))


def refuse_created_by(node, database, definition):
    update = standard_comment(database, definition, "forged-author", "Refused", "spoofed-author")
    inside, named = owned_item(database, update), owned_item(database, update)
    inside["record"] = {**inside["record"], "created_by": "forged"}
    named["created_by"] = "forged"
    from share_node import exchange
    for item in (inside, named):
        try:
            exchange(node, "POST", "/app/write", {"mutations": [item]})
        except OperationError as error:
            status = (error.socket_refusal or {}).get("status")
            check(status == 400, "created_by_write_refused", saw("write", status=status))
        else:
            fail("created_by_write_refused", saw("write", accepted=1))


def exercise_comment_ownership(publisher, recipient, database, definitions, reader):
    recipe = _recipe()
    definition = definitions[recipe.STANDARD_COMMENT]
    owner_comment = standard_comment(database, definition, "publisher", "Publisher wrote this", reader)
    mine = standard_comment(database, definition, "receiver", "Ana wrote this", "spoofed-author")
    refuse_created_by(publisher, database, definition)
    write_owned(publisher, database, owner_comment)
    queue_and_restart(publisher, recipient, database, [mine], outcomes=["published"])
    expected = {"publisher": "Publisher wrote this", "receiver": "Ana wrote this"}
    named = (("publisher", publisher), ("Ana", recipient))
    pages = _comments(named, database, expected, "standard_comments_visible")
    _authors(pages, reader, "spoofed-author", "standard_verified_author", True)
    current = standard_rows(publisher, database)["receiver"]
    write_owned(publisher, database, replace_comment(mine, current, "Moderated by publisher"))
    expected["receiver"] = "Moderated by publisher"
    moderated = _comments((("Ana", recipient),), database, expected, "standard_publisher_edit_visible")[0]
    edit = replace_comment(mine, moderated["receiver"], "Edited by Ana")
    edit["record"]["author_id"] = "spoofed-editor"
    cross_author = replace_comment(owner_comment, moderated["publisher"], "Forbidden edit")
    # Ana only created her own comment. Her edit of the publisher's is refused by her own node,
    # or by the publisher when her node is from before lastdb#2041.
    queue_and_restart(publisher, recipient, database, [cross_author, edit], outcomes=["not_accepted", "published"],
                      refusable={0: "not_record_creator"})
    expected["receiver"] = "Edited by Ana"
    pages = _comments(named, database, expected, "standard_comment_edit_applied")
    _authors(pages, reader, "spoofed-editor", "standard_edited_author_unchanged", False)
    # The member proposal must name Ana's revision. The publisher stamps a different one.
    current = next(page for (name, _node), page in zip(named, pages) if name == "Ana")["receiver"]
    delete = {**mine, "mutation_type": "delete", "record": {},
              "expected": {"type": "revision", "revision": current["revision"]}}
    queue_and_restart(publisher, recipient, database, [delete], outcomes=["published"])
    expected.pop("receiver")
    wait_pages(named, "standard_own_delete_applied", lambda node: _delete_view(node, database),
               _gone(expected), delete_line)
    recipe.report("Ana edited and deleted her own comment. The publisher did not accept her edit of the publisher's comment.")


def exercise_upgrade(publisher, recipient, database, previous):
    recipe = _recipe()
    new = recipe.declare(publisher, database, recipe.COMMENT, expanded=True)
    check(new != previous, "circle_schema_upgrade_new_definition", saw("definition", changed=new != previous))
    seeded = recipe.mutation(recipe.COMMENT, new, "upgrade-seed", "Seeded after the upgrade")
    seeded["record"]["caption"] = "Keep the optional field"
    write_owned(publisher, database, seeded)
    recipe.wait_text("Ana", recipient, database, recipe.COMMENT, "upgrade-seed", "Seeded after the upgrade",
                     "circle_upgraded_record_received")
    observe_access(recipient, database, "active", role="submit")
    # Ana holds submit, so the publisher accepts her change only to a record she
    # created. She creates the record that she then edits.
    mine = recipe.mutation(recipe.COMMENT, new, "upgrade", "Before edit")
    mine["record"]["caption"] = "Keep the optional field"
    queue_and_restart(publisher, recipient, database, [mine], outcomes=["published"])
    recipe.wait_text("Ana", recipient, database, recipe.COMMENT, "upgrade", "Before edit",
                     "circle_upgraded_own_record")
    current = recipe.query(recipient, database, recipe.COMMENT, "upgrade")[0]
    update = recipe.mutation(recipe.COMMENT, new, "upgrade", "After edit")
    update.update(mutation_type="replace", expected={"type": "revision", "revision": current["revision"]},
                  record={**current["fields"], "text": "After edit"},
                  source_file_name="replacement.txt", metadata={"share_author": "replacement-author"})
    stale = {**update, "record": {**update["record"], "text": "Stale edit"}}
    queue_and_restart(publisher, recipient, database, [update, stale], outcomes=["published", "not_accepted"])
    for name, node in (("publisher", publisher), ("Ana", recipient)):
        recipe.wait_text(name, node, database, recipe.COMMENT, "upgrade", "After edit",
                         "circle_upgraded_record_edited")
        row = recipe.query(node, database, recipe.COMMENT, "upgrade")
        found = row[0] if row else None
        fields = found.get("fields") if isinstance(found, dict) else None
        check(fields == update["record"], "circle_upgraded_fields_preserved",
              "%s %s" % (cell(name, found, "text"), cell("cap", found, "caption")))
        recipe.wait_text(name, node, database, recipe.COMMENT, "allowed", "From Ana",
                         "circle_old_records_preserved")
    recipe.report("Ana edited the upgraded Comment at the same sharing revision. The added field and the older record remained. The stale edit was not accepted.")
    return new


def verify_results(recipient, database, queued):
    results = sdk(recipient, "write-status", database=database, ids=[*queued, str(uuid.uuid4())])
    found = _statuses(results)
    # published (accepted), not_accepted (the publisher said no), unknown (never submitted: the
    # last id, and the second when Ana's own node refused that change before it sent it).
    check(found in (["published", "not_accepted", "unknown"], ["published", "unknown", "unknown"]),
          "circle_sdk_final_proposal_results", "statuses=%s n=%s" % (status_text(found), len(found)))
    _recipe().report("The receiving SDK read the final outcome of each of Ana's proposals by UUID.")


def verify_settled_retry(publisher, recipient, database, update, mutation_id):
    recipe = _recipe()
    del publisher
    _same_database(recipient, database)
    recipe.submit(recipient, database, update, mutation_id=mutation_id)
    results = sdk(recipient, "write-status", database=database, ids=[mutation_id])
    found = _statuses(results)
    check(found == ["published"], "circle_retry_preserves_outcome",
          "statuses=%s n=%s" % (status_text(found), len(found)))
    recipe.report("Ana retried a settled mutation with the same UUID and operation. Its published outcome stayed the same.")


def queue_and_restart(publisher, recipient, database, updates, *, check_status=False, outcomes=None,
                      refusable=None):
    """Submit while the publisher is down; settle via the write status call after restart.

    The publisher decides every id it receives: published or not_accepted. outcomes, when
    given, names the final status of each update in order. refusable maps the position of
    an update the record rule does not accept to the code its own node refuses it with
    (`rule_refusal`). A refused update is never sent, and its id stays `unknown`.
    """
    recipe = _recipe()
    _same_database(recipient, database)
    publisher.stop()
    try:
        queued, refused = _queue(recipe, recipient, database, updates, refusable or {})
        if check_status:
            results = sdk(recipient, "write-status", database=database, ids=queued)
            found = _statuses(results)
            pending = ["unknown" if index in refused else "pending" for index in range(len(queued))]
            check(isinstance(results, list) and found == pending,
                  "circle_sdk_proposals_pending", "statuses=%s n=%s" % (status_text(found), len(found)))
        summary("Proposals stayed pending on the member while the publisher was stopped."
                + (" The member's own node refused %s by the record rule, and did not send it."
                   % len(refused) if refused else ""))
    finally:
        publisher.start()

    def settled(rows):
        statuses = _statuses(rows)
        return len(statuses) == len(queued) and all(
            item == "unknown" if index in refused else item in ("published", "not_accepted")
            for index, item in enumerate(statuses))

    final = wait("circle_publisher_consumed_submissions",
                 lambda: sdk(recipient, "write-status", database=database, ids=queued),
                 settled,
                 lambda rows, reason: "%s statuses=%s" % (reason, status_text(_statuses(rows))))
    found = _statuses(final)
    if outcomes is not None:
        outcomes = ["unknown" if index in refused else outcome for index, outcome in enumerate(outcomes)]
        check(found == outcomes, "circle_proposal_outcomes",
              "statuses=%s want=%s" % (status_text(found), status_text(outcomes)))
    return queued


def _queue(recipe, recipient, database, updates, refusable):
    """Submit each update. Returns the ids, and the positions the member's own node refused."""
    queued, refused = [], set()
    for index, update in enumerate(updates):
        code = refusable.get(index)
        if code is None:
            queued.append(recipe.submit(recipient, database, update))
            continue
        mutation_id, was_refused = send_doomed(recipient, database, update, code, "circle_doomed_submission")
        queued.append(mutation_id)
        if was_refused:
            refused.add(index)
    return queued, refused


def _comments(named, database, expected, stage):
    def read(node):
        return standard_rows(node, database)

    def done(pages):
        return all(isinstance(page, dict) and texts(page) == expected for page in pages)

    return wait_pages(named, stage, read, done, comment_line)


def _authors(pages, reader, author_field, code, publisher_author):
    for page in pages:
        member_author(page["receiver"], reader, author_field, code)
        if publisher_author:
            row = page.get("publisher") if isinstance(page, dict) else None
            created = row.get("created_by") if isinstance(row, dict) else None
            check(created not in (None, reader), "standard_author_field_is_not_creator",
                  cell("pub", row, "social_comment_text"))


def _delete_view(node, database):
    return standard_rows(node, database), _recipe().query(node, database, "social/Album", "member-album")


def _gone(expected):
    def done(pages):
        return all(isinstance(item, tuple) and isinstance(item[0], dict)
                   and texts(item[0]) == expected and not item[1] for item in pages)
    return done


def _statuses(results):
    if not isinstance(results, list):
        return []
    return [row.get("status") if isinstance(row, dict) else None for row in results]


def _same_database(node, database):
    chosen = pick(node, "write", database)
    match = isinstance(chosen, dict) and chosen.get("databaseId") == database
    check(match, "circle_picker_write", saw("picker", id_match=match))


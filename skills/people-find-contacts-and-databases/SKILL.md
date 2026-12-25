---
name: people-find-contacts-and-databases
description: "Resolve a People contact, circle, or LastDB database and verify the exact member key and access before acting."
---

# Find contacts and databases

- Use `people person list` and `people person show "$person"` to identify a contact and the databases you share. For a new contact, the person makes their contact file on their own node with `people contact --out "$contact_file"`, which prints their node key. Verify that node key through a trusted separate channel before `people person add "$name" --node-key "$key" --contact "$contact_file"`. People accepts only a contact made with `people contact`.
- Use `people db list` and `people db show "$database_id"` to identify the intended database, roster and pending change. Use `people circle list`, `people circle show "$circle"` or `people grant list "$database_id"` for group and direct access.
- For a content app's target, use `people pick-database --intent read --database "$database_id"` or choose `write` to check a write target. A write target may support direct publication or proposals. Read the actual role.

## Names

A contact name selects without regard to case. People refuses `person add`, `person rename` and `invite --contact --name` when another contact has that name. If two stored contacts already share a name, use the node key (or the exact spelling when they differ only by case). `people person list --prefix "$text"` lists the contacts whose names start with that text.

## Output

A command prints JSON when its output is piped or with `--json`, and a plain table on a terminal. `person list` is an array of `{name, nodeKey, addedAt}`. `person show` is `{person, outgoing, incoming}`. A failure prints one `people:` line on standard error and exits non-zero; there is no JSON error object.

Use stable IDs for a mutation when names overlap. A successful name lookup alone does not verify a node key.

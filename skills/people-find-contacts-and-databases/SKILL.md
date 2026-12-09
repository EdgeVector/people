---
name: people-find-contacts-and-databases
description: "Resolve a People contact, circle, or LastDB database and verify the exact member key and access before acting."
---

# Find contacts and databases

- Use `people person list` and `people person show "$person"` to identify a contact and the databases you share. For a new contact, verify the person's public node key through a trusted separate channel before `people person add "$name" --node-key "$key" --contact "$contact_file"`.
- Use `people db list` and `people db show "$database_id"` to identify the intended database, roster and pending change. Use `people circle list`, `people circle show "$circle"` or `people grant list "$database_id"` for group and direct access.
- For a content app's target, use `people pick-database --intent read --database "$database_id"` or choose `write` to check a write target. A write target may support direct publication or proposals. Read the actual role.

Use stable IDs for a mutation when names overlap. A successful name lookup alone does not verify a node key.

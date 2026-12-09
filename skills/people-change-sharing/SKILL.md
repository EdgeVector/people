---
name: people-change-sharing
description: "Create or inspect a share and change People circle or direct grants with an exact preview and readback."
---

# Change sharing

1. Resolve the database ID and each contact's node key. If the user asks to create a database, `people db create "$name" --org` creates an empty organization database. A content app's setup must declare its schemas before inviting members.
2. For existing grants, preview `people grant set "$database_id" "$person" --role "$role"` or a `people circle set` with the requested members and links. Read the whole preview, including the stronger roles from other grant sources.
3. Apply the authorized preview with the same arguments plus `--apply --token "$token"`. Use `read` for viewing, `submit` for proposals or eligible own-record changes, and `write` for direct writes. A grant applies to the whole database. For an unfinished update, inspect the state and use `people db retry "$database_id"` to resume it.
4. Verify the result with `people db show "$database_id"` and `people grant list "$database_id"`. Grant removal stops renewal. Report the observed access end rather than claiming immediate removal.

Use `people request show "$request_id"` to see an app's proposed change before approving or declining it.

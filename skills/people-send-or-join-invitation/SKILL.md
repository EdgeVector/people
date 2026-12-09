---
name: people-send-or-join-invitation
description: "Prepare, inspect, and join a People single-use invitation for a LastDB app or use a verified contact's hand-off code."
---

# Send or join invitation

## Single-use app invitation

The publisher must own the target database and prepare the intended app's schemas. Create an operation UUID, persist it privately before the call, and run `people invitation create "$database_id" --app "$app_id" --role "$role" --request-id "$operation_id" --serve`. Keep the publisher worker available. Deliver the link only to the authorized recipient.

On the recipient node, pass the link on stdin to `people invitation inspect --app "$app_id"`. Verify the intended publisher, database, role and end. For an approved join, pass the link on stdin to `people invitation join --app "$app_id" --request-id "$join_id"`, with a retained UUID for that join. Use the app's worker or `people invitation process --watch` to advance the saved operation. Verify `people invitation status "$join_id"` reaches ready, then read a known app record.

Retrying the same operation UUID resumes the same operation. An invitation is private. Waiting or downloading is not confirmation the board or other app data is ready.

## Existing-contact hand-off

For an existing chain grant, `people invite "$database_id" "$person" --out "$private_file"` creates a consent file. On the receiving node, use `people db accept "$private_file" --publisher "$verified_key"` with the independently verified publisher key.

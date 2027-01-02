---
name: people-change-sharing
description: "Create or inspect a share and change People circle or direct grants with an exact preview and readback."
---

# Change sharing

1. Resolve the database ID and each contact's node key. If the user asks to create a database, `people db create "$name" --org` creates an empty organization database, and `people db create "$name" --app "$app_id"` creates a share with an installed app's schemas in place. Otherwise a content app's setup must declare its schemas before inviting members.
2. For existing grants, preview `people grant set "$database_id" "$person" --role "$role"` or a `people circle set` with the requested members and links. Read the whole preview, including the stronger roles from other grant sources. For public read, preview `people grant set "$database_id" any --role read` (only `read` is allowed for `any`).
3. Apply the authorized preview with the same arguments plus `--apply --token "$token"`. Use `read` for viewing, `submit` for proposals or eligible own-record changes, and `write` for direct writes. A grant applies to the whole database. For an unfinished update, inspect the state and use `people db retry "$database_id"` to resume it.
4. Verify the result with `people db show "$database_id"` and `people grant list "$database_id"`. Grant removal stops renewal (`people grant remove "$database_id" any` for public read). Report the observed access end (`untilMs`) rather than claiming immediate removal.

## App requests

1. `people request list` returns `{requests, nextCursor}`. Each request has `requestId`, `appId` and `databaseId`. Pass `--cursor "$nextCursor"` while it is not null.
2. `people request show "$request_id"` returns the proposed `change` and its `status`. While it is `awaitingApproval`, it also previews the access change, with a `token` when the change can be applied. It changes no access.
3. `people request approve "$request_id" --token "$token"` applies the change at once; there is no `--apply` step. With the token, People refuses if the change no longer matches the preview. `--resolve DATABASE:PERSON=keep|people` settles a grant made outside People; give it to `show` and `approve` alike.
4. `people request decline "$request_id"` is final, and works only while the request awaits approval. Approve or decline only what the owner authorized.

## Unfinished updates

`people db retry "$database_id"` (or `people db retry` for all) resumes saved updates and applies them without a preview, so inspect `people db show "$database_id"` first. The reply reports `applied`, a `status` for each database, and what is still `pending`.

Output is JSON when piped or with `--json`. A failure prints one `people:` line on standard error and exits non-zero.

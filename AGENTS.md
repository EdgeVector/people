# People

People is the command-line address book and sharing settings for LastDB. It
moved out of `EdgeVector/lastdb` on 2026-11-16.

- People 1.1 adds `invitation create/join/status/cancel/process` and the matching
  client methods. Invitation policy, private per-home journals and foreground
  workers live in `src/invitation*.py` and `src/invitations.py`. Generic crypto
  and mailbox I/O use `POST /app/v6/x/mailbox` through `src/mailbox.py`; grants and
  received database acceptance use the existing `databases` extension. Never
  replace a native grant receipt/idempotency marker with a People-only claim.
  The daemon does not run a People invitation worker. VectorPlace owns a
  foreground worker process group for its server lifetime; CLI callers run
  `people invitation process --watch`. Keep legacy consent commands for existing installs.
- The private LastDB Cloud main-only mailbox proof runs `ci/people_invitations.py`
  at an exact reviewed People source. It uses three fresh
  synthetic identities: one enrolled publisher and two accountless recipients.
  It proves private request/reply, ordinary submit writes and a later replace,
  creator/extension refusals, single use, cancellation and worker recovery.
  The private workflow supplies `LASTDB_CI_PUBLISHER_PROVISION`; the shared
  `ci/lib/people_paid_publisher.py` context calls `provision ACCOUNT` after
  enrollment and always `cleanup ACCOUNT` in finally. No paid credential or
  role belongs in public People CI. Keep it bounded and opt-in; reference_relay
  gains no billing/cloud service code. Never retain invitation or join material.
  Its CI-only `LASTDB_CI_APP_ENVIRONMENT` target defaults to `dev`; `prod`
  requires that trusted private main context and `RELAY_URL` exactly equal to
  the selected native source's compiled PROD origin. The shared
  `ci/lib/people_app_environment.py` validates a complete mailbox profile and
  forbids ambient native routing overrides. Publisher enrollment uses normal
  native self-serve connect for that target; recipients stay accountless.
  This target never changes the legacy DEV-only sharing entry points.
  The trusted private main context requires a non-People `EdgeVector/` workflow on `refs/heads/main`.
  The existing AWS role remains the authority; target/origin checks still apply.
  Selected-source endpoint profiles use `cloud_api`; there is no alias and
  no URL fallback.
  Post-cleanup signed runtime qualification sets
  `LASTDB_CI_REQUIRE_PAID_TARGET_GUARD=1` to require the real opposite-target
  paid voucher/upload refusals. Foundation source-handoff runs leave it off
  and explicitly report that qualification as deferred, not passed.

- People 2.0 makes and checks contacts itself (`src/contact.py`, command
  `people contact [--out FILE]`). The contact text is `people-contact-v1.` plus
  the mailbox `sign` statement for the purpose `people.contact.v1` over
  `{"v": 1, "node_key", "encryption_key"}`. `person add --contact` checks it
  with mailbox `verify` and requires one key: the signer, the payload's
  `node_key` and the owner's `--node-key`. There is one format and no reader
  for a contact file LastDB made. Do not run a `lastdb` command to make or
  check a contact from `src/`, `client/` or `ci/`. LastDB binds a
  statement to its caller, so both commands require the launcher's
  `LASTDB_APP=people`, as invitations do, and stop on the owner socket.
  Recipes take a node key and a contact file from `people contact` on a
  running node (`own_contact` in `ci/people_app.py`). The key-only org members
  run their node once for that and never again.

- The registry builds `dist/people` from `rust/people-core`. Keep the Rust
  command grammar in `src/cli.rs` and dispatch in `src/views.rs` inside that
  crate. The root `src/people` remains the Python reference. Both use app API 6.
- `ci/` holds the DEV sharing recipes run by `dev-sharing.yml`. Database and
  stream/device ids are Hex32 (64 lowercase hex), not UUID. DEV sharing takes
  a `RELAY_URL` (a loopback reference_relay, or the LastDB Cloud DEV origin for
  `/relay/v1` on the live check). The recipes need a LastDB release at
  or after the EdgeVector/lastdb#2186 merge
  `4ede9c2c55c1ad13063d067b897e68acaa41ad08` (API_VERSION 55; grants decide
  direct vs proposal writes; no `multi_writer` / birth `policy`). Hosted DEV
  legs that publish member Direct entries also need the LastDB Cloud serving relay
  revision 7. A database row reports `default`, `may` and `role`; People reads
  no `kind`, `access`, `selfAccess` or `policy`. `relays` is read-only;
  nodes also get `LASTDB_RELAY_URL`. There is no revoke: grants only add,
  and access ends only when a grant's `until_ms` passes.
  `people-share` writes a `social/Photo` with a full `file` and a ≤64 KiB
  `inline_file` thumbnail after accept; that step needs LastDB shared file
  sync and app API v48 (included in the #2186 commit above). The live check runs on
  `main`, or on a `workflow_dispatch` from a PR branch. The recipes accept that
  dispatch the same way as main. A `pull_request` event runs the loopback modes
  and never the live check.
- `lastdb-app.json` is the app manifest and the source of People's private
  schema definitions. Each schema object uses a local name such as `Person`.
  The installer stores that name as `people/<Name>` from the manifest
  `app_id`. People does not declare those schemas at run time. The `access`
  block lists the full names for read and for write.
- `setups/shared-albums-v1/` holds the schema definitions of the
  `shared-albums` version 1 setup. This is the only copy of the
  definitions. `last-social-v1` references those four files and adds
  `Post`, `Reaction`, and `Member` under `setups/last-social-v1/`.
  Shared databases are whole-database shares. Member access
  is the per-member chain role (`read`, `submit`, or `write`)
  from publisher-signed grant entries: `write` publishes Direct entries on the
  member's own stream, `submit` sends Proposals, `read`/`any` are read only.
  There is no birth policy, no `multi_writer` kind, and no database-wide write map.

## Rules

- People proves itself on a released LastDB. `dev-sharing.yml` runs the sharing modes twice. The newest nightly is the gate (`sharing-required` needs it) while stable is still 0.23.x, which rejects app API 6. The stable lanes keep running and do not fail `sharing-required`. Stable lane advisory until a stable LastDB with app API 6 ships; re-require it after that release. People does not build `lastdb` or `lastdbd` and takes no LastDB source pin. A nightly that breaks People is a finding for EdgeVector/lastdb: the behavior People relied on joins the app contract. Do not add a build of LastDB here.

- Pull-request, main-push and daily sharing recipes use `reference_relay` on loopback with fresh synthetic identities. The jobs run on macOS, which has no network namespace: keep each mode's relay on 127.0.0.1, the cleaned environment of `ci/reference_sharing.sh`, and no secret in the job. The scale recipe is excluded from LastDB Cloud DEV dispatches. `people-prepare` still checks the live DEV registry and runs only by explicit `live_check` dispatch; the single live publisher-to-receiver `people-share` dispatch remains available until the consolidated LastDB daily review owns that check.

- No tests. Pull requests get syntax, manifest and `--help` checks, and the
  loopback sharing modes.
  The Org repository runs the launcher operation against People's `db app-binding`
  command and stock Brain on loopback. Keep the lookup's JSON fields compatible.
  The reference-relay sharing flow is proven on main
  by `.github/workflows/dev-sharing.yml`
  (`people-share`, `people-circles`, `people-link`,
  `people-direct`, `people-org`, `people-org-lifecycle`, plus the two halves
  `people-share-roles` and `people-org-restore` that run side by side with `people-share`
  and `people-org-lifecycle` to keep each leg short). It runs on every
  pull request, every push to main, daily at 09:23 UTC, and by manual
  dispatch. A schedule or push run that is red on the nightly release opens one
  `scheduled-failure` issue. The stable lanes do not. The recipes
  are in `ci/`. `people-direct` and `people-org` start four fresh LastDB
  nodes and `people-org-lifecycle` five. The other modes start two. The two Org
  modes prove a shared database with dozens of members and mixed roles
  (`ci/org_members.py`). Org uses the ordinary whole-database sharing code and
  signed grants (Org writers get `write`; Share proposal-only members get
  `submit`). The `org` launcher reads People's saved app binding and
  delegates to LastDB's general database-bound launcher. The nodes are the released `lastdb` and `lastdbd` of the job's
  channel, stable or nightly (Apple silicon, so the jobs run on macOS); only
  `reference_relay` is built, from that release's source commit. The reference-relay modes use fresh
  synthetic publishers and recipients; the opted-in live path retains publisher enrollment. The recipe drives this commit's `people`
  command through the launcher on the app socket. A step that sets up the
  node keeps the owner socket. A change that alters command output or behaviour must update
  the recipes in the same PR.
- Native registry selection uses the advertised App API compatibility window.
  `people-prepare` requires the selected DEV `next` People listing's interface
  version to lie within that window. It fails with `people_dev_listing_mismatch`
  for an incompatible/wrong app or source, and with
  `people_dev_listing_missing_for_api` when it finds none. The fix is to
  republish, not to change the recipe. Publication uses the standing DEV
  publisher node procedure (`lastdb app publish --env dev --channel next` via
  `scripts/dev_node.py`).
  It uses the standing node's own key and LastDB Cloud account, places manifest
  schemas, publishes and verifies the exact signed entry with native
  `lastdb app list`. Use a dependency-aware LastDB release. People's product
  validation runs in CI through `ci/people_prepare.py`; publication does not
  run People product operations on the host. CI holds neither the standing
  identity seed nor a publisher key.
- Versioned app dependencies are approved. People declares
  `dependencies: {}`; Org declares its supported People range. If an older
  LastDB release rejects that object, the job on that release fails until a
  compatible release is published. Keep the approved declaration intact. Required CI
  checks the empty dependency map so an array cannot silently replace it.
- People's install probe, `people check`, requires exactly app API 6 in
  `GET /app/v6/version` and the `mailbox` extension. The Rust CLI uses
  `lastdb_app_client` 7.8.0 and its `lastdb_api` types.
  Every field of the app socket is snake_case. People's own commands, client,
  journals and the sealed invitation acceptance keep their spelling
  (`databaseId`, `entryHash`, `writerSeq`, `nodeKey`, `deviceId`,
  `lastAttempt`); `src/wire.py` and `src/sharing.py` map a node reply that
  People passes on. Do not rename People's own output to match the node.
  This repo does not vendor them: `ci/people_sdk.mjs` builds `@lastdb/app-sdk`
  from the LastDB release source under test. There is no
  supported range and no compatibility for older nodes or older reply shapes:
  every request and reply is a strict contract type (`contracts/snapshots/` in
  the LastDB repository). Do not add fallbacks for old field names, old error
  shapes or the retired `folddb.sock`.
  It reads `GET /app/v6/version` on its selected capability socket. Keep the
  five-second timeout, strict metadata validation, and every record/database/
  mailbox operation on the app socket. The check needs no account or relay.
  Older 1.0.x releases remain available for nodes without mailbox.
  `ci/people_prepare.py` runs
  the manifest probe in the real restricted install context before local
  People operations. Historical qualification at c4827d14322d1a4c66b2cb352b931cb882a8c90f
  proves the older API boundary; an owner-54 or mailbox-less build must refuse
  this release. A refusal by an older release is expected and is not a reason
  to weaken the probe or revert the approved dependency declaration.
- `ci/lib/` holds the node helpers the recipes need (`support`, `node`,
  `harness`, `node_auth`, the BIP39 word list). They were carried from
  LastDB's scripts and belong to this repo now: they use only the LastDB
  binaries' CLI and socket, so fix them here when a LastDB release changes
  that behaviour. Two things still come from `EdgeVector/lastdb`:
  `lastdb_node/environments.json` (`prod` endpoints, plus legacy fallback if
  `dev` is present) and the app SDK's data client, which `ci/people_sdk.mjs`
  uses to read shared records. Both are taken at the release's source commit.
  DEV endpoints come from `LASTDB_DEV_ENVIRONMENTS_JSON` (GitHub Actions
  secret / env var) or `${XDG_CONFIG_HOME:-$HOME/.config}/lastdb/dev-environments.json`
  for local runs.
- `client/` is `@lastdb/people-client`, the JavaScript wrapper around the
  `people` command: plain ESM, no build step, no dependencies, types in
  `index.d.ts`. It replaced the adapter that lived in
  `@lastdb/app-sdk`. When a command's name, flags or JSON output change,
  change `client/` in the same commit; `ci/people_sdk.mjs` exercises it.
  Keep both package manifests' versions equal to `lastdb-app.json`'s. The root
  package exposes this client over pinned Git transport; no npm service needed.
- `web/` is the sharing library for web apps: `index.mjs` is what an app calls,
  `owner.mjs` and `guest.mjs` are the two sides, `node.mjs` starts LastDB in the page from
  `web/node/`. It does not run the `people` command. It uses LastDB's own calls (link, grant,
  mailbox, sync) and keeps its list in the owner's node. Keep it to one link and one yes.
  `scripts/sync-check.sh` is its check, on real nodes in Chrome, and `ci-required` needs it.
  When the behaviour changes, change the types, the README guide and that check with it.
- `swift/Sources/LastDBPeople` is the same library for iPhone and Mac apps. It has the same
  links, messages and notes as `web/`, so change both together. `scripts/swift-sync-check.sh`
  checks it on real nodes, and lets an app and a web page share with each other.
- Preserve whole-database sharing on the signed-history model: publisher-signed
  grant chain entries, signed heads for comparison only, and relay
  bootstrap from a publisher-signed `relays` entry. People must never treat a
  People-only grant as authoritative. Read
  [relay-protocol.md](https://github.com/EdgeVector/lastdb/blob/main/docs/designs/relay-protocol.md)
  before changing that path.
- People names no alternate key and marks no field as one. A write sends no `alternates` member (LastDB refuses it).
- LastDB access is by key and batched. No scan, no loop of one call per record.
- No migration code and no readers for old formats.
- Source file: 400 lines. Function: 100 lines.
- No browser interface. Every owner action is a command.

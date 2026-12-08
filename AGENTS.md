# People

People is the command-line address book and sharing settings for LastDB. It
moved out of `EdgeVector/lastdb` on 2026-11-16.

- People 1.1 adds `invitation create/join/status/cancel/process` and the matching
  client methods. Invitation policy, private per-home journals and foreground
  workers live in `src/invitation*.py` and `src/invitations.py`. Generic crypto
  and mailbox I/O use `POST /v1/x/mailbox` through `src/mailbox.py`; grants and
  received database acceptance use the existing `databases` extension. Never
  replace a native grant receipt/idempotency marker with a People-only claim.
  The daemon does not run a People invitation worker. VectorPlace owns a
  foreground worker process group for its server lifetime; CLI callers run
  `people invitation process --watch`. Keep legacy consent commands for alpha.
- The private ExeMem main-only mailbox proof runs `ci/people_invitations.py`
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
  The trusted private main context accepts canonical `EdgeVector/lastdb-infra`
  and its legacy `EdgeVector/exemem-infra` name for in-flight rename runs only.
  The existing AWS role remains the authority; target/origin checks still apply.
  Selected-source endpoint profiles use canonical `cloud_api`; legacy
  `exemem_api` is an alias only when the canonical key is absent. Conflicting
  dual values refuse before routing; there is no URL fallback.
  Post-cleanup signed runtime qualification sets
  `LASTDB_CI_REQUIRE_PAID_TARGET_GUARD=1` to require the real opposite-target
  paid voucher/upload refusals. Foundation source-handoff runs leave it off
  and explicitly report that qualification as deferred, not passed.
- Successful main sharing CI publishes `next` automatically. Stable promotion
  requires an explicit main `publish-app.yml` dispatch after the actual paid
  DEV and PROD app operations pass on the cleaned signed runtime. Preserve
  the existing Homebrew qualification and required source checks; next alone
  does not establish those live app qualifications.

- `src/people` is the entrypoint, the file with no extension. `src/people.py`
  is the contacts module. Python imports the `.py` file. `src/cli.py` holds
  the command grammar, and `src/commands.py` maps each command to an
  operation. Database and sharing calls use `POST /v1/x/databases`. Record
  calls use `POST /v1/read` and `POST /v1/write`.
- `ci/` holds the DEV sharing recipes run by `dev-sharing.yml`. Database and
  stream/device ids are Hex32 (64 lowercase hex), not UUID. DEV sharing takes
  a `RELAY_URL` (ExeMem DEV origin for `/relay/v1`). Pin `lastdb_source_sha` at
  or after the EdgeVector/lastdb#2186 merge
  `4ede9c2c55c1ad13063d067b897e68acaa41ad08` (API_VERSION 55; grants decide
  direct vs proposal writes; no `multi_writer` / birth `policy`). Hosted DEV
  legs that publish member Direct entries also need exemem-infra serving relay
  revision 7. A database row reports `default`, `may` and `role`; People reads
  no `kind`, `access`, `selfAccess` or `policy`. `relays` is read-only;
  nodes also get `LASTDB_RELAY_URL`. There is no revoke: grants only add,
  and access ends only when a grant's `until_ms` passes.
  `people-share` writes a `social/Photo` with a full `file` and a ≤64 KiB
  `inline_file` thumbnail after accept; that step needs LastDB shared file
  sync and app API v48 (included in the #2186 pin above). Cloud legs run on
  `main`, or on a `workflow_dispatch` that sets `lastdb_source_sha` (including
  from a PR branch). Recipe CI gates accept that source-pin dispatch the
  same way as main. A `pull_request` event still gets syntax only.
- `lastdb-app.json` is the app manifest and the source of People's private
  schema definitions. Each schema object uses a local name such as `Person`.
  The installer stores that name as `people/<Name>` from the manifest
  `app_id`. People does not declare those schemas at run time. The `access`
  block lists the full names for read and for write.
- `setups/shared-albums-v1/` holds the schema definitions of the
  `shared-albums` version 1 setup. This is the only copy of the
  definitions. Shared databases are whole-database shares. Member access
  is the per-member chain role (`read`, `submit`, or `write`)
  from publisher-signed grant entries: `write` publishes Direct entries on the
  member's own stream, `submit` sends Proposals, `read`/`any` are read only.
  There is no birth policy, no `multi_writer` kind, and no database-wide write map.

## Rules

- Main-push and nightly sharing recipes use `reference_relay` with fresh synthetic identities in a loopback-only CI network namespace. The scale recipe is excluded from ExeMem DEV dispatches. `people-prepare` still checks the live DEV registry and runs only by explicit `live_check` dispatch; the single live publisher-to-receiver `people-share` dispatch remains available until the consolidated LastDB daily review owns that check.

- No tests. Pull requests get syntax, manifest and `--help` checks.
  The Org repository runs the launcher operation against People's `db app-binding`
  command and stock Brain on loopback. Keep the lookup's JSON fields compatible.
  The reference-relay sharing flow is proven on main
  by `.github/workflows/dev-sharing.yml`
  (`people-share`, `people-circles`, `people-link`,
  `people-direct`, `people-org`, `people-org-lifecycle`, plus the two halves
  `people-share-roles` and `people-org-restore` that run side by side with `people-share`
  and `people-org-lifecycle` to keep each leg short). It runs on every
  push to main, hourly at minute 41 UTC when the newest published LastDB
  nightly has not yet been attempted, daily at 09:23 UTC, and by manual
  dispatch. A red schedule or push run opens one `scheduled-failure` issue.
  It never runs on a pull request. The recipes
  are in `ci/`. `people-direct` and `people-org` start four fresh LastDB
  nodes and `people-org-lifecycle` five. The other modes start two. The two Org
  modes prove a shared database with dozens of members and mixed roles
  (`ci/org_members.py`). Org uses the ordinary whole-database sharing code and
  signed grants (Org writers get `write`; Share proposal-only members get
  `submit`). The `org` launcher reads People's saved app binding and
  delegates to LastDB's general database-bound launcher. The nodes are built from the source commit of the newest
  published LastDB nightly (nightlies ship no Linux archive), or from a pinned
  `lastdb_source_sha` at or after #2186. The reference-relay matrix uses fresh
  synthetic publishers and recipients; the opted-in live path retains publisher enrollment. The recipe drives this commit's `people`
  command through the launcher on the app socket. A step that sets up the
  node keeps the owner socket. A change that alters command output or behaviour must update
  the recipes in the same PR.
- Native registry selection uses the advertised App API compatibility window.
  `people-prepare` requires the selected DEV `next` People listing's interface
  version to lie within that window. It fails with `people_dev_listing_mismatch`
  for an incompatible/wrong app or source, and with
  `people_dev_listing_missing_for_api` when it finds none. The fix is to
  republish, not to change the recipe. Publication belongs to the registry's
  generic `scripts/dev_node.py` procedure: follow its
  [Standing DEV node](https://github.com/EdgeVector/lastdb-app-registry#standing-dev-node)
  instructions and `brain get sop-publish-app-to-dev-registry --type sop`.
  It uses the standing node's own key and ExeMem account, places manifest
  schemas, publishes and verifies the exact signed entry with native
  `lastdb app list`. Use a dependency-aware LastDB release. People's product
  validation runs in CI through `ci/people_prepare.py`; publication does not
  run People product operations on the host. CI holds neither the standing
  identity seed nor a publisher key.
- Versioned app dependencies are approved in
  `decision-2026-12-03-versioned-app-dependencies`. People declares
  `dependencies: {}`; Org declares its supported People range. If an older
  nightly rejects that object, validate with the compatible LastDB source and
  release the updated CLI. Keep the approved declaration intact. Required CI
  checks the empty dependency map so an array cannot silently replace it.
- People 1.1's actual install probe, `people check`, requires owner API 55
  within the daemon's advertised supported window and the `mailbox` extension.
  It reads `GET /api/version` on its selected capability socket. Keep the
  five-second timeout, strict metadata validation, and every record/database/
  mailbox operation on the app socket. The check needs no account or relay.
  Older 1.0.x releases remain available for alpha nodes without mailbox.
  `ci/people_prepare.py` runs
  the manifest probe in the real restricted install context before local
  People operations. A source-pin dispatch at c4827d14322d1a4c66b2cb352b931cb882a8c90f
  proves the older API boundary; an owner-54 or mailbox-less build must refuse
  this release. Until a matching nightly is released, old-nightly refusal is
  expected and is not a reason
  to weaken the probe or revert the approved dependency declaration.
- `ci/lib/` holds the node helpers the recipes need (`support`, `node`,
  `harness`, `node_auth`, the BIP39 word list). They were carried from
  LastDB's scripts and belong to this repo now: they use only the LastDB
  binaries' CLI and socket, so fix them here when a LastDB release changes
  that behaviour. Two things still come from `EdgeVector/lastdb`:
  `lastdb_node/environments.json` (`prod` endpoints, plus legacy fallback if
  `dev` is present) and the app SDK's data client, which `ci/people_sdk.mjs`
  uses to read shared records. Both are taken at the nightly's source commit.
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
- Preserve whole-database sharing on the signed-history model: publisher-signed
  grant chain entries, signed heads for comparison only, and relay
  bootstrap from a publisher-signed `relays` entry. People must never treat a
  People-only grant as authoritative. Read
  [cloud-api.md](https://github.com/EdgeVector/lastdb/blob/main/docs/designs/cloud-api.md)
  and
  [relay-protocol.md](https://github.com/EdgeVector/lastdb/blob/main/docs/designs/relay-protocol.md)
  before changing that path.
- People names no alternate key and marks no field as one. A write sends no `alternates` member (LastDB refuses it).
- LastDB access is by key and batched. No scan, no loop of one call per record.
- No migration code and no readers for old formats.
- Source file: 400 lines. Function: 100 lines.
- No browser interface. Every owner action is a command.

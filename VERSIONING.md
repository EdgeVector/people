# People compatibility contract

People is a stable 1.x app. Its release follows the [common LastDB app versioning policy](https://github.com/EdgeVector/lastdb/blob/main/docs/app-versioning.md).

A `stable` registry channel is a distribution lane. It does not change the app's declared stability or compatibility promise.

## Supported public contract

- The command names, options, exit behavior and JSON output documented in `README.md`, including contact and circle management, database setup, grants, sharing requests and `db app-binding`.
- The ESM exports and TypeScript interfaces of `@lastdb/people-client` in `client/`; this client ships with the app and carries the same release version.
- Existing `people/*` schema identities, primary keys and records, saved database/app bindings, contact verification, and the preview/token/apply behavior for permission changes.
- Shared databases use publisher-signed grants. `write` permits direct publication, `submit` permits proposals, and `read` permits reads. Existing data and bindings remain usable across compatible app upgrades.

People 1.1 requires owner API 55 within the node's advertised supported window
and the advertised `mailbox` app extension. The supported production baseline
for signed registry installation is LastDB stable 0.23.97. The invitation flow
passed functional checks on 0.23.96, but that release's managed installer rejects
the mailbox declaration. The signed nightly
`0.1.0-nightly.20261208.g2e1ed0c70` was qualified separately in DEV.
The existing install probe enforces interface metadata, not a Native patch or
build floor: 0.23.95 can pass the probe while retaining the unpaid-to-paid
recovery defect. Hosted sharing requires relay revision 7.
The install probe reads only version metadata on its selected
capability socket; record, grant and mailbox operations use the restricted app
socket. The 1.0.x releases remain available for alpha installations without
mailbox support. Its consent-code formats and existing commands are unchanged.

The compatible 1.1 additions are `invitation create/inspect/join/status/cancel/process`
and the matching client methods. Private invitation journals are versioned and
scoped by selected node home. Invitation lifetime is independent of the app's
release version; the initial flow fixes its access end at creation and never
silently renews it.

People 1.2 adds the `last-social-v1` setup: the four shared-albums schemas plus
`social/Post`, `social/Reaction`, and `social/Member`. That setup's own contract
stays at version 1. Changes to it only add fields, and a breaking change gets a
new setup name. Existing `shared-albums` commands, keys, and records continue
to resolve.

Breaking a supported command, JSON envelope, client interface, key layout or stored-data compatibility requires a major release. Compatible additions are minor releases; compatible fixes, documentation and release tooling are patches.

## Version sources and release evidence

`lastdb-app.json` and `client/package.json` produce the app release version. `scripts/check-app-versioning.py` checks their equality in the existing required source gate. Setup version 1, consent formats, owner API numbers and independently versioned dependencies are separate contracts and are not app release versions.

The required workflow checks syntax, manifest definitions and command grammar. `.github/workflows/dev-sharing.yml` runs the real sharing operations on accepted source; Org's required loopback job exercises the saved binding and launcher with People and Brain. Review the actual applicable CI results before publication. A source check alone does not establish live compatibility.

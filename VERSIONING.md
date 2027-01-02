# People compatibility contract

People is a stable app, at 5.x. Its release follows the [common LastDB app versioning policy](https://github.com/EdgeVector/lastdb/blob/main/docs/app-versioning.md).

A `stable` registry channel is a distribution lane. It does not change the app's declared stability or compatibility promise.

## Supported public contract

People 4.0.3 builds the default CLI with Cargo. It uses the same app API 5
manifest, ten schema declarations, contact signatures, preview tokens and
private invitation journal as the Python command. No record conversion is needed.

- The command names, options, exit behavior and JSON output documented in `README.md`, including contact and circle management, database setup, grants, sharing requests and `db app-binding`.
- The ESM exports and TypeScript interfaces of `@lastdb/people-client` in `client/`; this client ships with the app and carries the same release version.
- Existing `people/*` schema identities, primary keys and records, saved database/app bindings, contact verification, and the preview/token/apply behavior for permission changes.
- Shared databases use publisher-signed grants. `write` permits direct publication, `submit` permits proposals, and `read` permits reads. Existing data and bindings remain usable across compatible app upgrades.

People 1.3 speaks the strict LastDB API contract: API version 65 and app API
version 2 exactly, with no supported range, and the advertised `mailbox` app
extension. It sends and accepts only the contract request and reply types
(closed objects, the one `ErrorEnvelope` for every refusal) and uses the owner
socket `owner.sock`. People's own commands, JSON envelopes, client interface
and stored data are unchanged, so the release stays inside 1.x and dependents
that declare `people ^1.1.0` still resolve. People 1.3 does not run on a LastDB
node of another API version, and People 1.2 and earlier do not run on a strict
node. The manifest declares `"app_api_version": 2`; the node registers no app
that declares another version. Hosted sharing requires relay revision 7.
The install probe reads only version metadata on its selected
capability socket; record, grant and mailbox operations use the restricted app
socket. Consent-code formats and existing commands are unchanged.

People 2.0 makes and checks contacts itself. The new command `people contact`
signs this node's public keys with the mailbox extension, and `person add
--contact` accepts only that contact: `people-contact-v1.` followed by the
signed statement for the purpose `people.contact.v1`. A contact file made by
the LastDB command line, the 1.x format, is refused with a message that asks
for a new contact. That breaks the supported contact verification of 1.x, so
this is a major release. People runs no `lastdb` command to make or check a
contact. Both contact commands run as the installed `people` app
through the launcher; on the owner socket they stop with an error. Saved
`people/Person` records keep their keys and fields. People stores an older
`contact_code` unchanged and does not read it. Every other command, JSON
envelope and the client interface are unchanged. A dependent that declares
`people ^1.x` does not resolve People 2.0: widen its range (for example
`^1.1.0 || ^2.0.0`) and release it before People 2.0 is published.

People 3.0 speaks LastDB app API version 3 exactly. The manifest declares
`"app_api_version": 3` and no computed schema member (`owner_app_id`). The
install probe, `people check`, reads `GET /v1/version` and prints
`{"ready": true, "appApiVersion": 3}`; the node no longer tells an app its own
`api_version`, so `apiVersion` left that output. That is the one change to
People's own output, and with the new required LastDB it makes this a major
release. The LastDB app socket now names every field in snake_case
(`database_id`, `entry_hash`, `writer_seq`, `node_key`, `device_id`,
`last_attempt`). People maps those at its boundary: every command, JSON
envelope, client interface, stored record, journal, consent code, invitation
link and sealed invitation acceptance keeps the spelling of 2.0
(`databaseId`, `entryHash`, `writerSeq`, `nodeKey`, `deviceId`,
`lastAttempt`). A People 2.0 install and a People 3.0 install exchange
contacts, consent codes and invitations unchanged. People 3.0 does not run on
a LastDB node of app API 1 or 2; those nodes keep resolving People 2.0 and
earlier from their own lists. A dependent that declares `people ^2.0.0` does
not resolve People 3.0: it declares `^3.0.0` in the release it publishes for
app API 3.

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

`lastdb-app.json`, `package.json`, `client/package.json` and `rust/people-core/Cargo.toml` carry the app release version. Keep the `people-core` entry in `Cargo.lock` aligned. `scripts/check-app-versioning.py` checks their equality in the existing required source gate. Setup version 1, consent formats, owner API numbers and independently versioned dependencies are separate contracts and are not app release versions.

The required workflow checks syntax, manifest definitions and command grammar. `.github/workflows/dev-sharing.yml` runs the real sharing operations on accepted source; Org's required loopback job exercises the saved binding and launcher with People and Brain. Review the actual applicable CI results before publication. A source check alone does not establish live compatibility.


People 4.0 speaks LastDB app API version 5 exactly. It uses the generated
Python client from pinned LastDB source, with operation IDs instead of app
route strings. The app socket uses `/app/version`, `/app/read`, `/app/write`,
and `/app/x/changes`; `APP_API_VERSION` remains the single compatibility
version. The release also moves People’s JavaScript client to 4.0.0.

## 5.0.0

People 5 and its JavaScript client require a node serving LastDB app API 6
with the mailbox extension. The Rust CLI uses SDK 7.8.0. The Python client
comes from the matching source revision in `lastdb-python-sdk.json`.
The signed contact and invitation fields, saved binding keys and setup
identities stay the same. The consent envelope now carries an open read
link with the `lastdb-read-v2.` prefix. A v1 link cannot be redeemed by
this version. Keep People 4 available on app API 5.

## 5.1.0

`person list` accepts `--prefix`, and `person list` and `person show` report
`addedAt`. Name selectors ignore case; when stored names differ only by case,
the exact spelling still selects. `person add`, `person rename` and `invite --contact --name` now refuse a
name that another saved contact has. Names already stored twice are kept and
stay reachable by node key. Schemas, keys and records are unchanged.

## 5.2.0

`db create NAME --app APP` creates a database and places the schemas of any
installed app in it, read from that app's signed install. The client method is
`createAppDatabase(name, appId)`. An app that shares databases needs no setup
inside People. The `shared-albums` and `last-social-v1` setups keep working
unchanged. No schema, key or record of People changes; a `people/DatabaseSetup`
record made by `--app` has a key that starts with `app:`.

## 5.3.0

The web library in `web/` lets a web app share a database through one link that
people use to ask to join. The package exports it as `./web`, and the browser's
LastDB node as `./web/node`. Its public contract is the TypeScript interface in
`web/index.d.mts` and `web/node.d.mts`, the `lastdb-people-v1.` link, and the notes it
keeps in its own `lastdb-people` namespace. The `people` command, its records and the
JavaScript client are unchanged.

## 5.4.0

The Swift package `LastDBPeople` gives iPhone and Mac apps the same sharing as the web
library, with the same links and messages, so a phone and a web page can share with each
other. Its public contract is the public Swift interface in `swift/Sources/LastDBPeople`. An
app and every library in it must pin the same LastDB Swift SDK revision; this one pins
`swift-v0.1.8`.

## 5.4.1

Repairs only; no interface changes. In a web page, a database no longer fails to open after
the page closed at a bad moment, and a thread no longer takes the answer to its last file
request for the answer to the next one. In Swift, an app can open its LastDB again right after
closing it.

## 5.5.0

The web library and the Swift library use a LastDB that syncs through Direct Sync. A home made
before it moves by itself in a sync turn; the app does nothing. The Swift library pins
`swift-v0.1.15`, so an app that uses it pins that revision too. No interface, link, message or
record of People changes.

## 5.5.1

An app can depend on the Swift package by version: each release has a tag with its version, and
the package depends on LastDB by version, from `0.1.18` up to the next minor version. An app
that pins LastDB or People to a revision still resolves. No code of People changes.

## 5.5.2

A person who asks to join looks for the first free place before they write to one. Before, they
tried to write to every place that was taken, about half a second each. The owner's app keeps 16
places ready, not 4, and an 8-hour period has 256 places, not 64. Older and newer versions work
together, and links that are already out keep working. No interface, link, message or record of
People changes.

## 5.6.0

The web and Swift libraries use LastDB's `sync` report, and the Swift package needs LastDB `0.2.0`.
`sync` returns how each database ended, what is unsent and whether there is more to do. It no
longer fails when the network is off: the result and `trouble` say so. `changes` and `onChange`
name only databases with records that are new to the app. `every` can be 0 on the web or nil in
Swift, so that the app chooses when to sync; the default stays two seconds.

LastDB 0.2.0 has no `sync_changed`, needs `budget_ms` on the op `sync`, and answers `put_record`
and `delete_record` with what became of the write. An app that calls these itself changes with it.
Links, messages and records of People do not change.

## 5.6.1

The web library's LastDB uses Direct Sync. LastDB Cloud no longer serves the old sync, so the browser
build of 5.6.0 cannot register a new database there. The Swift library needs LastDB
0.2.3 for the same reason. Somebody who is removed gets nothing that is written after their access
ends, and a device that was away for long keeps what was written on it. No interface, link, message
or record of People changes.

## 5.7.0

The web library can check the mailbox often only while a reply is expected, and rarely when
idle. Open with `adaptiveChecks: true`. The default stays off, so an app that does not pass it
keeps today's timing. `sync` then takes `mailbox`: `auto`, `none`, `normal` or `sweep`, and
returns `waiting` and `nextCheckMs`. `wake()` reads the mailbox now. Links, messages and records
of People do not change. The Swift library is unchanged.

## 5.7.1

`people grant set DB any --role read` grants public read on an owned database, and
`people grant remove DB any` stops renewing that grant. Only `--role read` is allowed for `any`.
`invite --open` still only mints a Deliver consent code after `grant#any`. No LastDB change.

# People

**Remember contacts, organize circles, and manage access to shared LastDB databases. Apps can build on its contacts and invitations.**

A [LastDB](https://lastdb.com) app. LastDB lets you build collaborative apps without running infrastructure.

[App page](https://lastdb.com/apps/people) · [All apps](https://lastdb.com/apps) · [Install LastDB](https://lastdb.com/docs/install) · [Build an app](https://lastdb.com/developer)

Release compatibility and version sources: [VERSIONING.md](VERSIONING.md).

People remembers verified contacts in the local personal database and manages
access to owned named LastDB databases set up for sharing. This app was called
Social before 2026-11-18. The installed command is written in Rust.
Install stable Rust and Cargo for the source build. The registry runs
`bash scripts/registry-prepare.sh` to build `dist/people` from the lockfile.
Use the LastDB client and daemon from the same build. People 5 requires
LastDB app API 6. Nodes on app API 5 use People 4. The
install probe, `people check`, refuses any other node before activation and
says to upgrade LastDB and People together.

Contacts need no LastDB Cloud account. Publishing and sharing need a connected LastDB Cloud account;
direct member publication and whole-database stream discovery also require a
relay serving revision 7. Upgrade that backend before publishing this app cohort.

Contacts and encrypted single-use invitations require the LastDB `mailbox`
app extension in addition to `databases`. The install probe checks the exact
API versions and the mailbox metadata. People keeps its consent envelope and now carries a `lastdb-read-v2.` link inside it.

## Single-use invitations

The publisher needs a paid LastDB cloud account; joining does not require one.
Prepare the content app's schemas in an owned database, then create one link:

```sh
people invitation create canvas --app vectorplace --role submit --request-id UUID --serve
```

The recipient pastes the returned `people-invite-v1.` link on standard input:

```sh
people invitation inspect --app vectorplace
people invitation join --app vectorplace --request-id UUID
people invitation process --watch
people invitation status UUID
```

Inspect verifies the publisher, database, role and end locally without sending
a claim. VectorPlace uses it to show those details before explicit Join.

Use a new canonical UUID for each operation and retain it before the call.
Repeating that operation recovers the same link or claim after a lost reply.
If unused preparation fails because the publisher lacks paid eligibility,
status offers `retryable: true`. After fixing the account, explicitly repeat
create with the same UUID. This reuses the link and original end; workers do
not automatically revive that refusal. Verification and bound failures stay closed.
`status` needs only the operation UUID, so a restart needs no pasted token.
Join returns promptly with `waiting`; a worker uploads the saved encrypted
request. The recipient needs no paid cloud account. The publisher pays the
request voucher and encrypted acceptance.

Optional `--name` is a local native identifier, not a display label. People
refuses an occupied name before claiming. If another operation takes the name
later, the saved acceptance attaches by database ID without renaming local
data or issuing another grant. An already attached database keeps its name.

The creating device must keep the People worker running to accept requests.
`create --serve` prints the ready link and keeps that worker in the foreground
until stopped. Without `--serve`, create returns for a caller that already
manages `people invitation process --watch`; LastDB running alone is insufficient.
VectorPlace owns this foreground worker for its server session, so closing a
browser tab does not stop it; stopping the server does. The client worker also
detects abrupt server exit through its parent pipe. No daemon or scheduled job
is installed. Both devices resume their private journal on the next
session. Progress is `waiting`, `downloading`, then `ready`; ready requires the
verified ordinary grant and app schemas to be locally usable.

The default role is `submit`. `read` gives view access; `write` deliberately
allows direct edits to any item. Claim and initial membership end 24 hours
after creation; joining late leaves less access. This flow sets no renewal
beyond that end. Normal stronger grants still count. A name introduced by an
invitation is not an independently verified People contact.

`people invitation cancel UUID` cancels only an unused invitation on its
creating device. After binding, use normal membership removal. Cancellation
does not recall keys or revoke an existing grant. The worker can return a
signed cancellation to a pending recipient while the link remains valid.

Treat links as secrets. People stores exact encrypted requests/responses and
operation state privately under `LASTDB_APP_DATA`, scoped to the selected node
home. It binds one recipient before asking LastDB to sign a normal grant with
a stable idempotency key. It saves exact response bytes before upload. Retries
never extend the grant or choose another recipient. Missing/corrupt state
fails closed. No private node key is exported or owner-socket crypto bypassed.

Automatic opening of a received link and automatic installation are deferred;
this release provides copy-and-paste Join in installed apps.

## How People talks to LastDB

The LastDB launcher starts an installed People command. It sets
`LASTDB_SOCKET_PATH` to its temporary per-app capability socket and
`LASTDB_APP` to `people`. People sends that id as `X-LastDB-App`.

The install probe reads only `GET /app/v6/version` on that selected capability
socket with a five-second timeout. It requires `app_api_version` 6 in the
`AppVersionReply` for app API 6, and the advertised mailbox extension.
It makes no cloud/relay request and grants no additional access. Record,
database and mailbox operations stay on the restricted app socket.

Private records use `POST /app/v6/read` and `POST /app/v6/write`. The installer places
the schemas in `lastdb-app.json`. People does not declare those while it runs.

Named databases and sharing use one call, `POST /app/v6/x/databases`. The manifest
lists the extension `databases`. The JSON body carries `action`:

| Action | What People uses it for |
| --- | --- |
| `list`, `create`, `accept` | List databases, create one, accept a People consent code |
| `schemas`, `declare_schema` | Read a database's schemas, place a setup schema |
| `grant`, `grants` | Append or fold publisher-signed chain grants (authority) |
| `heads`, `relays`, `bootstrap_relay` | Signed heads for comparison; relay URL bootstrap |
| `share_link` | Mint local open-link material that People wraps as a consent code (no LastDB Cloud) |
| `write_status` | A content app reads what became of a write that waits for the publisher. People's own commands do not call it |

`declare_schema` sends `app_id` from the catalog on the app socket and on the
owner socket. The shared-albums catalog uses `app_id` `social` and the names
`social/Album`, `social/AlbumItem`, `social/Photo`, and `social/Comment`.
`last-social-v1` uses that same `app_id` and adds `social/Post`,
`social/Reaction`, and `social/Member`.
LastDB stores those names. They are not in `access.read` or `access.write`.
The read list and the write list are the nine `people/<Name>` schemas. The
installer stores each manifest schema under the app id, so local name `Person`
becomes `people/Person`. Placing a schema is the `databases` extension.

People makes and checks contacts itself, with `POST /app/v6/x/mailbox` on the app
socket: `identity` names this node's keys, `sign` signs them as a contact, and
`verify` checks another person's contact. People runs no LastDB command for a
contact. `invite` reads the
publisher key from the `share_link` open-link payload, and `db attach-app`
prepares target app schemas over `POST /app/v6/x/databases` on the app socket.

```sh
people --data-dir "$lastdb_home" COMMAND ...
```

`LASTDB_HOME` can stand in for `--data-dir`. A command prints a plain table on
a terminal and JSON when its output is piped or when you pass `--json`. An
error prints one `people:` line on standard error and exits non-zero.

| Command | What it does |
| --- | --- |
| `contact [--out FILE]` | Make this node's contact: its signed public keys, for another person to save |
| `person add NAME --node-key KEY --contact FILE` | Verify a contact file made with `people contact` and save the contact |
| `person list`, `person show PERSON` | The address book. One person, with what you share and what they share with you |
| `person rename PERSON NAME`, `person remove PERSON` | Rename a contact. Remove one that has no active grant and is in no circle |
| `circle list`, `circle show CIRCLE` | Circles, their members, and their linked databases |
| `circle set CIRCLE [--members A,B] [--link DB=ROLE] [--unlink DB] [--rename NAME]` | Create a circle, or change the named parts of one |
| `circle remove CIRCLE` | Remove a circle and the access it grants |
| `db create NAME [--org] [--setup shared-albums or last-social-v1]` | Create a whole-database share or an Org database (writers get `write` grants), optionally from a named setup |
| `db verify ID --setup NAME [--finish]` | Verify a database against a named setup |
| `db attach-app DB APP [--org NAME] [--command NAME]` | Prepare an installed app and save its database for Org |
| `db app-binding ORG APP` | Read an app's saved database and command |
| `db list`, `db show DB` | Databases. One database with its roster, circles, and pending change |
| `db accept [FILE] --publisher KEY [--name NAME]` | Accept a People consent code (file or stdin) |
| `db retry [DB]` | Resume unfinished sharing updates |
| `grant list [DB]` | Active grants |
| `grant set DB PERSON --role ROLE` | Give one person their own grant on a whole-database share |
| `grant remove DB PERSON` | Remove one person's own grant: renewal stops, access ends at its grant end |
| `invite DB PERSON [--out FILE]` | Mint a hand-off consent code after a chain grant |
| `invite DB --open [--out FILE]` | Mint a Deliver consent code after `grant#any` |
| `request submit`, `request status ID` | For apps: propose a sharing change, read its outcome |
| `request list`, `request show ID`, `request approve ID`, `request decline ID` | For the owner: review and decide app proposals |
| `pick-database --intent read\|write [--database ID]` | List the databases an app can use, or select one. `write` lists received databases where the member may propose (`submit`) or publish directly (`write`) |
| `check` | Check that the selected node speaks the exact LastDB API and app API versions before installation |

`PERSON` is a saved contact's name, or a node key. `DB` is a database name or
ID. `CIRCLE` is a circle name or ID.

## Preview, then apply

`circle set`, `circle remove`, `grant set`, and `grant remove`
change who can reach a database. Without `--apply` they print what would change and change nothing.

```sh
people circle set Family --members Ana,Bea --link family=social/Comment
people circle set Family --members Ana,Bea --link family=social/Comment --apply
```

A preview includes a `token`. Pass `--apply --token TOKEN` to make the change
only if it still matches that preview.

When another publisher tool changed a grant that People manages, the command
stops and names each one. Decide each with `--resolve DB:PERSON=keep` to keep
the outside grant as a direct grant, or `--resolve DB:PERSON=people` to apply
People's grant. Unrelated grants are preserved.
A circle edit can instead take `--apply --defer-conflicts`: the other databases
are updated, and the one with the outside grant stays pending for
`db retry DB --resolve ...`.

People applies each database independently and saves unfinished work. An
unfinished update only blocks new changes to the same database. `db retry`
resumes it.

## Contacts

A contact is the public key card one person gives another. Each person makes
their own, on their own node:

```sh
people contact --out ana.contact
```

The command prints the node key the contact names (`nodeKey`) and writes the
contact file. Without `--out` it prints the contact text. The text is
`people-contact-v1.` followed by a statement the node signed for People: the
version, the node key and the encryption key. It holds no secret, so it can be
sent over any channel.

Check the node key with the person through another channel, then save them:

```sh
people person add Ana --node-key "$ana_key" --contact ana.contact
```

`person add` saves the contact only when its signature verifies and the signer,
the node key inside the contact and `--node-key` are the same key. There is one
contact format. A contact file that the LastDB command line made for People
1.x is refused: ask the person for a new one made with
`people contact --out PATH`. People you saved before stay saved.

LastDB binds a signed statement to the app that asked for it, so both commands
run as the installed `people` app through the LastDB launcher. Run on the owner
socket without the launcher, they stop with an error and make or check nothing.

## Whole-database sharing

`people db create NAME` creates an empty share for your app's own schemas.
Place each schema with `POST /app/v6/x/databases` and `"action": "declare_schema"`.
The body has `database`, `app_id`, `schema`, and optional `retention` and
`intent`. `schema.name` is the stored name, such as `social/Comment`.
`app_id` is the namespace of that name. The app declares the `databases`
extension. That name is not an `access.write` entry.
Put keys in `record_keys`. The route refuses a schema-level `key`.
`retention` sits beside `schema`, not inside it. Then link a circle to the
database.

A circle is one list of people with links to any number of databases. Each
link carries a role on the whole database: `read`, `submit` or `write`. A
share is of a whole database, so a link names no schemas. A person in several
circles holds the strongest of their roles. Grants only add, and there is no revoke. Every grant
People writes has a grant period, the grant length (`--grant-length`, default
`24h`), and the owner's LastDB node renews it one period at a time; People
never renews by hand. A weaker role is a new grant at that role and applies
from the next period. Removing a member (`grant remove`, or taking a person out
of every circle and direct grant) stops renewal: access ends at the current
grant end, at most one grant period away.

```sh
people circle set Family --members Ana,Bea --link family=submit --link trips=read --apply
people invite family Ana --out ana-consent.txt
```

For one person outside any circle, use a direct grant. It combines with the
person's circle grants.

```sh
people grant set family Cal --role submit --apply
```

`invite` mints a People consent code after a signed chain grant. The JSON has
`databaseId`, `entryHash`, `writerSeq`, `publisher`, and `consent` (a
`people-consent-v1.` string). With `--out` it writes only the consent code to
a file only you can read. Copy and paste that code into the other People app.
LastDB Cloud and the relay never see the invite; they only see signed grant entries.
The recipient accepts with the publisher's independently verified key:

```sh
people db accept ana-consent.txt --publisher "$trusted_publisher_key" --name family
```

`db accept` returns LastDB's received database metadata. The local LastDB
bootstraps the first relay URL from the publisher-signed `relays` entry and
replays the signed log. `db show` reports folded chain grants and signed
heads for comparison.

Compatible schema upgrades keep a grant in place. The publisher still checks
the specific current definition and the record rules for each proposal. On a
whole-database share, a receiver with a `social/Comment` grant can propose
comments and edits to comments they created. The publisher signs each accepted
change, or `not_accepted`. The author is `created_by`
on the `POST /app/v6/read` reply: the lowercase hex node key of the writer.
LastDB sets it when the comment is created and keeps it on a replace.
`updated_by` is the node key of the writer of this revision. A proposal that
names `created_by` or `updated_by` is refused. The `author_id` field is not
the author. It is whatever the writer stored, or empty. A comment with no
`created_by` stays editable only by the publisher. The publisher can edit or
delete any comment. The shared-albums catalog schema is `social/Comment`,
so that rule applies to comments in the setup.

### Named setups

`people db create family --setup shared-albums` creates a whole-database share
and places `social/Album`, `social/AlbumItem`, `social/Photo`, and
`social/Comment` through the `declare_schema` action. The node owns the wait
for cloud enrollment, up to 30 seconds. People does not wait and does not
retry.

A node with no cloud account answers HTTP 409, `this node has no cloud
account`. `db create --setup` and `db verify --setup` do not fail. The
database exists and the schemas are placed. Run
`people db verify ID --setup shared-albums --finish` once the node is
connected if setup was interrupted.

HTTP 503 `the database is still enrolling with the cloud; retry`, and any
other HTTP 503, is an error. People exits non-zero and tells you to run the
same command again. A grant-chain confirmation failure is an error too: the
node is enrolled and connected, and the service answer could not be
confirmed.

People records the new database ID before placing those schemas, and resumes
setup by the same name. `people db verify ID --setup shared-albums` checks an
owned or received share by its stable ID and reports the current definition
IDs. Add `--finish` to install missing schemas in an owned database.
Additive schema updates can introduce more fields under the same name. When
replacing a record, read it first, retain the fields and keys you aren't
editing, and send the replacement against the record's current revision.

`people db create family --setup last-social-v1` creates a Family whole-database
share and places seven schemas: `social/Album`, `social/AlbumItem`,
`social/Photo`, `social/Comment`, `social/Post`, `social/Reaction`, and
`social/Member`. The first four are the shared-albums files.
`people db verify ID --setup last-social-v1` checks that share. Add `--finish`
to install a missing schema in an owned database. The 1.0 contract for
`last-social-v1` is that changes only add fields. A breaking change gets a new
setup name.

## Sharing proposals from apps

A local app lists circles with `people circle list` and submits a proposal as
JSON on standard input to `people request submit`. Reuse the same request UUID
when retrying the same declaration. The proposal is saved with
`awaitingApproval`. `people request status UUID` reports its outcome.

An app can request a circle binding, remove a binding, set a direct person
grant. It gives a `role` (`read`, `submit` or `write`) or a `preset`. The
presets are People's names for a role: `viewer` is `read`, and `commenter`
and `album-organizer` are `submit`. The same names work for `--role` and
`--link`. Nothing but the signed role is granted.

The owner decides:

```sh
people request list
people request show UUID
people request approve UUID
people request decline UUID
```

`request show` prints the access the proposal would produce. After approval a
circle binding follows later changes to the circle. A decline is final, and
reusing a declined request's UUID returns the same outcome.

The owner socket trusts every program that runs as its OS user, so an app
running as the owner could run `request approve` itself. Run content apps
outside that trust boundary before treating owner approval as app isolation.

## How sharing works

Grants alone decide direct versus proposal writes in every database
(since 2026-12-03; EdgeVector/lastdb#2186, API_VERSION 55). There is no birth policy
and no `multi_writer` database kind. A `write` grant means Direct entries on
the member's own stream. A `submit` grant means Proposals. `read` / `any`
means read only.

There is one write call for every database: the receiver posts
`POST /app/v6/write` with the database ID and one mutation, and may send an
`Idempotency-Key` header (one non-nil lowercase UUID) to choose the id. The
node asks what its key may do in that database. Where it may write directly
(the publisher, or a member holding `write`), the write is applied and the
call answers 200 with `status: applied`. Where it may only propose (`submit`),
the call answers 202 with `status: pending`, `mutation_id`, and
`submission_seq`. It does not write a record on the receiver, and the
local copy stays as it was until the publisher accepts the proposal and the
receiver pulls it. A write that waits is one mutation with no file. An unknown
id answers 404. A member whose role is `read` is refused: HTTP 403, code
`permission_denied`, message
`this node holds no permission to write in this database`, and no
`Retry-After`. Do not retry. The publisher does not receive that proposal.
Only the publisher's LastDB can read pending changes. It incorporates accepted
proposals onto the signed history. Receivers follow that log and can read the
resulting record after it syncs, with `POST /app/v6/read` and the `database`
field. An app that wants to show the sender's own change before the publisher
accepts it uses `"action": "write_status"` (`POST /app/v6/x/databases`, with
`database` and `mutation_id`) and shows that pending state. The status is
`pending` (the publisher has not decided), `published` (accepted),
`not_accepted` (the publisher said no, and the answer is final) or `unknown`
(this node signed no pending write under that id; a write the node applied
itself has no status). The publisher accepts a create from a `submit` member,
and a replace or delete only of a record that member created. The `expected`
check still applies. Since EdgeVector/lastdb#2041 the member's own node runs
that rule first, on its own copy of the database: a `submit` member's replace
or delete of a record another node created is refused with HTTP 403 and the
code `not_record_creator`, and a change whose `expected` state the copy does
not have is refused with HTTP 409 and the code `expected_state_mismatch`. Such
a change is never sent, and its id stays `unknown`. A change that passes is
sent, and the publisher still decides it. When two `submit` members create the
same key, the first proposal the publisher processes is `published` and the
other is `not_accepted`. An accepted change carries the proposing member's key
as `created_by` and `updated_by`. Write-grant members publish on their own
streams; readers and the publisher discover those streams and fold them.
[How sharing works](https://github.com/EdgeVector/lastdb/blob/main/docs/designs/cloud-api.md)

People turns Share, Deliver and Org into publisher-signed grant
chain entries through LastDB. People may carry signed heads for comparison
only and bootstraps the first relay URL from a publisher-signed `relays`
entry. A grant that exists only in People is never authoritative.
[Relay protocol](https://github.com/EdgeVector/lastdb/blob/main/docs/designs/relay-protocol.md)

## Org

Create an organization database and grant writers `write` so they publish
directly (grants only; no birth policy). With
[Org](https://github.com/EdgeVector/org) and Brain installed, the owner can
run:

```sh
people db create work --org
people db attach-app work brain
org work brain init
org work brain get project-note
```

Use People to assign named `read` or `write` grants and send hand-off consent
codes. Members accept their invitations, wait for the schemas to arrive,
and run the same attach and launcher commands. Each binding stores the
exact database ID and installed command. Use `--org` or `--command` on the
attach command to customize the local label or command. The ordinary
`brain` command selects the personal database.

Org's CI runs stock Brain with the installed People binding command on a loopback
relay. It exercises isolated app data, member publication while the owner is offline,
and persistence across restarts. Member direct publish needs a relay at revision 7+
(EdgeVector/lastdb#2186).

## Registry publication

People's product validation runs in CI, including `people-prepare`. Accepted
source on `main` is published to `next` and promoted to `stable` after Homebrew
qualification via `.github/workflows/publish-app.yml`; DEV `next` registry
listings for `people-prepare` are published by the standing DEV publisher node
(`lastdb app publish --env dev --channel next`, matching `scripts/dev_node.py`). The publisher places the
manifest schemas and verifies the exact signed listing through the native
LastDB registry client. Use a LastDB release that supports versioned app
dependencies.

## What members can change

| Database | Role given to a member | Publication |
| --- | --- | --- |
| Share | `read` or `submit` (proposal-only members); `write` if they should publish directly | `submit` proposals: new records and records the member created. `write` publishes Direct entries on the member's own stream. |
| Deliver | `grant#any` with `read` | The publisher provides read access. |
| Org | Named `read` or `write` (and `submit` for contributors) | Writers hold `write` and publish directly. Contributors hold `submit` and propose. All members receive published records. |

Use `people db create NAME` for a share, or `people db create NAME --org` for
an organization database (same create; Org writers get `write` grants).
`people db show DB` reports the role, the node's current permissions,
and what a member can do. Apps use the ordinary LastDB write call.
An applied write answers `applied`. A proposal answers `pending`
and the app can follow it with `getWriteStatus(mutationId)`.

## Choosing a database for an app

`people pick-database --intent read` lists the databases this node can use
(every database but the default one where the node may read, or write for
`--intent write`). Add `--database ID` to check one selection. The command
returns that database's id and name. The `--spec` and `--version` flags are
removed: a database carries no sharing spec, and a share is decided by what the
node reports for it (`default` and `may`). The app names that id in
the `database` field of each read item or once per write request. A
`/app/v6/write` follows the member's grant (`write` = direct, `submit` = proposal).
LastDB applies the app's schema permissions to each call.

JavaScript and TypeScript apps use [`@lastdb/people-client`](client/README.md)
in `client/`. Its `peopleClient` runs these commands and checks their output.
It ships with People, so it always matches the installed commands.

## How People is checked

A pull request gets syntax, manifest and command-grammar checks
(`.github/workflows/ci-required.yml`) and the sharing modes below
(`.github/workflows/dev-sharing.yml`). It never receives cloud credentials.
Both `ci-required` and `sharing-required` must pass before a merge.

`dev-sharing.yml` runs the sharing modes on a released LastDB, twice. The
newest nightly is the gate (`sharing-required` needs it). Stable LastDB is
The API 6 nightly is the gate. Stable LastDB remains an advisory lane until a stable
release with app API 6 ships; re-require it after that release. The stable
lanes keep running and do not fail `sharing-required`. People does not build
LastDB. The released bundle is Apple silicon only, so the sharing jobs run on
macOS. Only `reference_relay`, which the bundle does not ship, is compiled,
from the LastDB source commit the release names. A nightly that breaks People
fails the gate; report the behavior People relies on to `EdgeVector/lastdb`,
so that it joins the app contract.

The workflow runs:

- On every pull request to `main`.
- On every push to `main`. A green push run starts `publish-app.yml`.
- Every day at 09:23 UTC (`23 9 * * *`).
- By manual dispatch, from any branch. `mode` selects one mode or all.

Every node in these runs has a fresh identity made offline, each mode has its
own relay on 127.0.0.1, and the job holds no secret.

One live check remains, by manual dispatch with `live_check=true` and `mode`
`people-share` or `people-prepare`. It runs the stable LastDB release against
the LastDB Cloud DEV relay. Set `relay_url` to the DEV HTTP origin
(`https://….execute-api….amazonaws.com`, no `/relay` path, no credentials), or
leave it empty to resolve `cloud_api` from `LASTDB_DEV_ENVIRONMENTS_JSON`
(falling back to `${XDG_CONFIG_HOME:-$HOME/.config}/lastdb/dev-environments.json`
or `environments.dev.cloud_api` in the LastDB source of the release).

Database and stream/device ids are 64-character lowercase hex (Hex32), not
UUID. Sharing-request and circle ids remain UUIDs.

To run one mode by hand:

```
gh workflow run dev-sharing.yml -R EdgeVector/people --ref main -f mode=people-org
```

To run the live check:

```
gh workflow run dev-sharing.yml -R EdgeVector/people --ref main \
  -f mode=people-share -f live_check=true
```

Grant-only writes and member direct publish need LastDB at or after
EdgeVector/lastdb#2186 (`4ede9c2c55c1ad13063d067b897e68acaa41ad08`,
API_VERSION 55) and a relay at revision 7+. `people-share`'s Photo file +
`inline_file` thumbnail also needs LastDB app API v48 and shared-database file
sync (included in that commit).

The existing DEV modes named `people-org` and `people-org-lifecycle`
exercise whole-database sharing with larger rosters and grant-only roles.
`people-org` needs a LastDB build with the one write call and `getWriteStatus`
(EdgeVector/lastdb#2046 and #2048), the list of databases that reports `may`
(EdgeVector/lastdb#2049), grant-only direct vs proposal writes (#2186), and a
relay at revision 7+. `people-org-lifecycle` also needs the shared-database
snapshot, cleanup and restore of unified sharing (EdgeVector/lastdb#1995).

A red run on `main` from a schedule or a push opens or updates one GitHub
issue in this repository. The issue is labeled `scheduled-failure`, assigned
to `shiba4life`, and titled `Scheduled failure: DEV sharing`. Only the stable
job can open it; the nightly job only warns. A later schedule or push run
that passes on stable closes it. A manual dispatch does not open or close it.

`people-direct` and `people-org` start four fresh LastDB nodes and
`people-org-lifecycle` five. The other modes start two, a publisher and a
recipient. The two org modes also grant dozens of key-only members: each is a
fresh identity made offline. Its node runs once, only to make its contact with
`people contact`, and no node runs for it after that
(`ci/org_members.py`). The nodes come from the
released LastDB bundle of the job, stable or nightly. Every node has a fresh
identity made offline. No secret or shared account is used, so runs overlap.
The recipe drives this commit's `people` command through the launcher, on
the app socket, with `people` registered:

| Mode | What it proves |
| --- | --- |
| `dev-org` | The LastDB developer Org preset with this checkout (`lastdb dev up --preset org --people-source`), driven by LastDB's own `scripts/operations/dev_org_session.py` at the release's source: the writer publishes while the owner is offline, the reader receives it, the owner catches up and the session resumes. Then `scripts/operations/example_apps_proof.py` runs LastDB's example apps, with the shared list as owner, writer and reader on the preset. Its own job, `dev org preset on LastDB nightly` (gate) and `... stable` (advisory until a stable LastDB with app API 6 ships; re-require it after that release); it starts only `lastdb dev-relay` on loopback |
| `people-share` | Save a contact, set up `shared-albums`, grant, invite, accept and read on a whole-database share, with two scoped content clients; after accept, a `social/Photo` with a full `file` and an `inline_file` thumbnail reaches the recipient byte-identical (needs LastDB shared file sync / API v48+). On the fresh publisher it also proves `last-social-v1`: the seven schemas, one record of each, an added optional field, and a refused field-type change |
| `people-circles` | Circles grant submit from the chain role, Comment proposals, app sharing requests, grants changed outside People, direct grant, and circle edits that keep the stronger grant |
| `people-prepare` | The manifest and schemas produce a valid unsigned registry declaration for this commit on a fresh node |
| `people-link` | Deliver via `grant#any` plus a People consent-code hand-off |
| `people-direct` | Share `submit` members propose, the publisher accepts them with the member as author, two members that propose the same key end with one `published` and one `not_accepted`, a reader is refused, a plain `/app/v6/write` by a submit member is `pending`, and a member can change only its own record (its own node refuses the change to another member's record; a node from before lastdb#2041 sends it and the publisher signs `not_accepted`) |
| `people-org` | Org at org size, with mixed roles: People saves 60 key-only contacts and gives 63 members their roles (45 `read` and 9 `submit` through two circles and `grant set`, 9 `write` through the Org preset), and both People views name exactly those members. A `write` member's write answers `applied` and lands locally; its new record, its change to the publisher's record and its change to a contributor's record reach everyone. A `submit` member's new record and its change to that record are accepted, and its change to another member's record is refused by its own node (`not_record_creator`), or ends `not_accepted` on a node from before lastdb#2041. A reader is refused. People shows each member what its grant allows. A weaker grant for the writer leaves it a writer. The four nodes end with the same records, creators and last authors, and the run reports how long each proposal waited for its decision |
| `people-share-roles` | The role check that `people-share` used to end with, from its own publisher: a short grant, a weaker role request that waits for the next period, `grant remove`, and the grant end within one short period |
| `people-org-restore` | The snapshot half of `people-org-lifecycle` from its own database: People grants the 43 members, the writer publishes directly, the owner snapshots and sweeps, a stopped reader restores, a write member granted after the sweep restores and publishes, and a last snapshot and sweep |
| `people-org-lifecycle` | (Renewal half; its snapshot half is `people-org-restore`, and this leg ends with one snapshot and sweep of its own database.) The life of an org database: People grants 43 members (17 `read`, 17 `submit`, 9 `write`; three run a node) with `--grant-length 90s`. The owner's node renews every grant before its end, and after the first grant end a reader and a writer still receive records and the writer's direct write reaches everyone. `people grant remove` stops renewal for one member; after its grant end the relay refuses its node (HTTP 403), it receives nothing new and holds no role, and the other 42 stay active. The owner takes the one snapshot of the org database and sweeps the relay (`lastdb cloud snapshot --database` and `lastdb cloud sweep --database`, the personal commands). A reader that was stopped before the sweep restarts, installs the snapshot and converges. A write member granted after the sweep installs the snapshot and publishes; the writer, who never stopped, publishes again. The run ends with one more snapshot and sweep, so the relay holds the newest snapshot and what follows it |

Where a recipe is the node owner, it keeps the owner socket. That is schema
placement, roster reads and writes, share settings, a snapshot, an open
link, a member's proposal and its decision, the refused direct write, cloud backup, and node
health. People's own commands do not use those routes.

The recipes are in `ci/`, and the node helpers they use are in `ci/lib/`.
DEV endpoints are supplied via `LASTDB_DEV_ENVIRONMENTS_JSON` (or
`${XDG_CONFIG_HOME:-$HOME/.config}/lastdb/dev-environments.json` locally),
while `lastdb_node/environments.json` (`prod` endpoints and legacy `dev`
fallback) and the LastDB app SDK's data client come from `EdgeVector/lastdb`
at the release's exact source commit. The People client the recipes exercise
is this repo's `client/`.

## Contributing

Open issues and pull requests in this repository. LastDB's
[contributing guide](https://github.com/EdgeVector/lastdb/blob/main/CONTRIBUTING.md)
and [code of conduct](https://github.com/EdgeVector/lastdb/blob/main/CODE_OF_CONDUCT.md)
apply here too. Ask questions in
[LastDB Discussions](https://github.com/EdgeVector/lastdb/discussions).

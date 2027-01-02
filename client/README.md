# People client for JavaScript apps

This client ships with People. Install a LastDB release that speaks
app API version 6 and advertises the `mailbox` extension.
The People install probe checks those requirements without a cloud account.
Sharing additionally needs the matching relay and encrypted mailbox backend.

`@lastdb/people-client` lets a JavaScript or TypeScript app use People. It is a
thin wrapper: each method runs the installed `people` command, reads the JSON
it prints, checks its shape, and returns it. It has no dependencies and no
build step.

It ships inside People's source, so it always matches the People it sits next
to. With People installed from the app registry, the package is the `client`
folder of the installed source: `<apps root>/people/current/source/client`.
Import it from there. The repository root is also an npm-compatible package:
pin its accepted Git SHA with `git+https://github.com/EdgeVector/people.git#SHA`.
This uses the existing Git transport; no npm publication or separate service
is needed. Both package manifests and the app carry the same version.

People manages verified contacts, reusable circles, consent-code invites, and
encrypted single-use invitation conversations. For
schemas, records, and files, use `connect` from `@lastdb/app-sdk` 7.8.
Point both at the same LastDB home. The publisher needs a connected LastDB Cloud
account.

| Method | Command it runs |
| --- | --- |
| `listCircles()` | `people circle list` |
| `requestSharing(request)` | `people request submit`, with the request on standard input |
| `getSharingStatus(requestId)` | `people request status ID` |
| `createSharedDatabase(name)` | `people db create NAME` |
| `createAppDatabase(name, appId)` | `people db create NAME --app APP` |
| `setupDatabase(request)` | `people db create --setup ...` or `people db verify ...` |
| `sealInvitation(databaseId, nodeKey)` | `people invite DATABASE PERSON` (consent code) |
| `acceptInvitation(consent, publisherKey, name?)` | `people db accept`, with the consent code on standard input |
| `inviteReader(database, recipient)` | `people invite --name ... DATABASE PERSON` |
| `createInvite(databaseId, {requestId, role?, appId?})` | Managed `people invitation create` |
| `inspectInvite(invitation, {appId?})` | Local verification and preview; no claim or cloud upload |
| `joinInvite(invitation, {requestId, name?, appId?})` | Managed `people invitation join`, secret on standard input |
| `getInviteStatus(operationId)` | Managed `people invitation status` |
| `cancelInvite(operationId)` | Managed `people invitation cancel` |
| `startInviteWorker({intervalMs?})` | Managed foreground `people invitation process --watch` |

New invitation methods explicitly enter the installed People capability with
`lastdb app run people people`; they do not reuse a content app's identity.
Use the launcher's exact `LASTDB_HOME` as `dataDir`, never derive it from a
temporary capability socket or silently select the personal default node.
Declare People `^5.0.0` as a native app dependency and `app_bind` for the
managed child session. The caller must retain a UUID before create/join:
`operationId` equals that UUID, so status recovers a lost reply without the
invitation token. A duplicate join on this recipient reuses its first claim.
The optional join `name` is a native local database identifier: 1 to 64 ASCII
letters, numbers, hyphens or underscores, excluding `personal` and UUIDs.
Keep friendly labels app-side and use a stable request-derived identifier;
People rejects invalid aliases locally before sending or consuming a claim.
Only a failed unused creation with `retryable: true` may be retried explicitly
with `createInvite` and the same UUID/parameters. Preserve its original end and
do not revive failures automatically on polling or app startup.

An app/server session owns the worker handle and calls `stop()` when exiting.
The handle exposes `running` and `error`; show a stopped worker instead of
claiming invitations will progress. Closing a browser tab leaves the owning
server and worker alive. A later server resumes the same private journal.
The client keeps a parent-owned pipe; abrupt server exit closes it and ends
the worker after its current bounded operation, so it cannot poll as an orphan.
The CLI alternative is an explicit foreground `people invitation process
--watch`. No launchd job is added.

A failed command throws `PeopleError` with `code: 'command_failed'`. New invite
methods use fixed messages safe to display in the local UI; legacy methods use
People's own `people: ...` line. Output of an unexpected shape
throws `PeopleError` with `code: 'invalid_response'`. A database result is the
row People prints, which is LastDB's own database row; `id` is a Hex32
(64 lowercase hex), never a UUID. Sharing-request ids remain UUIDs.

## Share an app's own database

Create an empty named whole-database share when your app owns the schemas.
Save the stable database ID. Place each schema with the `declare_schema`
action of `POST /app/v6/x/databases`. The schema name is `{app id}/{Name}`.
The app declares the `databases` extension. Name the same database id in the
`database` field of each read item or once per write request.
LastDB limits the app by the schemas it declared, not by database. For
standard album and comment schemas, use the setup below.

```ts
import { join } from 'node:path';
import { connect } from '@lastdb/app-sdk';
import { peopleClient } from '@lastdb/people-client';

const people = peopleClient({ dataDir: publisherHome });
const db = connect({
  appId: 'photo-journal',
  socketPath: join(publisherHome, 'owner.sock'),
});
await db.checkVersion();
const database = await people.createSharedDatabase('family-trips');
await db.databasesDeclareSchemaAction({
  action: 'declare_schema', database: database.id, app_id: 'photo-journal', schema: tripSchema,
});
```

The owner runs People on the publisher's device to add verified contacts and
link a circle to the database, for example
`people circle set Family --members Ana --link family-trips=read`. The command
prints the resulting access. Adding `--apply` makes the change. Use
`people db show ID` to see the database's roster. After People confirms the
grant, the app can get a sealed receipt with
`await people.sealInvitation(database.id, anaVerifiedKey)`. The caller delivers
the receipt to Ana. Keep sealed receipts out of logs.

On Ana's device, use a People client pointed at her home. Pass the publisher
key verified independently of the receipt, and save the returned database ID.

```ts
const recipientPeople = peopleClient({ dataDir: recipientHome });
const received = await recipientPeople.acceptInvitation(receipt, verifiedPublisherKey, 'family-trips');
const recipient = connect({
  appId: 'photo-journal',
  socketPath: join(recipientHome, 'owner.sock'),
});

// Wait for this ID to be ready in listDatabases() before reading its content.
const { results: [page] } = await recipient.read({ reads: [{
  kind: 'key', database: received.id,
  schema: 'photo-journal/Trip',
  key: { hash: tripKey },
}] });
if (page.kind === 'error') throw new Error(page.error.message);
const trip = page.kind === 'records' ? page.records[0] : undefined;
```

A change to that received database goes through the one write call, as every
write does: `@lastdb/app-sdk`'s `write({ database: received.id, mutations: [item] })` posts `POST /app/v6/write`. The
node asks what its key may do there. A `write` member gets
`status: "applied"` and publishes Direct entries on its own stream. A
`submit` member gets `status: "pending"` with `mutation_id`: the write is a
proposal, and the call does not write a record locally. Show a proposal as
pending from `databasesWriteStatusAction({ action: 'write_status', database, mutation_id })`
until the publisher decides. The
state is `pending`, then `published` (accepted) or `not_accepted` (final). A
reader's write is refused (403).

Use the same id in the `database` field when another app reads this share on
Ana's device. The owner manages access in People. Grants only add: there is
no revoke, and access ends only when a grant's end passes.

## Propose circle sharing

Choose a circle from `await people.listCircles()` and submit a declaration.
Use one stable UUID for the request and its retries.

```ts
import { randomUUID } from 'node:crypto';

const request = await people.requestSharing({
  requestId: randomUUID(),
  appId: 'photo-journal',
  change: {
    operation: 'setCircleBinding',
    databaseId: database.id,
    circleId: family.id,
    preset: 'commenter',
  },
});
```

The owner reviews the proposal with `people request show <requestId>` and
decides with `people request approve <requestId>` or
`people request decline <requestId>`, using the same LastDB home. The app can
fetch the result with `people.getSharingStatus(request.requestId)`. Status is
`awaitingApproval`, `pending`, `needsReview`, `confirmed`, or `declined`.
Retrying the same request UUID returns that outcome. When confirmed, use
`sealInvitation` for a new recipient. Use `role` (`read`, `submit` or `write`) in place of a preset
to name the signed role. A share is of a whole database: a grant names no schemas. A pending grant update blocks
further changes to its database. Distinct databases can proceed with their own
owner review.

The row `acceptInvitation` returns, and `listDatabases` in the app SDK, say what
this node's key may do in each database: `may` (`read`, `write`, `propose`,
`attach_files`, `grant`, `snapshot`, `cleanup`, each true or false), `role`
(`"read" | "submit" | "write"`, when the grants give one) and `default` (true for
the one database a call reaches when it names none). People's picker returns
`may` with each choice. Use `may.write` for direct publish and `may.propose`
for proposals. A `write` grant publishes Direct entries on the member's own
stream. A `submit` grant may create records and change its own; the publisher
decides each proposal and may sign `not_accepted`. The member's own node
refuses a change that rule does not allow before it sends it: the error code
is `not_record_creator` (403) or `expected_state_mismatch` (409).

## Use a named database setup

People can provision **shared-albums** version 1 with the standard
`social/Album`, `social/AlbumItem`, `social/Photo`, and `social/Comment`
schemas. The owner chooses a local name for provisioning. Other apps open the
selected database by its stable ID and get the verified definitions. Record
reads and writes then name that id in `database`.

```ts
const created = await people.setupDatabase({
  setupName: 'shared-albums', requiredVersion: 1, localName: 'family',
});
const verified = await people.setupDatabase({
  setupName: 'shared-albums', requiredVersion: 1, databaseId: created.databaseId,
});
// Name verified.databaseId in the `database` member of each read and write item.
const albumDefinition = verified.definitions['social/Album']!;
```

`last-social-v1` is the same call with `setupName: 'last-social-v1'`. It places
those four schemas plus `social/Post`, `social/Reaction`, and `social/Member`.

Access comes from publisher-signed grant entries on the LastDB chain. The
member role is `read`, `submit`, or `write` (`write` = direct, `submit` =
proposal). There is no birth policy and no database-wide write map.

Verification by ID also works on a received share once it has synced its
schemas. Setup version 1 requires the catalog's schema shapes and leaves
schema upgrades to an explicit owner operation. Use the same circle and
invitation flow as for an app-owned share.

A LastDB build with retryable whole-database creation resumes interrupted
provisioning by the original local name. An owner can choose an existing
incomplete setup by its ID and pass `finishExisting: true` to install missing
schemas after checking compatibility.

Grant access with a circle, `people grant set`, or `people grant set DB any --role read`
for public read before sealing. Then
`people.inviteReader(database, { name, nodeKey, contactPath })` or
`people.sealInvitation(databaseId, nodeKey)` returns a People consent code.
`contactPath` is a contact file the recipient made with `people contact --out PATH`.
People reuses verified contacts, so later consent codes can omit `contactPath`.

## Local Org development

From your app directory, run `lastdb dev up --preset org`. The developer CLI
uses the installed People source, or a checkout selected with
`--people-source /absolute/path/to/people`. The preset creates four local
identities, exchanges verified contacts, grants each member its role, and
delivers the invitations through People. Run your app with
`lastdb dev exec writer -- <command>`. Read `LASTDB_DEV_DATABASE_ID` and
name that database on each SDK read or write.

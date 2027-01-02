# People

**Remember contacts, organize circles, and manage access to shared LastDB databases. Apps can build on its contacts and invitations.**

A [LastDB](https://lastdb.com) app. LastDB lets you build collaborative apps without running infrastructure.

[App page](https://lastdb.com/apps/people) · [All apps](https://lastdb.com/apps) · [Install LastDB](https://lastdb.com/docs/install) · [Build an app](https://lastdb.com/developer)

Release compatibility and version sources: [VERSIONING.md](VERSIONING.md).

People remembers verified contacts in the local personal database and manages
access to owned named LastDB databases set up for sharing. Contacts need no
LastDB Cloud account. Publishing and sharing need a connected one.

## Commands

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
| `person list [--prefix TEXT]`, `person show PERSON` | The address book, with when each contact was saved (`addedAt`). One person, with what you share and what they share with you |
| `person rename PERSON NAME`, `person remove PERSON` | Rename a contact. Remove one that has no active grant and is in no circle |
| `circle list`, `circle show CIRCLE` | Circles, their members, and their linked databases |
| `circle set CIRCLE [--members A,B] [--link DB=ROLE] [--unlink DB] [--rename NAME]` | Create a circle, or change the named parts of one |
| `circle remove CIRCLE` | Remove a circle and the access it grants |
| `db create NAME [--org]` | Create a whole-database share or an Org database (writers get `write` grants) |
| `db create NAME --app APP` | Create a whole-database share and place an installed app's schemas in it. Run it again to resume, or to add the schemas of a newer version of the app |
| `db create NAME --setup shared-albums or last-social-v1` | The same from a setup built into People. Prefer `--app` when the app is installed |
| `db verify ID --setup NAME [--finish]` | Verify a database against a named setup |
| `db attach-app DB APP [--org NAME] [--command NAME]` | Prepare an installed app and save its database for Org |
| `db app-binding ORG APP` | Read an app's saved database and command |
| `db list`, `db show DB` | Databases. One database with its roster, circles, and pending change |
| `db accept [FILE] --publisher KEY [--name NAME]` | Accept a People consent code (file or stdin) |
| `db retry [DB]` | Resume unfinished sharing updates |
| `grant list [DB]` | Active grants |
| `grant set DB PERSON --role ROLE` | Give one person their own grant on a whole-database share |
| `grant set DB any --role read` | Grant public read (`grant#any`). Only `--role read` is allowed |
| `grant remove DB PERSON` | Remove one person's own grant: renewal stops, access ends at its grant end |
| `grant remove DB any` | Stop renewing public read; access lasts until the current grant end |
| `invite DB PERSON [--out FILE]` | Mint a hand-off consent code after a chain grant |
| `invite DB --open [--out FILE]` | Mint a Deliver consent code after `grant#any` |
| `request submit`, `request status ID` | For apps: propose a sharing change, read its outcome |
| `request list`, `request show ID`, `request approve ID`, `request decline ID` | For the owner: review and decide app proposals |
| `pick-database --intent read\|write [--database ID]` | List the databases an app can use, or select one. `write` lists received databases where the member may propose (`submit`) or publish directly (`write`) |
| `check` | Check that the selected node speaks the exact LastDB API and app API versions before installation |

`PERSON` is a saved contact's name (any case), a node key, or the literal `any`
for public read. If a saved contact is named `any`, grant that person by node
key, or rename the contact, before using `any` for public read. `person add`
and `person rename` refuse a name that another contact has. `DB` is a database
name or ID. `CIRCLE` is a circle name or ID.

## Preview, then apply

`circle set`, `circle remove`, `grant set`, and `grant remove`
change who can reach a database. Without `--apply` they print what would change and change nothing.

```sh
people circle set Family --members Ana,Bea --link family=submit
people circle set Family --members Ana,Bea --link family=submit --apply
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

## Let people join from your web app

Your app can share a database with other people through one link. Whoever opens the link asks
to join, the owner says yes or no, and from then on everyone has the same records and can work
offline. There is no server to run and nothing to install: each person's LastDB runs in the web
page, with a key of its own.

```sh
npm install git+https://github.com/EdgeVector/people.git#COMMIT
```

Both sides start the same way:

```js
import { openLastDB } from '@lastdb/people-client/web/node';
import { openPeople } from '@lastdb/people-client/web';

const node = await openLastDB();
const people = await openPeople(node, { app: 'trip-planner' });
```

To look in the mailbox often only while a reply is expected, and rarely when idle, open with
`adaptiveChecks: true`. The default stays off, so an app that does not pass it keeps today's
timing. With `every: 0`, `sync({ mailbox: 'none' })` syncs databases and does not read the
mailbox; `wake()` reads it now.

```js
const people = await openPeople(node, { app: 'trip-planner', adaptiveChecks: true });
```

**The owner** makes a database for the app's records, once, and shares it:

```js
const { ok } = await node.call({ op: 'create_database', name: 'rome', setup: [{
  app_id: 'trip-planner',
  schema: {
    name: 'trip-planner/Day', descriptive_name: 'Day', purpose_statement: 'One day of a trip.',
    record_keys: { primary: { kind: 'hash' } },
    fields: { city: { type: 'string', description: 'Where we are.' } },
  },
}] });
const database = ok.id;

const link = await people.share(database, { page: 'https://trips.example/' });
people.onAsk((ask) => showRequest(ask.name, () => ask.allow(), () => ask.decline()));
```

**The person who joins**

```js
const { database } = await people.join(location.href, { name: 'Ana' });
```

`join` waits for the owner's answer. If the page closes before that, call it again with the same
link. It carries on and does not ask twice.

**Everyone** reads and writes with the node. The library syncs every two seconds:

```js
const day = { database, schema: 'trip-planner/Day', hash: 'day-1' };
await node.call({ op: 'put_record', ...day, record: { city: 'Rome' } });
const { ok } = await node.call({ op: 'get_record', ...day });   // ok.record.city
people.onChange((databases) => redraw());
```

**To choose when to sync**, open with `every: 0`. Then nothing moves until your app calls `sync`,
which also sends and answers requests to join. Only `allow` and `decline` go out at once. Call it when the page opens or comes back, after a
write, and on a timer while someone is looking:

```js
const people = await openPeople(node, { app: 'trip-planner', every: 0 });

async function refresh() {
  const { databases, nextInMs } = await people.sync();
  const mine = databases.find((one) => one.id === database);
  showStatus(mine?.outcome, mine?.unsent);          // 'offline' is an answer, not an error
  if (!document.hidden) setTimeout(refresh, Math.min(nextInMs, 5000));
}
```

`join` then resolves after a `sync` that brought the answer.

**The owner's list** is in the owner's own LastDB:

```js
const list = await people.people(database);      // name, key, state, role, until
await people.remove(database, list[0].key);      // resolves to { until }
```

What to know:

- The owner needs a LastDB Cloud plan. The people who join do not. Without a plan, `share` fails
  with the code `needs_plan`.
- LastDB Cloud takes calls only from web addresses it knows. Open an issue here to have yours
  added.
- The page needs two response headers: `Cross-Origin-Opener-Policy: same-origin` and
  `Cross-Origin-Embedder-Policy: require-corp`. If your bundler moves files, serve the
  package's `web/node` folder and pass its address as `openLastDB({ base })`.
- Anyone who has the link can ask. The name is what they typed, so allow only people you expect.
  `share(database, { newLink: true })` replaces the link.
- The owner sees requests when the owner's app is open. The app of the person who asks can be
  closed by then. LastDB Cloud keeps a request for two days, and that app sends it again when it
  is open after that. If the owner's app has been closed for a day or more, a new request waits
  on the other side until both are open.
- While the owner's app is closed, 16 people can ask in each 8-hour period, and a request after
  that waits in the same way. The app gets those places ready in its first half minute or so after
  `share`; until then there are 4. With the app open, up to 256 can ask in a period.
- A removed person gets nothing new once their access ends, which takes 7 days at most, and
  keeps what they already have. `accessMs` in `share` makes that shorter. The owner's app renews
  everyone else's access while it runs, so if it stays closed for longer than that, the others
  stop syncing until it opens again.
- One browser tab of a site runs the node at a time.

`scripts/sync-check.sh` has four people in Chrome ask, sync and leave this way, and CI requires it. The same check also runs one pass with `adaptiveChecks` on: the request, the yes, the join, and a write from each side.

## Let people join from your iPhone or Mac app

It is the same sharing, and the same link works in both: a phone can join what a web page shares.
In Xcode, add `https://github.com/EdgeVector/people` at version `5.7.1` or later and import `LastDBPeople`. It
brings the LastDB SDK with it.

```swift
let people = try await People.open(app: "trip-planner")
```

**The owner**

```swift
let link = try await people.share(database)
for await ask in people.asks { requests.append(ask) }   // then ask.allow() or ask.decline()
```

**The person who joins**

```swift
let trip = try await people.join(link, name: "Ana").database
```

**Everyone** reads and writes. The library syncs every two seconds, or only when you call `sync`
if you open it with `every: nil`:

```swift
try await people.run { db in try db.putRecord(database: trip, schema: "trip-planner/Day", hash: "day-1", record: day) }
let synced = await people.sync()                         // each database: outcome, unsent, more
for await databases in people.changes { reload() }
```

`people.list(database)` is the owner's list, and `people.remove(database, person: key)` takes
someone's access away. What to know about plans, links and removal is the same as above. Three
more things for apps:

- iOS stops an app in the background. It syncs again when it is back in front.
- If the app has a LastDB open already, pass it: `People.open(db, app: "trip-planner")`.
- It uses the LastDB Swift SDK by version, so it goes together with every library in the app
  that accepts the same version.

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

`people invitation cancel UUID` cancels an unused invitation on its creating
device. Treat links as secrets.

## Whole-database sharing

A circle is one list of people with links to any number of databases. Each
link carries a role on the whole database: `read`, `submit` or `write`.

```sh
people circle set Family --members Ana,Bea --link family=submit --link trips=read --apply
people invite family Ana --out ana-consent.txt
```

For one person outside any circle, use a direct grant:

```sh
people grant set family Cal --role submit --apply
```

The recipient accepts the consent code with the publisher's independently
verified key:

```sh
people db accept ana-consent.txt --publisher "$trusted_publisher_key" --name family
```

JavaScript and TypeScript apps use [`@lastdb/people-client`](client/README.md)
in `client/`.

## Development

`.github/workflows/ci-required.yml` and `.github/workflows/dev-sharing.yml` are
the merge gates. The recipes are in `ci/`.

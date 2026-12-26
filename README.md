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
| `grant remove DB PERSON` | Remove one person's own grant: renewal stops, access ends at its grant end |
| `invite DB PERSON [--out FILE]` | Mint a hand-off consent code after a chain grant |
| `invite DB --open [--out FILE]` | Mint a Deliver consent code after `grant#any` |
| `request submit`, `request status ID` | For apps: propose a sharing change, read its outcome |
| `request list`, `request show ID`, `request approve ID`, `request decline ID` | For the owner: review and decide app proposals |
| `pick-database --intent read\|write [--database ID]` | List the databases an app can use, or select one. `write` lists received databases where the member may propose (`submit`) or publish directly (`write`) |
| `check` | Check that the selected node speaks the exact LastDB API and app API versions before installation |

`PERSON` is a saved contact's name (any case), or a node key. `person add` and
`person rename` refuse a name that another contact has. `DB` is a database name or
ID. `CIRCLE` is a circle name or ID.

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

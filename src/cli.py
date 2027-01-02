"""The `people NOUN VERB` command grammar."""

import argparse
import os
from pathlib import Path

from sharing import DEFAULT_GRANT_LENGTH


def flag(*names, **options):
    return names, options


APPLY = (
    flag("--apply", action="store_true", help="Make the change. Without it the command only previews"),
    flag("--token", help="With --apply, refuse unless the change still matches this preview"),
)
RESOLVE = flag("--resolve", action="append", metavar="DATABASE:PERSON=keep|people",
               help="Keep a grant made outside People as a direct grant, or apply People's grant")
PERSON = flag("person", help="Saved contact name, node key, or `any` for public read")
DEFER = flag("--defer-conflicts", action="store_true",
             help="With --apply, leave a database with an unresolved outside grant pending for `db retry`")
DATABASE = flag("database", help="Database name or ID")
ROLE = flag("--role", default="read", metavar="read|submit|write",
            help="The signed role, or People's name for one (viewer, commenter, album-organizer). Default: read")
SETUP_VERSION = flag("--version", type=int, default=1, help="Setup version")

COMMANDS = {
    "person": ("Saved contacts", {
        "add": ("Verify a contact file and save the contact", (
            flag("name"), flag("--node-key", required=True, help="Independently verified node key"),
            flag("--contact", required=True, type=Path, help="Contact file the person made with `people contact`"))),
        "list": ("List saved contacts", ()),
        "show": ("Show what you share with a person and what they share with you", (PERSON,)),
        "rename": ("Change a contact's name", (PERSON, flag("name", help="New name"))),
        "remove": ("Remove a contact that has no active grant and no circle membership", (PERSON,)),
    }),
    "contact": ("Make this node's contact: the signed public keys another person saves with `person add`", (
        flag("--out", type=Path, help="Write the contact to this file. Default: print it"),)),
    "circle": ("Reusable lists of people linked to databases", {
        "list": ("List circles with their members and linked databases", ()),
        "show": ("Show one circle", (flag("circle", help="Circle name or ID"),)),
        "set": ("Create a circle or change the named parts of one", (
            flag("circle", help="Circle name or ID"),
            flag("--members", metavar="PERSON,PERSON", help="Replace the members. Use '' for none"),
            flag("--link", action="append", default=[], metavar="DATABASE=read|submit|write",
                 help="Link a database with the role its members get on the whole database"),
            flag("--unlink", action="append", default=[], metavar="DATABASE", help="Remove a database link"),
            flag("--rename", metavar="NAME"), RESOLVE, DEFER, *APPLY)),
        "remove": ("Remove a circle and the access it grants", (
            flag("circle", help="Circle name or ID"), RESOLVE, DEFER, *APPLY)),
    }),
    "db": ("Shared databases", {
        "create": ("Create a share or an organization database", (
            flag("name"),
            flag("--org", action="store_true",
                 help="Organization database: grant writers `write` so they publish directly"),
            flag("--setup", help="Install a named setup, for example shared-albums or last-social-v1"),
            SETUP_VERSION)),
        "verify": ("Verify a database against a named setup", (
            flag("database", help="Exact database ID"), flag("--setup", required=True), SETUP_VERSION,
            flag("--finish", action="store_true", help="Install missing setup schemas in an owned database"))),
        "attach-app": ("Save an installed app on an owned database or a joined organization database", (
            DATABASE, flag("app", help="Installed app ID"),
            flag("--org", help="Organization name. Default: the database name"),
            flag("--command", help="Installed command to launch. Default: the app ID"))),
        "app-binding": ("Read the saved database for an organization and app", (
            flag("org", help="Organization name"), flag("app", help="Installed app ID"))),
        "list": ("List owned and received databases", ()),
        "show": ("Show one database, its roster and any pending change", (DATABASE,)),
        "accept": ("Accept a People consent code", (
            flag("receipt", nargs="?", help="Consent file. Default: read standard input"),
            flag("--publisher", required=True, help="Independently verified publisher node key"),
            flag("--name", help="Local database name"))),
        "retry": ("Resume unfinished sharing updates", (
            flag("database", nargs="?", help="Database name or ID. Default: all"), RESOLVE)),
    }),
    "grant": ("Access for one person on one database, or public read with `any`", {
        "list": ("List active grants", (flag("database", nargs="?", help="Database name or ID. Default: all"),)),
        "set": ("Give one person their own grant, or public read with `any --role read`", (
            DATABASE, PERSON, ROLE, RESOLVE, *APPLY)),
        "remove": ("Stop renewing one person's grant or public read (`any`); access ends at its grant end", (
            DATABASE, PERSON, RESOLVE, *APPLY)),
    }),
    "invite": ("Mint a hand-off consent code after a chain grant", (
        DATABASE, flag("person", nargs="?", help="Saved contact name, or node key"),
        flag("--open", action="store_true",
             help="Mint a Deliver consent code (grant#any); do not name a person"),
        flag("--name", help="Contact name, with --contact"),
        flag("--contact", type=Path, help="Contact file from `people contact`, for a new or updated contact"),
        flag("--out", type=Path, help="Write the consent code to this file, readable by you only"))),
    "invitation": ("Single-use encrypted invitations managed by People", {
        "create": ("Create an invitation for one new member", (
            DATABASE, flag("--request-id", help="Stable operation UUID; reuse when retrying"),
            flag("--role", choices=("read", "submit", "write"), default="submit"),
            flag("--serve", action="store_true", help="Print the link, then process invitations in the foreground"),
            flag("--app", help="Installed content app whose schemas are prepared in the database"))),
        "join": ("Request membership with an invitation link", (
            flag("receipt", nargs="?", help="Link file. Default: standard input"),
            flag("--request-id", help="Stable local operation UUID"),
            flag("--name", help="Local database name"), flag("--app", help="Expected content app"))),
        "inspect": ("Verify an invitation and show its access without claiming it", (
            flag("receipt", nargs="?", help="Link file. Default: standard input"), flag("--app", help="Expected content app"))),
        "status": ("Read durable local invitation progress", (flag("operation"),)),
        "cancel": ("Cancel an unused invitation on its creating device", (flag("operation"),)),
        "process": ("Process pending invitations on this device", (
            flag("--watch", action="store_true", help="Run until this foreground process is stopped"),
            flag("--exit-on-stdin-close", action="store_true", help=argparse.SUPPRESS),
            flag("--interval-ms", type=int, default=2000))),
    }),
    "request": ("Sharing changes proposed by apps", {
        "submit": ("Save a JSON declaration from standard input for owner review", ()),
        "status": ("Read the outcome of a proposal", (flag("request_id"),)),
        "list": ("List proposals awaiting a decision", (flag("--cursor", help="Continue from nextCursor"),)),
        "show": ("Preview what approving a proposal changes", (flag("request_id"), RESOLVE)),
        "approve": ("Approve a proposal and apply it", (flag("request_id"), RESOLVE, APPLY[1])),
        "decline": ("Decline a proposal", (flag("request_id"),)),
    }),
    "pick-database": ("List databases an app can use, or select one by ID", (
        flag("--intent", required=True, choices=("read", "write")), flag("--database", help="Exact database ID"))),
    "check": ("Check LastDB owner API compatibility before installation", ()),
}


def parser():
    home = os.environ.get("LASTDB_HOME")
    command = argparse.ArgumentParser(
        prog="people", description="Remember people and share databases from one LastDB home.")
    command.add_argument("--data-dir", required=not home, default=home, type=Path)
    command.add_argument("--lastdb", type=Path, help="LastDB executable. Default: lastdb on PATH")
    command.add_argument("--grant-length", default=DEFAULT_GRANT_LENGTH, metavar="LENGTH",
                         help="How long each grant this command writes lasts: 24h, 7d, 10m or 90s. "
                              "Renew with a new grant before it ends. Default: 24h")
    command.add_argument("--json", action="store_true", help="Print JSON. This is the default when piped")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    nouns = command.add_subparsers(dest="noun", required=True, metavar="COMMAND")
    for noun, (summary, body) in COMMANDS.items():
        if isinstance(body, dict):
            verbs = nouns.add_parser(noun, help=summary).add_subparsers(dest="verb", required=True, metavar="VERB")
            leaves = [(verbs.add_parser(verb, help=text, parents=[shared]), flags)
                      for verb, (text, flags) in body.items()]
        else:
            leaves = [(nouns.add_parser(noun, help=summary, parents=[shared]), body)]
        for leaf, flags in leaves:
            for names, options in flags:
                leaf.add_argument(*names, **options)
    return command

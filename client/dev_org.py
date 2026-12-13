"""Provision isolated People identities for 'lastdb dev up --preset org'."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "src"))
from lastdb import LastDB, PeopleError, node_sockets  # noqa: E402


class Member:
    def __init__(self, session, name):
        self.name = name
        self.home = Path(session["root"]) / name
        self.cli = session["cli"]
        install_env = {
            key: value for key, value in os.environ.items()
            if key in ("LASTDB_DEV_ENVIRONMENTS_JSON", "LASTDB_DEV_ENVIRONMENTS_FILE")
            or not key.startswith("LASTDB_")
        }
        install_env.update(
            LASTDB_HOME=str(self.home),
            LASTDB_DEV_ACTIVE="1",
            LASTDB_APPS_ROOT=str(self.home.parent / "apps" / self.home.name),
        )
        install = subprocess.run(
            [self.cli, "--data-dir", str(self.home), "app", "dev-install", str(SOURCE)],
            env=install_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, timeout=180,
        )
        if install.returncode:
            detail = install.stderr.strip() or install.stdout.strip() or "LastDB dev install failed"
            raise ValueError(detail)
        apps = Path(session["root"]) / "apps" / name
        self.data = apps / "people/data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("LASTDB_")}
        self.env.update(LASTDB_HOME=str(self.home), LASTDB_APP="people", LASTDB_APP_DATA=str(self.data),
                        LASTDB_APPS_ROOT=str(apps),
                        LASTDB_SOCKET_PATH=str(node_sockets(self.cli, self.home)[1]))

    def people(self, *args, stdin=None):
        command = [sys.executable, "-B", str(SOURCE / "src/people"), "--json", "--lastdb", self.cli, *args]
        result = subprocess.run(command, input=stdin or "", env=self.env, text=True,
                                stdout=subprocess.PIPE, timeout=90, check=True)
        return json.loads(result.stdout)

    def contact(self, directory):
        """This member's People contact, as its node key and the contact file."""
        path = directory / (self.name + ".contact")
        key = self.people("contact", "--out", str(path))["nodeKey"]
        if not re.fullmatch(r"[a-f0-9]{64}", key):
            raise ValueError("invalid node key")
        return key, path

    def databases(self):
        db = LastDB(self.home, Path(self.cli))
        db.app_id, db.socket = "people", Path(self.env["LASTDB_SOCKET_PATH"])
        return db.databases("list")["databases"]


def role(owner, database, key):
    members = owner.people("db", "show", database).get("sharing", {}).get("members", [])
    return next((m["role"] for m in members if m["nodeKey"] == key), None)


def grant(owner, database, key, wanted):
    if role(owner, database, key) == wanted:
        return
    response = owner.people("grant", "set", database, key, "--role", wanted, "--apply")
    for _ in range(5):
        if response.get("applied") and role(owner, database, key) == wanted:
            return
        time.sleep(1)
        response = owner.people("db", "retry", database)
    raise ValueError(f"owner could not confirm the {wanted} grant")


def setup(session):
    members = {name: Member(session, name) for name in session["nodes"]}
    owner = members.pop("owner")
    # A retry after a partial setup returns the original database even if the parent
    # never received its ID. Each session owns a fresh publisher identity.
    db = LastDB(owner.home, Path(owner.cli))
    db.app_id, db.socket = "people", Path(owner.env["LASTDB_SOCKET_PATH"])
    database = db.databases("create", name="dev-org",
                            request_id="lastdb-dev-org-v1")["database"]["id"]
    if session.get("database") not in (None, database):
        raise ValueError("the owner returned a different org database")
    with tempfile.TemporaryDirectory(dir=session["root"]) as tmp:
        folder = Path(tmp)
        publisher_key, _ = owner.contact(folder)
        seen = {publisher_key}
        for name, member in members.items():
            key, contact = member.contact(folder)
            if key in seen:
                raise ValueError("two nodes share an identity")
            seen.add(key)
            wanted = session["nodes"][name]
            owner.people("person", "add", name, "--node-key", key, "--contact", str(contact))
            grant(owner, database, key, wanted)
            if not any(row["id"] == database for row in member.databases()):
                invitation = owner.people("invite", database, key)
                joined = member.people("db", "accept", "--publisher", publisher_key, "--name", "dev-org",
                                       stdin=invitation["consent"])
                if joined["id"] != database:
                    raise ValueError("invitation accepted a different database")
            deadline = time.monotonic() + 90
            while not any(row["id"] == database and row.get("role") == wanted for row in member.databases()):
                if time.monotonic() > deadline:
                    raise ValueError(f"{name} has not received its grant")
                time.sleep(0.25)
    return database


if __name__ == "__main__":
    try:
        print(setup(json.load(sys.stdin)))
    except (ValueError, KeyError, OSError, PeopleError, subprocess.SubprocessError) as error:
        sys.exit(f"People developer preset: {error}")

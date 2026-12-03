"""Run stock Brain through People and Org on an isolated local relay."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from org_owner import PEOPLE

SLUG = "ci-org-member-note"


def run(cli, scratch):
    links = scratch / ".local" / "bin"
    links.mkdir(mode=0o700, parents=True)
    (links / "lastdb").symlink_to(cli)
    env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL") if name in os.environ}
    env.update(HOME=str(scratch), PATH=str(links) + os.pathsep + env.get("PATH", os.defpath),
               GIT_TERMINAL_PROMPT="0", LASTSEEK_BIN=str(scratch / "absent-lastseek"))

    def dev(*args, input=None, check=True, timeout=120):
        result = subprocess.run([cli, "dev", *args], cwd=scratch, env=env, input=input,
                                text=True, capture_output=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(f"lastdb dev {args[0]}: {result.stderr.strip()[-800:]}")
        return result

    def installed(role, command, *args, **options):
        return dev("exec", "--as-app", "people", role, "--", PEOPLE / "src" / command,
                   *args, **options)

    def people(role, *args, **options):
        return json.loads(installed(role, "people", *args, **options).stdout)

    def contact(role):
        target = scratch / f"{role}.contact"
        result = dev("exec", role, "--", cli, "--data-dir", homes[role], "share", "contact", "--out", target)
        return json.loads(result.stdout)["recipient_public_key"], target

    def wait_for(description, operation):
        deadline = time.monotonic() + 120
        message = ""
        while time.monotonic() < deadline:
            result = operation()
            if result.returncode == 0:
                return result
            message = result.stderr.strip()[-300:]
            time.sleep(1)
        raise RuntimeError(f"timed out waiting for {description}: {message}")

    try:
        session = json.loads(dev("up", "--preset", "org", "--people-source", PEOPLE,
                                 "--json", timeout=240).stdout)
        if session["relay"]["kind"] != "local" or not session["relay"]["url"].startswith("http://127.0.0.1:"):
            raise RuntimeError("the operation requires its own loopback relay")
        homes = {node["name"]: node["home"] for node in session["nodes"]}
        for role in ("owner", "writer", "reader"):
            dev("install", role, PEOPLE, timeout=180)
            app_home = scratch / f"install-{role}"
            app_bin = app_home / ".local" / "bin"
            app_bin.mkdir(mode=0o700, parents=True)
            (app_bin / "lastdb").symlink_to(cli)
            dev("exec", role, "--", "/usr/bin/env", f"HOME={app_home}", cli,
                "setup", "--app", "brain", "--non-interactive",
                "--env", "prod", "--channel", "next", "--json", timeout=300)

        owner_key, _ = contact("owner")
        work = people("owner", "db", "create", "work", "--org")
        if work.get("policy") != "multi_writer":
            raise RuntimeError("People did not create a multi-writer database")
        people("owner", "db", "attach-app", "work", "brain", timeout=150)

        for role, grant in (("writer", "write"), ("reader", "read")):
            key, path = contact(role)
            people("owner", "person", "add", role, "--node-key", key, "--contact", path)
            people("owner", "grant", "set", "work", key, "--role", grant, "--apply")
            receipt = scratch / f"{role}.consent"
            people("owner", "invite", "work", key, "--out", receipt)
            joined = people(role, "db", "accept", receipt, "--publisher", owner_key, "--name", "work")
            if joined["id"] != work["id"]:
                raise RuntimeError(f"{role} joined a different database")
            attached = wait_for(f"{role} to receive the Brain schemas",
                                lambda: installed(role, "people", "db", "attach-app",
                                                  "work", "brain", check=False))
            if json.loads(attached.stdout)["databaseId"] != work["id"]:
                raise RuntimeError(f"{role} bound Brain to a different database")
            installed(role, "org", "work", "brain", "init")

        dev("stop", "owner")
        if dev("exec", "owner", "--", "true", check=False).returncode == 0:
            raise RuntimeError("the owner is still running")
        payload = "---\ntype: concept\ntitle: Org member proof\n---\nShared from the writer\n"
        installed("writer", "org", "work", "brain", "put", SLUG, input=payload)
        note = wait_for("the reader to see the member's Brain note",
                        lambda: installed("reader", "org", "work", "brain",
                                          "get", SLUG, "--type", "concept", "--json", check=False))
        if json.loads(note.stdout)["body"] != "Shared from the writer":
            raise RuntimeError("Brain read a different note")
        denied = installed("reader", "org", "work", "brain", "put", SLUG + "-denied",
                           input=payload, check=False)
        if denied.returncode == 0:
            raise RuntimeError("a read-only member could publish a Brain note")
        dev("stop", "reader")
        dev("start", "reader")
        after = installed("reader", "org", "work", "brain", "get", SLUG, "--type", "concept", "--json")
        if json.loads(after.stdout)["body"] != "Shared from the writer":
            raise RuntimeError("Brain lost the member's note across a reader restart")
        print("Stock Brain published from the writer and the reader read the note before and after restart with the owner offline.")
    except RuntimeError:
        for log in sorted(scratch.glob(".local/state/lastdb/sessions/*/*/process.log")):
            lines = log.read_text(errors="replace").splitlines()
            for line in [line for line in lines if "ERROR" in line or "socket path" in line][-5:]:
                print(f"{log.parent.name}: {line[-400:]}")
        raise
    finally:
        dev("down", "--delete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True)
    options = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("run this product operation in CI")
    with tempfile.TemporaryDirectory(prefix="o-", dir="/tmp") as directory:
        run(options.cli.resolve(strict=True), Path(directory))


if __name__ == "__main__":
    main()

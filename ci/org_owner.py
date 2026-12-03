"""Run the People and Org commands with stock Brain on a local LastDB dev node."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


PEOPLE = Path(__file__).resolve().parents[1]
SLUG = "ci-org-owner-note"


def require_refusal(result, expected):
    if result.returncode == 0 or expected not in result.stderr:
        raise RuntimeError(f"expected refusal {expected!r}, got {result.stderr.strip()[-600:]!r}")


def exercise(cli, scratch):
    links = scratch / ".local" / "bin"
    links.mkdir(mode=0o700, parents=True)
    (links / "lastdb").symlink_to(cli)
    env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL") if name in os.environ}
    env.update(HOME=str(scratch), PATH=str(links) + os.pathsep + env.get("PATH", os.defpath),
               GIT_TERMINAL_PROMPT="0", LASTSEEK_BIN=str(scratch / "absent-lastseek"))

    def dev(*args, input=None, check=True, timeout=90):
        result = subprocess.run([cli, "dev", *args], cwd=scratch, env=env, input=input,
                                text=True, capture_output=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(f"lastdb dev {args[0]} failed: {result.stderr.strip()[-1200:]}")
        return result

    def people(command, *args, **options):
        return dev("exec", "--as-app", "people", "owner", "--", PEOPLE / "src" / command, *args, **options)

    def binding(org):
        return json.loads(people("people", "db", "app-binding", org, "brain").stdout)

    def brain(scope, *args, **options):
        if scope is None:
            return dev("exec", "owner", "--", links / "brain", *args, **options)
        return people("org", scope, "brain", *args, **options)

    def expect_notes(notes):
        for scope, expected in notes:
            result = brain(scope, "get", SLUG, "--type", "concept", "--json")
            if json.loads(result.stdout)["body"] != expected:
                raise RuntimeError(f"Brain read a different note in {scope or 'personal'}")

    try:
        info = json.loads(dev("up", "--json", timeout=180).stdout)
        if info["relay"]["kind"] != "local" or not info["relay"]["url"].startswith("http://127.0.0.1:"):
            raise RuntimeError("the proof requires a loopback relay")
        dev("install", "owner", PEOPLE, timeout=180)
        dev("exec", "owner", "--", cli, "setup", "--app", "brain", "--non-interactive",
            "--env", "prod", "--channel", "next", "--json", timeout=300)
        require_refusal(brain("work", "get", SLUG, check=False), "work has no binding")
        work = json.loads(people("people", "db", "create", "work").stdout)
        family = json.loads(people("people", "db", "create", "family").stdout)
        attach_work = ("people", "db", "attach-app", "work", "brain")
        attach_family = ("people", "db", "attach-app", "family", "brain", "--org", "home")
        work_binding = json.loads(people(*attach_work, timeout=150).stdout)
        home_binding = json.loads(people(*attach_family, timeout=150).stdout)
        if work_binding["databaseId"] != work["id"] or home_binding["databaseId"] != family["id"]:
            raise RuntimeError("People stored a different database ID")
        if json.loads(people(*attach_work, timeout=150).stdout) != work_binding:
            raise RuntimeError("repeating attach changed the binding")
        conflict = people("people", "db", "attach-app", "family", "brain", "--org", "work", check=False)
        require_refusal(conflict, "work already has a different binding for brain")
        if binding("work") != work_binding or binding("home") != home_binding:
            raise RuntimeError("People did not preserve the saved bindings")
        print("Missing bindings were refused, repeat attach preserved the binding, and a conflicting attach was refused.")

        notes = ((None, "Personal note"), ("work", "Work note"), ("home", "Family note"))
        for scope, value in notes:
            brain(scope, "init")
            brain(scope, "put", SLUG, input=f"---\ntype: concept\ntitle: Org owner proof\n---\n{value}\n")
        expect_notes(notes)
        dev("down")
        dev("up", "--json", timeout=180)
        if binding("work") != work_binding or binding("home") != home_binding:
            raise RuntimeError("an Org binding changed across the node restart")
        expect_notes(notes)
        print("Stock Brain read three different values under the same slug across personal and two Org databases, before and after restart.")
    finally:
        dev("down", "--delete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", type=Path, required=True)
    options = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("run this product operation in CI")
    with tempfile.TemporaryDirectory(prefix="org-owner-", dir="/tmp") as directory:
        exercise(options.cli.resolve(strict=True), Path(directory))


if __name__ == "__main__":
    main()

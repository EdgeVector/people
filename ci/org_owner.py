"""Run the People and Org commands with stock Brain on a local LastDB dev node."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


PEOPLE = Path(__file__).resolve().parents[1]
SLUG = "ci-org-owner-note"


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

    try:
        info = json.loads(dev("up", "--json", timeout=180).stdout)
        if info["relay"]["kind"] != "local" or not info["relay"]["url"].startswith("http://127.0.0.1:"):
            raise RuntimeError("the proof requires a loopback relay")
        dev("install", "owner", PEOPLE, timeout=180)
        dev("exec", "owner", "--", cli, "setup", "--app", "brain", "--non-interactive",
            "--env", "prod", "--channel", "next", "--json", timeout=300)
        database = json.loads(people("people", "db", "create", "work").stdout)
        refused = people("org", "work", "brain", "get", SLUG, check=False)
        if refused.returncode == 0 or "has no binding" not in refused.stderr:
            raise RuntimeError("an unconfigured Org launch did not stop at lookup")
        binding = json.loads(people("people", "db", "attach-app", "work", "brain", timeout=150).stdout)
        if binding["databaseId"] != database["id"]:
            raise RuntimeError("People stored a different database ID")
        if json.loads(people("people", "db", "app-binding", "work", "brain").stdout) != binding:
            raise RuntimeError("People did not read back its saved binding")

        def brain(*args, **options):
            return dev("exec", "owner", "--", links / "brain", *args, **options)

        def org_brain(*args, **options):
            return people("org", "work", "brain", *args, **options)

        for launch, value in ((brain, "Personal note"), (org_brain, "Work note")):
            launch("init")
            launch("put", SLUG, input=f"---\ntype: concept\ntitle: Org owner proof\n---\n{value}\n")
        personal = json.loads(brain("get", SLUG, "--type", "concept", "--json").stdout)["body"]
        work = json.loads(org_brain("get", SLUG, "--type", "concept", "--json").stdout)["body"]
        if (personal, work) != ("Personal note", "Work note"):
            raise RuntimeError("the two Brain commands did not read their own writes")
        print("Stock Brain read distinct values at the same slug through plain Brain and org work brain.")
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

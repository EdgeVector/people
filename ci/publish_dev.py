"""List this commit of People in the DEV registry, from a fresh node.

A registry listing is tied to one exact LastDB API version, so People has to
be listed again after each LastDB API change. `lastdb app publish` takes the
API version from the node it talks to, and it refuses a node that holds an
app schema the manifest does not list. A node that ran an older People holds
such schemas. This command therefore starts a new, empty node from the given
LastDB programs, places this checkout's schemas the way the installer does,
and publishes against that node. The node and its home are removed after.

Run it by hand from a clean checkout of the commit to list. Without
`--publish` it only validates the declaration, on a new offline identity, and
prints it. With `--publish` the node is the standing DEV node: DEV follows the
PROD rule, so a node publishes an app with its own key under its own ExeMem
account. The command reads that node's identity seed from standard input,
builds a fresh home from it, and runs plain `lastdb app publish`. It passes no
key file and no account key, and it refuses to run with `EXEMEM_DEV_API_KEY`
set. The seed is LastSecrets
`lastdb-dev-app-registry-node-identity-seed-20261201`:

    env -u OBS_SENTRY_DSN lastsecrets get lastdb-dev-app-registry-node-identity-seed-20261201 | \
        PYTHONPATH=ci/lib python3 ci/publish_dev.py --bin-dir <dir> --version <version> --publish

The account that owns the DEV listing and the key the listing must show are
`DEV_NODE_ACCOUNT` and `DEV_NODE_PUBLISHER_KEY` below. The registry's README
(`EdgeVector/lastdb-app-registry`, "Standing DEV node") is their source.

`--bin-dir` holds `lastdb` and `lastdbd` as real files, not symlinks. Use a
LastDB release that supports versioned app dependencies. Its native `app list`
verifies the signed registry and reads back the exact source, version, API,
build and standing DEV publisher identity. Its API version is the one the
listing gets.
"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from node import OwnedNode, Programs
from people_app import ROOT
from support import OperationError, failure, require, running

sys.path.insert(0, str(ROOT / "src"))
from app import PeopleApp  # noqa: E402
from sharing import DEFAULT_GRANT_LENGTH, parse_grant_length  # noqa: E402
from lastdb import LastDB  # noqa: E402

APP_ID = "people"
SOURCE = "https://github.com/EdgeVector/people.git"
FIELDS = ("app_id", "app_version", "sha", "api_version", "lastdb_build", "channel", "source")
DEV_NODE_ACCOUNT = "c31273ae73b0eae74ba336e0559d106d"
DEV_NODE_PUBLISHER_KEY = "xvVDMFJBvn9FwmVR0VvoCUK+Hsdqk0MrM2mxfbi+A50="


def build_home(programs, home, seed):
    """A fresh home: the standing DEV node's from its seed, or a new offline identity."""
    if seed:
        built = programs.command(None, [
            "admin", "backup", "recover-credentials-home", "--into", str(home), "--env", "dev",
            "--expected-user-hash", DEV_NODE_ACCOUNT, "--identity-seed-stdin", "--json",
        ], input_bytes=seed, timeout=60)
        require(built.get("ok") is True and built.get("environment") == "dev", "publish_dev_node_home")
    else:
        built = programs.command(None, [
            "admin", "backup", "init", "--into", str(home), "--recovery-phrase-out",
            str(home / "recovery-phrase.txt"), "--json",
        ], timeout=20)
    return built["account_id"]


def listed_by_dev_node(programs, home, payload):
    """Use the CLI's signed catalog verification, including versioned listings."""
    entry = programs.command(home, ["app", "list", APP_ID, "--env", "dev", "--channel", "next",
                                    "--catalog-entry", "--json"], timeout=60)
    return (all(entry.get(name) == payload.get(name) for name in FIELDS)
            and entry.get("status") == "listed"
            and entry.get("dependencies") == payload.get("dependencies")
            and entry.get("publisher_key") == DEV_NODE_PUBLISHER_KEY
            and entry.get("publisher_account") == DEV_NODE_ACCOUNT)


def publish():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    require(not os.environ.get("EXEMEM_DEV_API_KEY"), "publish_dev_account_key_set")
    seed = b""
    if args.publish:
        seed = sys.stdin.buffer.read(129)
        require(bool(seed.strip()), "publish_dev_node_seed_missing")
    origin = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=ROOT, text=True).strip()
    require(origin == SOURCE, "publish_dev_origin")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()

    programs = Programs(args.bin_dir.resolve(strict=True), args.version, dict(os.environ))
    lastdb_program = str(programs.directory / "lastdb")
    # A Unix socket path is short. Keep the home directly under /tmp.
    with tempfile.TemporaryDirectory(prefix="ldbs-", dir="/tmp") as temporary:
        root = Path(temporary).resolve()
        # The parent of a home built from a seed is empty and owner-only.
        home = root / "node" / "home"
        home.parent.mkdir(mode=0o700)
        account = build_home(programs, home, seed)
        # The standing node's home holds its DEV credentials: the publish uses them.
        node = OwnedNode(home, programs, account=account, keep_saved_credentials=args.publish)
        declaration = root / "declaration.json"
        command = [lastdb_program, "--data-dir", str(home), "app", "publish", "--env", "dev",
                   "--channel", "next", "--manifest", str(ROOT / "lastdb-app.json")]
        with running(node):
            lastdb = LastDB(home, programs.directory / "lastdb")
            app = PeopleApp(lastdb, parse_grant_length(DEFAULT_GRANT_LENGTH))
            app.home()
            app.sharing.pending_edit("registry-preflight")
            subprocess.run([*command, "--prepare", str(declaration)], check=True, timeout=60,
                           stdout=subprocess.DEVNULL)
            payload = json.loads(declaration.read_text(encoding="utf-8"))
            require(payload["sha"] == head and payload["app_id"] == APP_ID and payload["source"] == SOURCE
                    and payload["channel"] == "next" and payload["lastdb_build"] == args.version,
                    "publish_dev_exact_source")
            result = {"declaration": {name: payload.get(name) for name in FIELDS}, "published": False}
            if args.publish:
                done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
                if done.returncode != 0:
                    # The command's last line names the refusal. It holds no key.
                    reason = (done.stderr.decode("utf-8", "replace").strip().splitlines() or ["no output"])[-1]
                    print(json.dumps({**result, "refused": reason[:300]}), flush=True)
                    raise OperationError("publish_dev_refused")
                require(listed_by_dev_node(programs, home, payload), "publish_dev_listing_not_by_dev_node")
                result["published"] = True
                result["publisher_key"] = DEV_NODE_PUBLISHER_KEY
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    try:
        publish()
    except OperationError as error:
        print(json.dumps(failure(error)), flush=True)
        raise SystemExit(1) from None

#!/usr/bin/env bash
# The live check of the web library: an owner and three other people, each with a LastDB node
# of their own in Chrome, share a database through one link. It starts a relay of its own and
# deletes it at the end. It needs LastDB, Node and Chrome: scripts/sync-check.sh
set -euo pipefail
cd "$(dirname "$0")/sync-check"
npm ci --silent --no-audit --no-fund
work="$(mktemp -d)"
trap 'lastdb dev down --delete >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
lastdb dev up --json >"$work/up.json"
node check.mjs "$(jq -r '.relay.url' "$work/up.json")" "${ROUNDS:-1}" "${AT_ONCE:-1}"

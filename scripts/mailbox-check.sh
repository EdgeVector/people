#!/usr/bin/env bash
# Two people in Chrome join and play, with mailbox reads counted. Local relay, synthetic data.
# This is a faithful local harness: People's web check does not talk to LastDB Cloud DEV.
# Idle waits are shortened. CI does not run this. REAL_IDLE=1 also waits a real 5 minutes.
# scripts/mailbox-check.sh
set -euo pipefail
cd "$(dirname "$0")/.."
repo="$PWD"
(cd scripts/sync-check && npm ci --silent --no-audit --no-fund)
work="$(mktemp -d)"
trap 'lastdb dev down --delete >/dev/null 2>&1 || true; rm -rf "$work"' EXIT
cd "$work"
lastdb dev up --json >up.json
node "$repo/scripts/mailbox-check/proof.mjs" "$(jq -r '.relay.url' up.json)"

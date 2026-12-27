#!/usr/bin/env bash
# The live check of the Swift library: an owner and three other people, each with a LastDB node
# of their own, share a database through one link. It starts a relay of its own and deletes it
# at the end. Then an app and a web page share with each other. Run it on a Mac with LastDB,
# Xcode, Node and Chrome: scripts/swift-sync-check.sh
set -euo pipefail
cd "$(dirname "$0")/.."
repo="$PWD"
work="$(mktemp -d)"
trap '(cd "$work" && lastdb dev down --delete >/dev/null 2>&1) || true; rm -rf "$work"' EXIT
swift build --package-path swift/SyncCheck
program="$(swift build --package-path swift/SyncCheck --show-bin-path)/SyncCheck"
# The iPhone side has to build too; the check itself runs the same code on the Mac.
[[ -n "${SKIP_IOS:-}" ]] || xcodebuild build -scheme LastDBPeople -destination 'generic/platform=iOS Simulator' \
  -derivedDataPath "$work/ios" -quiet
cd "$work"
lastdb dev up --json >up.json
relay="$(jq -r '.relay.url' up.json)"
for round in $(seq 1 "${ROUNDS:-1}"); do
  mkdir -p "$work/$round"
  "$program" "$relay" "$work/$round"
done
(cd "$repo/scripts/sync-check" && npm ci --silent --no-audit --no-fund)
node "$repo/scripts/sync-check/mixed.mjs" "$relay" "$program" "$work/mixed"

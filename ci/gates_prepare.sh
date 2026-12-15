#!/usr/bin/env bash
# Prepare LastDB source helpers for People product gates.
# Expects LASTDB_BIN, LASTDB_REVISION, RUNNER_TEMP from app-lastdb-gates.
set -euo pipefail

test -n "${LASTDB_BIN:-}"
test -n "${LASTDB_REVISION:-}"
[[ "$LASTDB_REVISION" =~ ^[0-9a-f]{40}$ ]]
test -x "$LASTDB_BIN/lastdb"
test -x "$LASTDB_BIN/lastdbd"

source="$RUNNER_TEMP/lastdb-source"
if [ ! -d "$source/.git" ]; then
  env -u GH_TOKEN -u GITHUB_TOKEN git clone --no-checkout --filter=blob:none \
    https://github.com/EdgeVector/lastdb.git "$source"
fi
git -C "$source" checkout --detach "$LASTDB_REVISION"
test "$(git -C "$source" rev-parse HEAD)" = "$LASTDB_REVISION"
test -f "$source/lastdb_node/environments.json"
test -f "$source/reference_relay/Cargo.toml"
printf 'LASTDB_SOURCE=%s\n' "$source" >> "$GITHUB_ENV"

if [ -f "$source/rust-toolchain.toml" ]; then
  (cd "$source" && rustup toolchain install --profile minimal)
fi
(cd "$source" && rustup show active-toolchain)
(cd "$source" && cargo build --locked --release -p reference_relay --bin reference_relay)
cp -f "$source/target/release/reference_relay" "$LASTDB_BIN/reference_relay"
chmod 755 "$LASTDB_BIN/reference_relay"
test -x "$LASTDB_BIN/reference_relay"

cd "$source/lastdb_app_sdk"
npm ci
npm run build
npm pack --ignore-scripts --pack-destination "$RUNNER_TEMP"
mkdir -m 700 -p "$RUNNER_TEMP/lastdb-app-sdk"
tar -xzf "$RUNNER_TEMP"/lastdb-app-sdk-*.tgz -C "$RUNNER_TEMP/lastdb-app-sdk"
test -f "$RUNNER_TEMP/lastdb-app-sdk/package/dist/index.js"
printf 'LASTDB_APP_SDK=%s/lastdb-app-sdk/package\n' "$RUNNER_TEMP" >> "$GITHUB_ENV"
printf 'LASTDB_SOURCE_COMMIT=%s\n' "$LASTDB_REVISION" >> "$GITHUB_ENV"

# People installs as the Rust CLI at dist/people (main since 4.0.x).
bash "$GITHUB_WORKSPACE/scripts/registry-prepare.sh"

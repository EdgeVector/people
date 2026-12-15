#!/usr/bin/env bash
# Build the People command from the exact SDK and dependencies in Cargo.lock.
set -euo pipefail
cd "$(dirname "$0")/.."
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/rust/people-core/target}"
cargo build --manifest-path rust/people-core/Cargo.toml --locked --release --bin people
mkdir -p dist
install -m 755 "$CARGO_TARGET_DIR/release/people" dist/people
version="$(sed -n 's/^  "version": "\([^"]*\)",$/\1/p' lastdb-app.json)"
test "$(dist/people --version)" = "people $version"

#!/usr/bin/env bash
# Run the LastDB Org preset proofs against this People checkout.
set -euo pipefail

test -n "${LASTDB_REVISION:-}"
test -n "${LASTDB_BIN:-}"
[[ "$LASTDB_REVISION" =~ ^[0-9a-f]{40}$ ]]

source="$RUNNER_TEMP/lastdb-source"
if [ ! -d "$source/.git" ]; then
  env -u GH_TOKEN -u GITHUB_TOKEN git clone --no-checkout --filter=blob:none \
    https://github.com/EdgeVector/lastdb.git "$source"
fi
git -C "$source" checkout --detach "$LASTDB_REVISION"
test "$(git -C "$source" rev-parse HEAD)" = "$LASTDB_REVISION"
export LASTDB_SOURCE="$source"

# People installs as the Rust CLI at dist/people (main since 4.0.x).
bash "$GITHUB_WORKSPACE/scripts/registry-prepare.sh"

python3 "$LASTDB_SOURCE/scripts/operations/dev_org_session.py" "$LASTDB_BIN/lastdb" "$GITHUB_WORKSPACE"
{
  echo "## Example apps on the Org preset"
  python3 "$LASTDB_SOURCE/scripts/operations/example_apps_proof.py" \
    --cli "$LASTDB_BIN/lastdb" --people-source "$GITHUB_WORKSPACE"
} | tee -a "$GITHUB_STEP_SUMMARY"

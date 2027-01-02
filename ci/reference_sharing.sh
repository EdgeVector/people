#!/usr/bin/env bash
# Run one of the People product sharing recipes against a reference_relay on
# loopback, built from the source of the LastDB release under test.
#
# The job runs on macOS, which has no network namespace. The recipe gets a
# cleaned environment with no token and no cloud credential, a relay on
# 127.0.0.1, and both relay addresses the nodes read set to that relay.
set -euo pipefail

people_source="$1"
lastdb_source="$2"
operation="$3"

# Keep the opt-out even for released clients that only recognize CI.
env -i PATH="$PATH" HOME="$HOME" GITHUB_ACTIONS=true CI=true LASTDB_TELEMETRY=off \
    GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_REF="$GITHUB_REF" \
    GITHUB_SHA="$GITHUB_SHA" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
    RUNNER_TEMP="$RUNNER_TEMP" LASTDB_SOURCE="$lastdb_source" \
    LASTDB_SOURCE_COMMIT="$LASTDB_SOURCE_COMMIT" LASTDB_BIN="$LASTDB_BIN" \
    LASTDB_VERSION="$LASTDB_VERSION" LASTDB_APP_SDK="${LASTDB_APP_SDK:-}" \
    LASTDB_CHANNEL="${LASTDB_CHANNEL:-}" OPERATION="$operation" \
    bash -s -- "$people_source" <<'LOOPBACK'
set -euo pipefail
people_source="$1"
work="$(mktemp -d "$RUNNER_TEMP/people-reference-relay.XXXXXXXX")"
relay="$LASTDB_BIN/reference_relay"
if [ ! -x "$relay" ]; then
    printf 'reference_relay is missing or not executable: %s\n' "$relay" >&2
    exit 1
fi
"$relay" --listen 127.0.0.1:0 --data-dir "$work/relay-data" > "$work/relay.addr" 2> "$work/relay.log" &
relay_pid=$!
cleanup() {
    rc=$?
    if [ "$rc" -ne 0 ] && [ -s "$work/relay.log" ]; then
        echo "--- reference_relay log tail (last 50 lines) ---" >&2
        tail -n 50 "$work/relay.log" >&2 || true
    fi
    kill "$relay_pid" 2>/dev/null || true
    wait "$relay_pid" 2>/dev/null || true
    rm -rf -- "$work"
    exit "$rc"
}
trap cleanup EXIT
addr=""
for _ in {1..100}; do
    if [ -s "$work/relay.addr" ]; then
        IFS= read -r addr < "$work/relay.addr" || true
        [[ "$addr" =~ ^127\.0\.0\.1:[1-9][0-9]{0,4}$ ]] && break
    fi
    kill -0 "$relay_pid"
    sleep 0.1
done
if [[ ! "$addr" =~ ^127\.0\.0\.1:[1-9][0-9]{0,4}$ ]]; then
    echo "reference_relay did not print a valid loopback listen address" >&2
    exit 1
fi
export RELAY_URL="http://$addr" LASTDB_RELAY_URL="http://$addr"
export LASTDB_ENV=dev LASTDB_TELEMETRY=off LASTDB_DEV_LOCAL_RELAY=1
# Verify the actual CLI policy in the same environment as the sharing recipe.
"$LASTDB_BIN/lastdb" --data-dir "$work" telemetry status --json | python3 -c '
import json, sys
usage = json.load(sys.stdin)["usage"]
if usage["enabled"] is not False or usage["install_id"] is not None:
    sys.exit("Refusing to count disposable sharing nodes in usage telemetry")
print("Anonymous usage disabled for sharing nodes:", usage["source"])
'

export PYTHONPATH="$people_source/ci/lib" PYTHONPYCACHEPREFIX="$work/pycache"

case "$OPERATION" in
    people-share) recipe=people_share; export SHARE_PART=albums ;;
    people-share-roles) recipe=people_share; export SHARE_PART=roles ;;
    people-circles) recipe=people_circles ;;
    people-link) recipe=people_link ;;
    people-direct) recipe=people_direct ;;
    people-org) recipe=people_org ;;
    people-org-lifecycle) recipe=people_org_lifecycle; export LIFECYCLE_PART=renewal ;;
    people-org-restore) recipe=people_org_lifecycle; export LIFECYCLE_PART=restore ;;
    *) echo "unsupported reference-relay mode: $OPERATION" >&2; exit 2 ;;
esac
printf 'People %s on a loopback reference_relay, LastDB %s `%s`\n' \
    "$OPERATION" "${LASTDB_CHANNEL:-release}" "$LASTDB_VERSION" >> "$GITHUB_STEP_SUMMARY"
python3 "$people_source/ci/$recipe.py" --reference-relay --bin-dir "$LASTDB_BIN" --version "$LASTDB_VERSION"
LOOPBACK

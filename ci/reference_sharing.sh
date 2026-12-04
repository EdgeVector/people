#!/usr/bin/env bash
# Run one of the People product sharing recipes against the build's own
# reference_relay, with the job network namespace limited to loopback.
set -euo pipefail

people_source="$1"
lastdb_source="$2"
operation="$3"

sudo unshare --net -- bash -euc '
    ip link set lo up
    exec runuser -u "$SUDO_USER" -- "$@"
' bash env -i PATH="$PATH" HOME="$HOME" GITHUB_ACTIONS=true \
    GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_REF="$GITHUB_REF" \
    GITHUB_SHA="$GITHUB_SHA" GITHUB_RUN_ID="$GITHUB_RUN_ID" \
    GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" GITHUB_STEP_SUMMARY="$GITHUB_STEP_SUMMARY" \
    RUNNER_TEMP="$RUNNER_TEMP" LASTDB_SOURCE="$lastdb_source" \
    LASTDB_SOURCE_COMMIT="$LASTDB_SOURCE_COMMIT" LASTDB_BIN="$LASTDB_BIN" \
    LASTDB_VERSION="$LASTDB_VERSION" LASTDB_APP_SDK="${LASTDB_APP_SDK:-}" \
    OPERATION="$operation" \
    bash -s -- "$people_source" <<'LOOPBACK'
set -euo pipefail
people_source="$1"
work="$(mktemp -d "$RUNNER_TEMP/people-reference-relay.XXXXXXXX")"
relay="$LASTDB_BIN/reference_relay"
if [ ! -x "$relay" ]; then
    printf 'reference_relay is missing or not executable: %s\n' "$relay" >&2
    exit 1
fi
"$relay" --listen 127.0.0.1:0 --data-dir "$work/relay-data" > "$work/relay.addr" &
relay_pid=$!
cleanup() {
    kill "$relay_pid" 2>/dev/null || true
    wait "$relay_pid" 2>/dev/null || true
    rm -rf -- "$work"
}
trap cleanup EXIT
for _ in {1..100}; do
    [[ -s "$work/relay.addr" ]] && break
    kill -0 "$relay_pid"
    sleep 0.1
done
read -r addr < "$work/relay.addr"
[[ "$addr" =~ ^127\.0\.0\.1:[1-9][0-9]{0,4}$ ]]
export RELAY_URL="http://$addr" LASTDB_RELAY_URL="http://$addr"
export PYTHONPATH="$people_source/ci/lib" PYTHONPYCACHEPREFIX="$work/pycache"
unset GH_TOKEN GITHUB_TOKEN AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN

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
printf 'People %s on reference_relay (loopback only)\n' "$OPERATION" >> "$GITHUB_STEP_SUMMARY"
python3 "$people_source/ci/$recipe.py" --reference-relay --bin-dir "$LASTDB_BIN" --version "$LASTDB_VERSION"
LOOPBACK

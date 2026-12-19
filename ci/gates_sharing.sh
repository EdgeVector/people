#!/usr/bin/env bash
# Run People sharing modes on the prepared LastDB channel.
# Args: JSON array of mode names (from recipe-syntax). Empty / omitted runs all loopback modes.
set -euo pipefail

modes_json="${1:-}"
if [ -z "$modes_json" ] || [ "$modes_json" = null ]; then
  modes_json='["people-share","people-share-roles","people-circles","people-link","people-direct","people-org","people-org-lifecycle","people-org-restore"]'
fi

test -n "${LASTDB_SOURCE:-}"
test -n "${LASTDB_BIN:-}"
test -x "$LASTDB_BIN/reference_relay"

# Validate the entire selection before starting any relay. A failed decoder
# in a process substitution would otherwise look like an empty list.
modes=$(python3 - "$modes_json" <<'PY'
import json
import sys

selected = json.loads(sys.argv[1])
allowed = {
    "dev-org", "people-share", "people-share-roles", "people-circles", "people-link",
    "people-direct", "people-org", "people-org-lifecycle", "people-org-restore",
}
if not isinstance(selected, list) or not selected:
    sys.exit("Expected a nonempty list of sharing modes")
if any(not isinstance(mode, str) or mode not in allowed for mode in selected):
    sys.exit("Unknown sharing mode")
if len(selected) != len(set(selected)):
    sys.exit("Duplicate sharing mode")
for mode in selected:
    if mode != "dev-org":  # The preset has its own job.
        print(mode)
PY
)

if grep -Fxq people-circles <<< "$modes"; then
  # Prefer the job's setup-python interpreter; fall back for a Homebrew python3.
  python3 -m pip install --quiet --break-system-packages cryptography==41.0.7
fi

run_mode() {
  local mode=$1 result=0 started=$SECONDS
  echo "::group::$mode"
  if ! bash ci/reference_sharing.sh "$GITHUB_WORKSPACE" "$LASTDB_SOURCE" "$mode"; then
    echo "::error title=$mode::sharing mode failed on LastDB ${LASTDB_CHANNEL:-}"
    result=1
  fi
  echo "$mode finished in $((SECONDS - started))s (status $result)"
  echo "::endgroup::"
  return "$result"
}

# Overlap the long grant-expiry waits with the other recipes. Each invocation
# owns its relay and homes. Buffer only the roles log and summary so GitHub
# never interleaves two groups or two writers to the same summary.
roles_pid=
if [[ "$modes" == *$'\n'* ]] && grep -Fxq people-share-roles <<< "$modes"; then
  roles_dir=$(mktemp -d "$RUNNER_TEMP/people-roles.XXXXXXXX")
  : > "$roles_dir/summary"
  echo "Starting people-share-roles alongside the other sharing modes"
  GITHUB_STEP_SUMMARY="$roles_dir/summary" run_mode people-share-roles \
    > "$roles_dir/log" 2> "$roles_dir/errors" &
  roles_pid=$!
fi

failed=0
while IFS= read -r mode; do
  [[ -n "$mode" ]] || continue
  if [[ -n "$roles_pid" && "$mode" == people-share-roles ]]; then
    continue
  fi
  run_mode "$mode" || failed=1
done <<< "$modes"

if [[ -n "$roles_pid" ]]; then
  wait "$roles_pid" || failed=1
  cat "$roles_dir/log"
  cat "$roles_dir/errors" >&2
  cat "$roles_dir/summary" >> "$GITHUB_STEP_SUMMARY"
  rm "$roles_dir/log" "$roles_dir/errors" "$roles_dir/summary"
  rmdir "$roles_dir"
fi

exit "$failed"

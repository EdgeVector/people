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

if echo "$modes_json" | grep -q 'people-circles'; then
  # Prefer the job's setup-python interpreter; fall back for a Homebrew python3.
  python3 -m pip install --quiet --break-system-packages cryptography==41.0.7
fi

failed=0
while IFS= read -r mode; do
  [ -n "$mode" ] || continue
  case "$mode" in
    people-share|people-share-roles|people-circles|people-link|people-direct|people-org|people-org-lifecycle|people-org-restore) ;;
    dev-org) continue ;;
    *) echo "unknown sharing mode: $mode" >&2; exit 2 ;;
  esac
  echo "::group::$mode"
  if ! bash ci/reference_sharing.sh "$GITHUB_WORKSPACE" "$LASTDB_SOURCE" "$mode"; then
    echo "::error title=$mode::sharing mode failed on LastDB ${LASTDB_CHANNEL:-}"
    failed=1
  fi
  echo "::endgroup::"
done < <(python3 -c 'import json,sys; print("\n".join(json.loads(sys.argv[1])))' "$modes_json")

exit "$failed"

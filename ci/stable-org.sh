#!/usr/bin/env bash
# Run the public three-role walkthrough with the signed People installation.
set -euo pipefail
[[ "$LASTDB_REVISION" =~ ^[a-f0-9]{40}$ ]]
work="$(mktemp -d "$RUNNER_TEMP/notes.XXXXXX")"
cp ci/shared-notes.mjs "$work/"
cd "$work"
sdk="$(gh api "repos/EdgeVector/lastdb/contents/lastdb_app_sdk/package.json?ref=$LASTDB_REVISION" \
    -H 'Accept: application/vnd.github.raw+json' |
    jq -er 'select(.name == "@lastdb/app-sdk") | .version | select(test("^[0-9]+[.][0-9]+[.][0-9]+$"))')"
asset="lastdb-app-sdk-$sdk.tgz"
sha="$(gh api "repos/EdgeVector/lastdb/releases/tags/sdk-v$sdk" |
    jq -er --arg name "$asset" '.assets[] | select(.name == $name)
        | .digest | select(test("^sha256:[a-f0-9]{64}$")) | ltrimstr("sha256:")')"
gh release download "sdk-v$sdk" -R EdgeVector/lastdb -p "$asset"
unset GH_TOKEN
printf '%s  %s\n' "$sha" "$asset" | shasum -a 256 -c -
npm init -y >/dev/null
npm install --ignore-scripts --no-fund --no-audit "./$asset"
node shared-notes.mjs
echo "Installed People and SDK $sdk verified reader refusal, an offline-owner write and recovery." >> "$GITHUB_STEP_SUMMARY"

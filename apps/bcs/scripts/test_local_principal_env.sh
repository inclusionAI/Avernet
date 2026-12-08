#!/usr/bin/env bash
set -euo pipefail
helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/local_principal_env.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
resolve() {
  env -i PATH="$PATH" "$@" bash -c '
    source "$1" || exit $?
    bcs_resolve_local_principal_env || exit $?
    printf "%s|%s\n" "$AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE" "$BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY"
  ' _ "$helper"
}
default='avernet-dev-signing-key-NOT-FOR-PROD'
[ "$(resolve)" = "$default|$default" ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=old-only)" = 'old-only|old-only' ]
[ "$(resolve BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=new-only)" = 'new-only|new-only' ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=same BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=same)" = 'same|same' ]
[ "$(resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE= BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=)" = "$default|$default" ]
if resolve AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=left-test-value BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY=right-test-value >"$tmp/out" 2>"$tmp/err"; then
  echo 'mismatched keys unexpectedly accepted' >&2
  exit 1
fi
[ ! -s "$tmp/out" ]
grep -F 'local Principal signing keys must match' "$tmp/err" >/dev/null
if grep -E 'left-test-value|right-test-value' "$tmp/err"; then exit 1; fi
printf 'local Principal environment tests: PASS\n'

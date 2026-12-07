#!/usr/bin/env bash
set -euo pipefail
# Only required-features companion binaries; never replace the production bcs.
bcs_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
features=test-utils
case "${1:-all}" in
  caller) bins=(--bin bcs-caller-e2e --bin bcs-a2a-grpc-peer) ;;
  oauth) bins=(--bin bcs-oauth-e2e) ;;
  worker) features=worker-runtime-e2e; bins=(--bin bcs-worker-e2e) ;;
  all) bins=(--bin bcs-caller-e2e --bin bcs-oauth-e2e --bin bcs-a2a-grpc-peer) ;;
  *) echo "expected caller, oauth, worker or all" >&2; exit 2 ;;
esac
cd "$bcs_dir"
mkdir -p target/tmp target/cov-e2e/llvm-cov-target
export RUSTFLAGS="-Cinstrument-coverage -Clink-dead-code"
export CARGO_INCREMENTAL=0
export CARGO_PROFILE_DEV_DEBUG=line-tables-only
export CARGO_TARGET_DIR="$bcs_dir/target/cov-e2e/llvm-cov-target"
export LLVM_PROFILE_FILE="$bcs_dir/target/tmp/companion-build-%m-%p.profraw"
cargo build -p bcs --features "$features" "${bins[@]}"

# The Python launcher stories replay the checked-in snapshot as if it were real
# `bcs-caller-e2e --print-config` output, so a config drift would otherwise
# surface only as a confusing story failure. Prove the fixture still matches the
# binary this build just produced. Gated on the fixture path so the synthetic
# companion-harness test (which copies this script into a temp repo) skips it.
fixture="$bcs_dir/scripts/e2e-test/fixtures/print-config-default.json"
if printf '%s\n' "${bins[@]}" | grep -qx -- 'bcs-caller-e2e' && [[ -f "$fixture" ]]; then
  caller_bin="$CARGO_TARGET_DIR/debug/bcs-caller-e2e"
  [[ -x "$caller_bin" ]] || { echo "FAIL: expected caller companion at $caller_bin" >&2; exit 1; }
  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT
  "$caller_bin" --print-config | python3 -m json.tool --indent 2 > "$work/actual.json"
  python3 -m json.tool --indent 2 "$fixture" > "$work/expected.json"
  if ! diff -u "$work/expected.json" "$work/actual.json"; then
    echo "FAIL: $fixture drifted from bcs-caller-e2e --print-config; regenerate the fixture (never hand-edit it)." >&2
    exit 1
  fi
fi

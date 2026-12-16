#!/usr/bin/env bash
set -euo pipefail

# Router contract coverage for the Session chat error mapping
# (POST /sessions/{sid}/chat).
#
# The variants classified by the route are defensive: in the live composition
# a failed per-target delivery is captured in `delivery_results` and the request
# still answers 200, so the shared Singlebox stack has no HTTP request that can
# manufacture these `MessageFlowService` Err variants. The route's own branch
# table is still covered by the bcs-http `suite_sessions` contract tests, which
# drive the real axum router. This companion runs exactly those tests with the
# same LLVM instrumentation as the coverage server and writes its runtime
# profile next to the server profile, so the Singlebox changed-line report sees
# every mapping arm (BotNotFound/BotNotConnected/BotHidden/DeliveryNotSent/
# ProviderNotFound/ProviderNotReadyForDownlink/MessageLimitReached/Conflict and
# the 5xx caller_id log path).
#
# This complements - it does not replace - the HTTP stories: it exists only for
# error branches the live stack structurally cannot produce.

bcs_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cov_runtime="$bcs_dir/target/cov-e2e/llvm-cov-target"
mkdir -p "$cov_runtime" "$bcs_dir/target/tmp"
log="$bcs_dir/target/cov-e2e/session_chat_error_mapping.log"
report="$bcs_dir/target/cov-e2e/session_chat_error_mapping.json"
printf '%s\n' '{"status":"failed","passed":0}' > "$report"
rm -f "$log"

# Match the instrumented server build (singlebox/modules/bcs_coverage.sh) so a
# profile from the test binary maps onto the same source lines. Keep every
# variable inside the subshell: the surrounding coverage runner must inherit
# neither this build's RUSTFLAGS nor its profile path.
status=0
(
  cd "$bcs_dir"
  CARGO_TARGET_DIR="$cov_runtime" \
  CARGO_INCREMENTAL=0 \
  CARGO_PROFILE_DEV_DEBUG=line-tables-only \
  RUSTFLAGS="-Cinstrument-coverage -Clink-dead-code" \
  LLVM_PROFILE_FILE="$bcs_dir/target/tmp/session-chat-build-%m-%p.profraw" \
  BCS_SESSION_CHAT_PROFILE="$cov_runtime/session-chat-%m-%p.profraw" \
  cargo test --locked -p bcs-http --test suite_sessions session_chat \
    --config 'target."cfg(all())".runner = ["bash", "-c", "exec env LLVM_PROFILE_FILE=\"$BCS_SESSION_CHAT_PROFILE\" \"$@\"", "session-chat-contract"]'
) > "$log" 2>&1 || status=$?

passed="$(grep -o 'test result: ok\. [0-9]* passed' "$log" | awk '{print $4}' | tail -1 || true)"
passed="${passed:-0}"
if [[ "$status" -eq 0 && "$passed" -ge 14 ]]; then
  printf '{"status":"passed","passed":%s}\n' "$passed" > "$report"
  echo "OK: session chat error-mapping contract coverage: $passed tests passed"
else
  printf '{"status":"failed","passed":%s}\n' "$passed" > "$report"
  echo "FAIL: session chat error-mapping contract coverage failed (exit=$status, passed=$passed)" >&2
  tail -n 120 "$log" >&2 || true
  [[ "$status" -ne 0 ]] && exit "$status"
  exit 1
fi

#!/usr/bin/env bash
set -euo pipefail

# BCS e2e line-coverage orchestration script (bcs-only, ported and trimmed
# from ocb).
# Flow: singlebox --with-bcs-coverage start bcs_bots -> e2e.sh -> SIGTERM bcs
#       (flush profraw) -> singlebox stop bcs_bots -> cargo llvm-cov report
#       --cobertura / text / --summary-only --json -> e2e_cov_gate.py.
#
# Gate semantics:
#   - e2e is always a 100% gate (no switch): any e2e failure makes the script
#     exit with the non-zero e2e exit code.
#   - Line and method coverage thresholds default to 0 (collect + report only).
#     Pass --bcs-line-min / --bcs-method-min to gate them independently.
#     --bcs-min remains as a compatibility shortcut that sets both thresholds.
#     Region coverage is reported but NOT gated. Emits GitHub
#     ::notice::/::error:: annotations (local: OK/FAIL) for each metric.
#   - Adapter HTTP endpoint coverage is always gated at 100%.
#   - bcs-cli leaf-command coverage is always gated at 100%.
#   - The gates are independent and can fail the run: e2e failure takes
#     precedence, followed by endpoint/CLI coverage, then line/method coverage.
#
# Usage:
#   bash apps/bcs/scripts/e2e_coverage.sh              # full flow
#   bash apps/bcs/scripts/e2e_coverage.sh --skip-start # instrumented bcs already running; run e2e + stop + aggregate only
#   bash apps/bcs/scripts/e2e_coverage.sh --no-stop    # do not stop bcs after running (debug; no aggregation)
#   bash apps/bcs/scripts/e2e_coverage.sh --bcs-line-min 60 --bcs-method-min 56
#                                                    # gate line >=60%, method >=56%
#   bash apps/bcs/scripts/e2e_coverage.sh --force-rebuild # force-rebuild instrumented bcs (ignore cache)
#   bash apps/bcs/scripts/e2e_coverage.sh --changed-base-ref origin/dev [--changed-line-min 65]
#                                                    # changed-line coverage (gated when min > 0)
#
# Split flow (parent must join independent companions before aggregation):
#   --skip-start --shared-tests-only  # stories only; no shutdown/cleanup
#   --skip-start --aggregate-only     # stop + report existing evidence only
# Coverage scope: bcs server (crate bcs) only; excludes the 5 bots / Python.

repo_root="$(git rev-parse --show-toplevel)"
bcs_dir="$repo_root/apps/bcs"
cov_dir="$bcs_dir/target/cov-e2e"
out_xml="$cov_dir/cobertura.xml"
report_file="$cov_dir/coverage.txt"
# Outside CARGO_TARGET_DIR so recursive profile discovery cannot merge it again.
profraw_quarantine="$cov_dir.profraw-merged-quarantine"
bcs_timing() {
  echo "[bcs-timing] $1=$((SECONDS - $2))s"
}
bcs_port="${BCS_PORT:-21000}"
bcsfuse_port="${BCSFUSE_PORT:-8765}"
compat_min="${BCS_E2E_COVERAGE_MIN:-0}"
line_min="${BCS_E2E_LINE_MIN:-$compat_min}"
method_min="${BCS_E2E_METHOD_MIN:-$compat_min}"
# Base ref for E2E changed-line coverage; empty skips it.
changed_base_ref="${BCS_E2E_CHANGED_BASE_REF:-}"
# Changed-line coverage must be > this % once the change has at least
# changed_line_min_lines instrumentable lines in scope; 0 = report only.
changed_line_min="${BCS_E2E_CHANGED_LINE_MIN:-0}"
changed_line_min_lines="${BCS_E2E_CHANGED_LINE_MIN_LINES:-20}"
# The coverage runner is a local test launcher, so explicitly provide the same
# non-production Principal key to both the BCS child and the E2E client. The
# shared resolver keeps both aliases identical and rejects a conflicting pair.
source "$bcs_dir/scripts/local_principal_env.sh" || exit $?
bcs_resolve_local_principal_env || exit $?
source "$bcs_dir/scripts/e2e-test/mock_services.sh"

skip_start=0
no_stop=0
force_rebuild=0
shared_tests_only=0
aggregate_only=0
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --skip-start)   skip_start=1; shift ;;
    --shared-tests-only) shared_tests_only=1; shift ;;
    --aggregate-only) aggregate_only=1; shift ;;
    --no-stop)      no_stop=1;    shift ;;
    --bcs-min)
      if [[ "$#" -lt 2 ]]; then
        echo "Error: --bcs-min requires a value" >&2
        exit 2
      fi
      line_min="$2"; method_min="$2"; shift 2 ;;
    --bcs-line-min)
      if [[ "$#" -lt 2 ]]; then
        echo "Error: --bcs-line-min requires a value" >&2
        exit 2
      fi
      line_min="$2"; shift 2 ;;
    --bcs-method-min)
      if [[ "$#" -lt 2 ]]; then
        echo "Error: --bcs-method-min requires a value" >&2
        exit 2
      fi
      method_min="$2"; shift 2 ;;
    --changed-base-ref)
      if [[ "$#" -lt 2 ]]; then
        echo "Error: --changed-base-ref requires a value" >&2
        exit 2
      fi
      changed_base_ref="$2"; shift 2 ;;
    --changed-line-min)
      if [[ "$#" -lt 2 ]]; then
        echo "Error: --changed-line-min requires a value" >&2
        exit 2
      fi
      changed_line_min="$2"; shift 2 ;;
    --force-rebuild) force_rebuild=1; shift ;;
    -h|--help)      sed -n '2,32p' "$0"; exit 0 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

# Split phases are internal orchestration building blocks. The parent owns the
# companion results and must join every producer before requesting aggregation.
if (( shared_tests_only || aggregate_only )); then
  if (( !skip_start || no_stop || (shared_tests_only && aggregate_only) )); then
    echo "split phases require --skip-start and cannot combine with --no-stop or each other" >&2
    exit 2
  fi
fi

# With --force-rebuild, rebuild the instrumented bcs even when a cached binary
# exists. The pre-push gate uses this so an up-to-date binary reflecting the
# pushed source is exercised; cargo build is incremental so a no-op rebuild
# only re-links.
if [[ "$force_rebuild" -eq 1 ]]; then
  export BCS_COVERAGE_FORCE_REBUILD=1
fi

# Trap fallback: SIGTERM bcs on early exit (set -e, etc.) so profraw flushes as
# best it can. Install only when --no-stop is not set (avoid the contradiction
# of --no-stop still killing bcs).
cleanup_bcs() {
  local pids
  pids=$(lsof -tiTCP:"$bcs_port" -sTCP:LISTEN 2>/dev/null || true)
  [[ -n "$pids" ]] && echo "$pids" | xargs kill -TERM 2>/dev/null || true
}
cleanup_e2e() {
  cleanup_bcs
  bcs_e2e_mock_stop
  rm -rf "$profraw_quarantine"
}
if [[ "$no_stop" -eq 0 && "$shared_tests_only" -eq 0 ]]; then
  trap cleanup_e2e EXIT
  trap 'exit 143' TERM
  trap 'exit 130' INT
fi

# The 5 bot ports, matching the BOT1..BOT5_PORT defaults in scripts/modules/bcs.sh,
# plus the bcsfuse port (8765) now that the e2e suite exercises the BCS -> bcsfuse
# fuse delegation path.
bot_ports=(30001 30011 30021 30031 30041)

# Preflight reclamation: the coverage bcs must be the instrumented build, and
# bots_start hard-errors if any of 30001-30041 are occupied. So before launch,
# if 21000 (bcs), 8765 (bcsfuse) or any bot port is already in use (leftover from
# a prior run / a bcs_bots started elsewhere / full stack / non-singlebox
# processes), kill the occupying processes with a warning, then start the
# instrumented stack. Do NOT call `singlebox stop` here (it would also tear down
# the frontend, which e2e does not need).
# Skipped under --skip-start (caller takes responsibility for the instrumented bcs).
preflight_reclaim_ports() {
  local busy=() p
  lsof -tiTCP:"$bcs_port" -sTCP:LISTEN >/dev/null 2>&1 && busy+=("$bcs_port")
  lsof -tiTCP:"$bcsfuse_port" -sTCP:LISTEN >/dev/null 2>&1 && busy+=("$bcsfuse_port")
  for p in "${bot_ports[@]}"; do
    lsof -tiTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1 && busy+=("$p")
  done
  [ ${#busy[@]} -eq 0 ] && return 0

  echo "WARN: ports busy (${busy[*]}); killing existing bcs/openclaw processes" >&2
  local port pids
  # SIGTERM first (openclaw exits cleanly, avoiding profile residue); SIGKILL
  # anything still holding a port after 2s.
  for port in "${busy[@]}"; do
    pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
    [ -n "$pids" ] && echo "$pids" | xargs kill 2>/dev/null || true
  done
  sleep 2
  for port in "${busy[@]}"; do
    pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
    [ -n "$pids" ] && echo "$pids" | xargs kill -9 2>/dev/null || true
  done
  sleep 1
}

# 1. Start the instrumented service + bcsfuse + 5 bots (unless --skip-start).
#    Singlebox isolates bot profiles under <checkout>/.standalone-openclaw by
#    default; --standalone remains an explicit compatibility alias for that
#    same layout. e2e.sh needs the 5 demo bots onboarded first
#    (UUIDs resolved by name), so start bcs_bots not just bcs; otherwise
#    GET /bots is empty and every resolution fails. bcs_bots = bcs + bots,
#    no frontend (e2e needs none).
if [[ "$skip_start" -eq 0 ]]; then
  preflight_reclaim_ports
  bcs_e2e_mock_start "$cov_dir/mock-services"
  # Export LLVM_PROFILE_FILE BEFORE singlebox starts the instrumented bcs server
  # (and bcs-cli). prepare_bcs_coverage_bin sets it too, but only inside
  # singlebox's process; the bcs server it launches inherits this one. Without
  # it the instrumented server falls back to the profiler default
  # `default_<hash>_<pid>.profraw` in its own CWD — the repo root, where
  # singlebox is invoked from — leaking profraw there (outside target/, not
  # covered by apps/bcs/.gitignore). Pointing it at cov-e2e/llvm-cov-target
  # keeps runtime profraw next to the objects cargo llvm-cov report merges.
  cov_runtime_dir="$bcs_dir/target/cov-e2e/llvm-cov-target"
  export LLVM_PROFILE_FILE="$cov_runtime_dir/bcs-%m-%p.profraw"
  # Enable BCS_DEBUG so bcs's debug_middleware logs every request as
  # `[→BCS] METHOD PATH` to bcs.log (singlebox redirects bcs stderr there). The
  # endpoint-coverage report below diffs those hits against the tracked
  # registered endpoint set. Exported here so the bcs server singlebox launches
  # inherits it (bcs-cli spawns under e2e.sh inherit it too, but their requests
  # still hit the running bcs server and are logged server-side — what we want).
  export BCS_DEBUG=true
  # Match start_bcs_binary: BCS_LOG = ${LOG_DIR}/bcs.log where
  # LOG_DIR=${DEP_DIR}/logs and DEP_DIR=<repo>/singlebox/.dependencies (DEP_DIR is
  # resolved relative to singlebox's own SCRIPT_DIR = <repo>/singlebox, NOT the
  # repo root). singlebox redirects bcs's stderr to it; debug_middleware writes
  # there with BCS_DEBUG=true above. The file is truncated right before e2e runs
  # below so the endpoint report counts only the e2e suite's hits, not singlebox's
  # bot-onboarding setup requests nor a stale log from a prior run.
  bcs_log="$repo_root/singlebox/.dependencies/logs/bcs.log"
  # Use bcsfuse dev mode (SQLite) so e2e does not need an external MySQL.
  export BCSFUSE_PROVIDER_MODE=dev
  "$repo_root/singlebox/singlebox.sh" --standalone --with-bcs-coverage start bcsfuse bcs_bots
elif [[ "$aggregate_only" -eq 0 && -n "${BCS_E2E_MOCK_BASE_URL:-}" ]]; then
  bcs_e2e_mock_start "$cov_dir/mock-services"
fi

# Re-export the instrumented binary paths for the e2e.sh child process.
# prepare_bcs_coverage_bin (inside singlebox.sh) exports BCS_BIN / BCS_CLI_BIN,
# but singlebox.sh runs as a child process, so its exports die when it exits —
# e2e.sh (invoked below as another child) never sees them. Without this re-export
# bcs_cli falls back to `cargo run -p bcs-cli`, which fails ("could not find
# Cargo.toml" from the repo root) and breaks every cli case + the cli-driven
# group setups. Locally this is masked because src/bcs/target/debug/bcs-cli
# exists from a prior non-instrumented build; CI has only the instrumented target.
# LLVM_PROFILE_FILE (set above) persists across both children since it is re-set
# here too — belt-and-suspenders for bcs-cli spawns under e2e.sh.
cov_cli_bin="$bcs_dir/target/cov-e2e/llvm-cov-target/debug/bcs-cli"
if [[ -x "$cov_cli_bin" ]]; then
  export BCS_CLI_BIN="$cov_cli_bin"
  export BCS_BIN="$bcs_dir/target/cov-e2e/llvm-cov-target/debug/bcs"
  export LLVM_PROFILE_FILE="$bcs_dir/target/cov-e2e/llvm-cov-target/bcs-%m-%p.profraw"
else
  echo "WARN: instrumented bcs-cli not found at $cov_cli_bin; e2e cli cases will use the src/bcs/target/debug fallback or cargo run." >&2
fi

# 2. Run e2e (curl hits :21000, exercising the instrumented bcs; profraw is
#    appended continuously). Do not let e2e failure abort aggregation: the
#    coverage report is produced even on failure (a failing run is still useful
#    to see what was covered).
e2e_status=0
cov_gate_status=0
endpoint_gate_status=0
cli_gate_status=0
# Baseline the BCS_DEBUG hit log so the endpoint-coverage report (run at
# aggregation time) counts only this e2e suite's requests, not singlebox's
# bot-onboarding setup nor a prior run's stale log. bcs appends to bcs_log, so
# truncating here is safe (it is already running; it keeps its file offset and
# the next line lands at the new EOF). Skipped under --skip-start only if the
# caller also set BCS_LOG to point elsewhere — otherwise reuse the default.
bcs_log="${bcs_log:-${BCS_LOG:-$repo_root/singlebox/.dependencies/logs/bcs.log}}"
export BCS_LOG="$bcs_log"
cli_coverage_log="$cov_dir/cli_commands.log"
if [[ "$aggregate_only" -eq 0 ]]; then
  : > "$bcs_log" 2>/dev/null || true
  mkdir -p "$cov_dir"
  : > "$cli_coverage_log"
  export BCS_CLI_COVERAGE_LOG="$cli_coverage_log"
  BCS_E2E_WORKER_COVERAGE=1 bash "$bcs_dir/scripts/e2e-test/e2e.sh" || e2e_status=$?
  if [[ "$shared_tests_only" -eq 1 ]]; then
    # The parent still has independent producers running. Do not stop the
    # shared stack, merge profiles, or delete any evidence in this phase.
    exit "$e2e_status"
  fi
  # Standalone invocation runs the same companions as Singlebox.
  bash "$bcs_dir/scripts/caller_e2e_coverage.sh" || e2e_status=$?
  bash "$bcs_dir/scripts/oauth_e2e_coverage.sh" || e2e_status=$?
  bash "$bcs_dir/scripts/cell_e2e_coverage.sh" || e2e_status=$?
  bash "$bcs_dir/scripts/db_contract_e2e_coverage.sh" || e2e_status=$?
else
  if [[ ! -f "$bcs_log" || ! -f "$cli_coverage_log" ]]; then
    echo "aggregate-only requires existing shared-story HTTP and CLI logs" >&2
    exit 1
  fi
fi
if [[ "$e2e_status" -ne 0 ]]; then
  echo "WARN: e2e exited with $e2e_status; continuing to flush profraw and aggregate coverage." >&2
fi

# 3 & 4 & 5: stop bcs (SIGTERM flush) -> stop bots -> aggregate.
if [[ "$no_stop" -eq 0 ]]; then
  # 3. SIGTERM bcs, wait for graceful shutdown (max 30s), fall back to SIGKILL
  #    on timeout (WARN, not fail). lsof may return multiple PIDs (e.g. socket
  #    sharing or child processes), so signal via xargs and check liveness per
  #    PID rather than quoting the multi-line string to a single kill.
  timing_start=$SECONDS
  bcs_pids=$(lsof -tiTCP:"$bcs_port" -sTCP:LISTEN 2>/dev/null || true)
  if [[ -n "$bcs_pids" ]]; then
    echo "--- SIGTERM bcs (pids=$(echo "$bcs_pids" | tr '\n' ' ')) to flush profraw ---"
    echo "$bcs_pids" | xargs kill -TERM 2>/dev/null || true
    still=""
    for i in $(seq 1 30); do
      still=""
      while IFS= read -r p; do
        [ -n "$p" ] && kill -0 "$p" 2>/dev/null && still="$still $p"
      done <<< "$bcs_pids"
      [ -z "$still" ] && break
      sleep 1
    done
    still=""
    while IFS= read -r p; do
      [ -n "$p" ] && kill -0 "$p" 2>/dev/null && still="$still $p"
    done <<< "$bcs_pids"
    if [[ -n "$still" ]]; then
      echo "WARN: bcs did not exit in 30s (pids:$still), SIGKILL (profraw may be incomplete)" >&2
      echo "$still" | xargs kill -9 2>/dev/null || true
    else
      echo "--- bcs exited gracefully ---"
    fi
  else
    echo "WARN: no bcs listening on :$bcs_port; skip SIGTERM" >&2
  fi

  bcs_timing bcs_stop "$timing_start"

  # 4. Stop bots and bcsfuse (bcs already stopped via SIGTERM; bots/bcsfuse are
  #    non-Rust, so SIGKILL is harmless). Stop bcs_bots + bcsfuse, not the
  #    frontend (e2e needs no frontend; do not kill the user's dev server). Pass
  #    --standalone so singlebox resolves the per-checkout standalone
  #    pid/profile paths started in step 1.
  timing_start=$SECONDS
  "$repo_root/singlebox/singlebox.sh" --standalone stop bcs_bots bcsfuse
  bcs_timing bots_bcsfuse_stop "$timing_start"

  # 5. Aggregate cobertura + text table + JSON summary.
  # Merge once for Cobertura, then reuse profdata for concurrent read-only reports:
  #   --cobertura --output-path   -> cobertura.xml (artifact; line/branch rates)
  #   plain text                  -> coverage.txt  (per-file table for the record)
  #   --summary-only --json       -> summary.json  (structured line/function/region
  #                                  totals) consumed by e2e_cov_gate.py below.
  # NOTE: coverage scope here includes bcs-cli profraw (onboarding runs the
  # instrumented bcs-cli). That matches the historical report; the gate keys on
  # overall totals, so it does not change pass/fail semantics.
  summary_json="$cov_dir/summary.json"
  echo "--- aggregating coverage ---"
  # Exclude crates the bcs server e2e structurally never executes from the
  # line-coverage denominator: the test harness (bcs-test-support), standalone
  # tool binaries the e2e never runs (bcs-rule-bot, bcs-admin, ding-logger, the
  # bcs-bridge CLI crates under tools/bcs-bridge/ — they run their own
  # per-turn engine protocol against external engines, not exercised by the
  # server e2e), and plugins never loaded by the e2e stack (bcs-db-mysql —
  # e2e uses SQLite; bcs-llm-anthropic — no LLM calls in e2e). They are ~9k
  # lines at 0% coverage that only bloat the denominator; excluding them
  # reports the real e2e-reachable coverage (~44%) instead of being dragged
  # to ~40% by dead code.
  # `cargo llvm-cov report` does not accept --exclude (that's test/nextest only),
  # so filter by source path via --ignore-filename-regex, which report supports.
  # The Cell companion contributes coverage of the public crates. Its own
  # test harness should not contribute to runtime line or method coverage.
  # The db-contract companion is the same pattern for the database
  # error-contract lines (lock-wait classification, busy-BEGIN marker,
  # session-insert retry) no e2e story can drive; its test sources stay out
  # of the runtime report the same way cell_failover's do.
  cov_ignore_regex='(test-support/bcs-test-support|tools/bcs-rule-bot|tools/bcs-admin|tools/bcs-bridge|plugins/bcs-db-mysql|plugins/bcs-llm-anthropic|auxiliary/ding-logger)/|bcs-dist-gateway-http/tests/cell_failover([./]|$)|services/bcs-session-store/tests/|services/bcs-edge-permission-store/tests/directed_(busy_lock|support)|plugins/bcs-db-local/tests/begin_busy_regression|plugin-api/bcs-db-api/src/error_tests'
  set +e
  report_status=0
  (
    cd "$bcs_dir"
    export CARGO_TARGET_DIR="$cov_dir"
    # OAuth/companion processes normally stop gracefully.  A rare writer can
    # nevertheless leave one truncated runtime profile while the rest of the
    # run is valid.  `--failure-mode any` (the default) poisons the merge on the
    # first bad file; `all` keeps the warning, merges every readable profile,
    # and still fails when no valid profile remains.
    rm -f "$summary_json" "$report_file" "$out_xml" || exit $?
    # A successful command without new profdata must never reuse an old run.
    rm -rf "$profraw_quarantine" "$cov_dir/.profraw-merged-quarantine" || exit $?
    find "$cov_dir" -type f -name '*.profdata' -delete || exit $?
    timing_start=$SECONDS
    local_status=0
    cargo llvm-cov report --failure-mode all --cobertura --output-path "$out_xml" --ignore-filename-regex "$cov_ignore_regex" > /dev/null 2>&1 || local_status=$?
    bcs_timing llvm_cobertura_merge "$timing_start"
    [[ "$local_status" -eq 0 ]] || exit "$local_status"

    text_report() {
      cargo llvm-cov report --failure-mode all --ignore-filename-regex "$cov_ignore_regex" > "$report_file" 2>&1
    }
    json_report() {
      cargo llvm-cov report --failure-mode all --summary-only --json --ignore-filename-regex "$cov_ignore_regex" > "$summary_json" 2>/dev/null
    }
    timing_start=$SECONDS
    if [[ -n "$(find "$cov_dir" -type f -name '*.profdata' -size +0c -print -quit)" ]]; then
      mkdir -p "$profraw_quarantine" || exit $?
      # Keep relative paths without spawning mkdir/mv for every runtime profile.
      python3 - "$cov_dir" "$profraw_quarantine" <<'PY' || exit $?
from pathlib import Path
import sys

source, quarantine = map(Path, sys.argv[1:])
for profile in source.rglob('*.profraw'):
    destination = quarantine / profile.relative_to(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    profile.rename(destination)
PY
      text_report &
      text_pid=$!
      json_report &
      json_pid=$!
      wait "$text_pid" || local_status=$?
      wait "$json_pid" || local_status=$?
    else
      # Mock/older cargo: retain raw profiles and avoid concurrent merge writers.
      text_report || local_status=$?
      json_report || local_status=$?
    fi
    bcs_timing llvm_text_json_parallel "$timing_start"
    exit "$local_status"
  ) || report_status=$?
  set -e
  if [[ "$report_status" -ne 0 ]]; then
    rm -f "$summary_json"
    echo "FAIL: BCS LLVM coverage aggregation failed (status=$report_status)" >&2
    cov_gate_status=1
  fi

  echo ""
  if [[ "$report_status" -eq 0 ]]; then
    echo "✓ Coverage report: $out_xml"
  fi
  echo "--- summary ---"
  if [[ -f "$report_file" ]]; then
    grep '^TOTAL' "$report_file" || tail -20 "$report_file"
  fi

  # Coverage gate (e2e_cov_gate.py). Replaces the old --fail-under-lines gate:
  #   - Enforces line and method (function) coverage independently; region is
  #     reported but NOT gated (e2e runtime region coverage is low/noisy).
  #   - Emits GitHub ::notice::/::error:: annotations (local: OK/FAIL lines)
  #     for each metric, mirroring cov_gate.py's style.
  #   - Runs regardless of e2e_status so its annotations always surface, and
  #     its exit code is combined with e2e's below — no more swallowed gate
  #     (the old `[[ e2e eq 0 ]] && exit` skipped coverage failure when e2e
  #     itself failed, so coverage thresholds appeared not to take effect).
  # A threshold of 0 is report-only. Pre-push/CI gate line >=60% and method
  # >=56%; --bcs-min remains available to set both to one value.
  # With a base ref, also measure changed-line coverage from cobertura.xml.
  # It gates only when changed_line_min > 0 (e2e_cov_gate.py fails closed
  # then, including when no base ref was given).
  # In-memory repo implementations (Memory*Repo / Memory*Store in the store
  # crates) verified to be unreachable in the SQLite E2E stack
  # (selected only without a database, or only by tests). They are excluded
  # from the changed-line metric only; the overall denominator is unchanged.
  # NOT listed because the SQLite stack runs them by default:
  #   bcs-chat-run-store/src/memory.rs   (async_chat_run_store = "memory")
  #   bcs-interaction/src/memory_store.rs (always used by the interaction service)
  #   bcs-channel-store/src/memory.rs    (fallback while channels.enabled = false)
  # A listed file that shows any E2E hit is counted again with a warning.
  e2e_unreachable_memory_repos=(
    bcs-bot-store/src/memory.rs
    bcs-bot-store/src/memory_authority.rs
    # Manager and transfer writes split out of the memory authority store. The
    # shared-stack authority story exercises SQL; count these again on any E2E hit.
    bcs-bot-store/src/memory_authority_managers.rs
    bcs-bot-store/src/memory_authority_transfers.rs
    # Candidate-owner batch spine split from the memory authority facet;
    # 66 changed instrumentable lines had zero hits in the 2026-11 SQLite E2E measurement.
    bcs-bot-store/src/memory_ownerships_batch.rs
    bcs-bot-store/src/memory_ownership_sync.rs
    bcs-bot-store/src/memory_bot_provider_storage.rs
    bcs-bot-store/src/memory_bot_repo_port.rs
    # The bot-avatar plan reorganized this store: T1 (4fb7a510cf) moved the
    # memory identity/runtime operations out of memory_bot_repo_port.rs, and
    # T3 (b5d99b3109) added memory_profile.rs (avatar persistence). The three
    # split files showed 0 E2E hits in the 2026-11-03 singlebox measurement
    # (337+296+219 instrumentable lines), same as their already-listed parent
    # file: the SQLite E2E stack selects the persistent repo, never this one.
    bcs-bot-store/src/memory_identity_ops.rs
    bcs-bot-store/src/memory_runtime_ops.rs
    bcs-bot-store/src/memory_profile.rs
    bcs-bot-store/src/memory_control_plane.rs
    bcs-bot-store/src/memory_controllable.rs
    bcs-bot-store/src/memory_permission_profile.rs
    bcs-bot-store/src/memory_registration_create.rs
    bcs-bot-store/src/memory_registration_ownership.rs
    bcs-bot-store/src/memory_provider_reactivation.rs
    bcs-bot-store/src/memory_retirement.rs
    # The collaboration-store split introduced memory_* module files; the four
    # below showed 0 E2E hits in the 2026-11 singlebox measurement (178+158+16+11
    # instrumentable lines). memory_events.rs is deliberately NOT listed: its
    # shared state_machine_transition_events helper is executed via the SQL path
    # (11 E2E hits), so the warn-and-re-include rule would fire on it.
    bcs-collaboration-store/src/memory_binding.rs
    bcs-collaboration-store/src/memory_definition.rs
    bcs-collaboration-store/src/memory_runs.rs
    bcs-collaboration-store/src/memory_transition.rs
# PR 4316 SQLite E2E: the split MemoryEventStore operations had zero hits;
    # memory.rs itself runs initialization code and src/validation.rs is shared with SQL.
    bcs-event-store/src/memory/delivery.rs
    bcs-event-store/src/memory/fanout.rs
    bcs-event-store/src/memory/repo.rs
    bcs-event-store/src/memory/retention.rs
    # The SQLite E2E stack wires DbEdgeGrantStore (server_infrastructure); the
    # in-memory edge-grant store is only selected by server_construct for the
    # DB-less dev path, so its owner-removal parity impl never runs here.
    bcs-edge-permission-store/src/memory.rs
    bcs-group-store/src/memory.rs
    bcs-group-store/src/memory_builder.rs
    bcs-group-store/src/memory_mutation.rs
    bcs-invite-code-store/src/memory.rs
    bcs-message-store/src/memory.rs
    bcs-message-store/src/memory_delivery_work.rs
    bcs-organization-store/src/memory.rs
    bcs-relation-store/src/memory.rs
    bcs-session-file-store/src/memory.rs
    bcs-session-store/src/memory.rs
    bcs-session-store/src/memory_operations/
  )
  # Caller delegate stages are exercised by caller_delegation_chain_story.py;
  # only structurally unreachable memory repositories belong in this list.
  changed_skip_regex="^crates/services/($(IFS='|'; printf '%s' "${e2e_unreachable_memory_repos[*]}" | sed 's/\./\\./g'))"
  changed_args=(--changed-line-min "$changed_line_min"
    --changed-line-min-lines "$changed_line_min_lines"
    --changed-skip-regex "$changed_skip_regex")
  # Never ship a previous run's changed-line report as this run's result.
  rm -f "$cov_dir/changed_line_coverage.json"
  if [[ -n "$changed_base_ref" ]]; then
    changed_args+=(--cobertura "$out_xml" --base-ref "$changed_base_ref"
      --ignore-filename-regex "$cov_ignore_regex"
      --changed-json "$cov_dir/changed_line_coverage.json")
  fi
  timing_start=$SECONDS
  if [[ -f "$summary_json" ]]; then
    ( cd "$bcs_dir" && python3 scripts/e2e_cov_gate.py \
        --summary "$summary_json" \
        --line-min "$line_min" \
        --method-min "$method_min" \
        "${changed_args[@]+"${changed_args[@]}"}" ) || cov_gate_status=$?
  else
    echo "WARN: coverage summary.json not found ($summary_json); skipping coverage gate." >&2
    # Missing summary is itself a gate failure when a threshold was requested:
    # silently passing would let coverage regressions go unnoticed.
    if [[ "$line_min" != "0" || "$method_min" != "0" ]]; then
      cov_gate_status=1
    fi
  fi

  bcs_timing e2e_cov_gate "$timing_start"

  # Adapters endpoint coverage (hard 100% gate): of all HTTP routes
  # in the tracked adapters (including v1 message deliveries), which does this run exercise? Diff
  # the BCS_DEBUG hit log (collected above) against the parsed endpoint set.
  # See scripts/adapters_endpoint_coverage.py for the over/under-count self-checks.
  endpoint_txt="$cov_dir/endpoint_coverage.txt"
  endpoint_xml="$cov_dir/endpoint_coverage.xml"
  # The script prints only a short summary to stdout (no per-endpoint detail);
  # the full covered/uncovered lists go to the .txt and structured .xml files.
  timing_start=$SECONDS
  ( cd "$bcs_dir" && python3 scripts/adapters_endpoint_coverage.py \
      --log "$bcs_log" \
      --out-txt "$endpoint_txt" \
      --out-xml "$endpoint_xml" \
      --min 100 ) || endpoint_gate_status=$?

  bcs_timing endpoint_coverage "$timing_start"

  # bcs-cli command coverage (hard 100% gate): discover the complete leaf
  # command tree recursively from Clap --help and compare it with command paths
  # recorded by the shared E2E bcs_cli wrapper. Help pseudo-commands and aliases
  # are intentionally excluded by the reporter.
  cli_coverage_txt="$cov_dir/cli_command_coverage.txt"
  timing_start=$SECONDS
  if [[ -x "$cov_cli_bin" ]]; then
    ( cd "$bcs_dir" && python3 scripts/cli_command_coverage.py \
        --cli "$cov_cli_bin" \
        --log "$cli_coverage_log" \
        --out-txt "$cli_coverage_txt" \
        --min 100 ) || cli_gate_status=$?
  else
    echo "FAIL: bcs-cli command coverage binary not found at $cov_cli_bin" >&2
    cli_gate_status=1
  fi
  bcs_timing cli_command_coverage "$timing_start"
fi

# Post-aggregation cleanup of profraw. The instrumented cargo build redirects
# build-time profraw (build scripts / proc-macros, worthless to the report) to
# src/bcs/target/tmp via LLVM_PROFILE_FILE, so they never touch the source tree.
# As a belt-and-suspenders guard, also remove any default-*.profraw that an
# older code path (or a run before the LLVM_PROFILE_FILE pre-export fix) may
# write into the source tree OR the repo root — start_bcs_bots.sh launches the
# instrumented bcs server in singlebox's CWD (repo root when invoked from there);
# if LLVM_PROFILE_FILE wasn't propagated (historical bug), the server wrote
# default_*.profraw at the repo root, which src/bcs/.gitignore does NOT cover.
# Runtime profraw under cov_dir is already merged into cobertura.xml/coverage.txt;
# clear it too. Skipped under --no-stop (debugging may still want them).
if [[ "$no_stop" -eq 0 ]]; then
  removed=0
  while IFS= read -r -d '' f; do rm -f "$f"; removed=$((removed + 1)); done \
    < <(find "$bcs_dir" -name 'default_*.profraw' -not -path '*/target/*' -print0 2>/dev/null)
  # Repo-root sweep: only inside the checkout (NOT above repo_root), and skip
  # anything under a target/ dir (legit coverage artifacts).
  while IFS= read -r -d '' f; do rm -f "$f"; removed=$((removed + 1)); done \
    < <(find "$repo_root" -mindepth 1 -maxdepth 1 -name 'default_*.profraw' -print0 2>/dev/null)
  if [[ "$removed" -gt 0 ]]; then
    echo "Cleaned up $removed stray profraw file(s) from the source tree / repo root"
  fi
  # cov_dir contains the llvm-cov-target/ subdirectory where runtime profraw
  # (e.g. bcs-*.profraw) lands; recursively delete all profraw under cov_dir
  # (already merged into cobertura.xml/coverage.txt). Also clear build-time
  # profraw redirected to src/bcs/target/tmp so it doesn't accumulate across runs.
  find "$cov_dir" -name '*.profraw' -delete 2>/dev/null || true
  rm -rf "$profraw_quarantine" "$cov_dir/.profraw-merged-quarantine"
  find "$bcs_dir/target/tmp" -name '*.profraw' -delete 2>/dev/null || true
fi

# Final exit code: e2e is always a 100% gate; the coverage gate (when a
# a line/method threshold was requested) is an independent gate. e2e failure takes
# precedence (the suite is broken), but a passing e2e with a breached coverage
# threshold must still fail the run — which the old swallowed `[[ e2e eq 0 ]]
# && exit` logic did not guarantee.
if [[ "$e2e_status" -ne 0 ]]; then
  exit "$e2e_status"
fi
if [[ "$endpoint_gate_status" -ne 0 ]]; then
  exit "$endpoint_gate_status"
fi
if [[ "$cli_gate_status" -ne 0 ]]; then
  exit "$cli_gate_status"
fi
exit "$cov_gate_status"

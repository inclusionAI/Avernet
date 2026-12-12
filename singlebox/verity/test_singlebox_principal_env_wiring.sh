#!/usr/bin/env bash
# Execution-style proofs that local BCS launchers export one resolved Principal
# signing key pair. Split from test_singlebox_service_guards.sh to stay under the
# repository file-size ceiling.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# One temp root for the whole run; every test path is derived from it and the
# trap below removes it on normal exit and on `set -e` failures.
TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEST_ROOT"' EXIT

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

assert_eq() {
  local expected="$1"
  local actual="$2"
  local label="$3"
  [ "$expected" = "$actual" ] || fail "${label}: expected '${expected}', got '${actual}'"
}

wait_for_nonempty_file() {
  local file="$1"
  local attempt
  for attempt in $(seq 1 200); do
    [ -s "$file" ] && return 0
    sleep 0.05
  done
  return 1
}

setup_env() {
  export PROJECT_ROOT="$ROOT"
  export SCRIPT_DIR="${ROOT}/singlebox"
  export DEP_DIR="${TEST_ROOT}/dependencies"
  export LOG_DIR="${DEP_DIR}/logs"
  mkdir -p "$LOG_DIR"

  log_info() { printf '[INFO] %s\n' "$*"; }
  log_warn() { printf '[WARN] %s\n' "$*"; }
  log_error() { printf '[ERROR] %s\n' "$*" >&2; }
}

test_singlebox_bcs_launcher_exports_matching_principal_aliases() (
  setup_env
  export BCS_DIR="${TEST_ROOT}/singlebox/bcs"
  export BCS_CONFIG_DIR="${DEP_DIR}/bcs-config"
  export BCS_PORT="21987"
  mkdir -p "${BCS_DIR}/configs"
  unset _BCS_SH_LOADED
  # shellcheck source=/dev/null
  source "${ROOT}/singlebox/modules/bcs.sh"

  local capture="${DEP_DIR}/singlebox-bcs-env"
  local starts="${DEP_DIR}/singlebox-bcs-starts"
  local stops="${DEP_DIR}/singlebox-bcs-stops"
  local default_key='avernet-dev-signing-key-NOT-FOR-PROD'

  ensure_local_no_proxy() { :; }
  stop_port_processes_if_owned() { printf 'stop\n' >> "$stops"; }
  port_is_listening() { return 1; }
  check_directory_exists() { return 0; }
  check_bcs_binary() { return 0; }
  prepare_bcs_runtime_config() { return 0; }
  load_frontend_bcs_mock_env() { :; }
  resolve_bcs_config_file() { printf '%s/bcs-config.toml\n' "$1"; }
  bcs_health_ready() { return 0; }
  # The exec point is stubbed: the background "child" records the environment a
  # real BCS process would inherit.
  start_in_detached_session() {
    printf 'start\n' >> "$starts"
    printf 'principal=%s\napi_auth=%s\n' \
      "${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE-<unset>}" \
      "${BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY-<unset>}" > "$capture"
  }

  export BCS_SERVER_ENV=local SERVER_ENV=local
  unset AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  unset principal_signing_key AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  : > "$starts"
  : > "$stops"
  rm -f "$capture"
  start_bcs_binary >/dev/null 2>&1 || fail "singlebox BCS start failed for the default Principal key"
  wait_for_nonempty_file "$capture" || fail "singlebox stub BCS child never received the default key"
  assert_eq $'principal='"${default_key}"$'\napi_auth='"${default_key}" \
    "$(cat "$capture")" "singlebox default Principal aliases"

  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="old-side-key"
  unset BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  unset principal_signing_key AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  rm -f "$capture"
  start_bcs_binary >/dev/null 2>&1 || fail "singlebox BCS start failed for a one-sided Principal key"
  wait_for_nonempty_file "$capture" || fail "singlebox stub BCS child never received the one-sided key"
  assert_eq $'principal=old-side-key\napi_auth=old-side-key' \
    "$(cat "$capture")" "singlebox one-sided Principal aliases"

  unset principal_signing_key AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="same-side-key"
  export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="same-side-key"
  rm -f "$capture"
  start_bcs_binary >/dev/null 2>&1 || fail "singlebox BCS start failed for matching Principal aliases"
  wait_for_nonempty_file "$capture" || fail "singlebox stub BCS child never received the matching key"
  assert_eq $'principal=same-side-key\napi_auth=same-side-key' \
    "$(cat "$capture")" "singlebox matching Principal aliases"

  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="left-test-key"
  export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="right-test-key"
  : > "$starts"
  : > "$stops"
  rm -f "$capture"
  if start_bcs_binary >/dev/null 2>&1; then
    fail "singlebox BCS start must fail when the local Principal aliases differ"
  fi
  [ ! -s "$starts" ] || fail "singlebox BCS must not start a child before rejecting mismatched Principal keys"
  [ ! -s "$stops" ] || fail "singlebox BCS must not touch the service port before rejecting mismatched Principal keys"
  [ ! -e "$capture" ] || fail "singlebox BCS must not export a Principal key when the aliases differ"

  export BCS_SERVER_ENV=dev
  unset AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  unset principal_signing_key AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  rm -f "$capture"
  start_bcs_binary >/dev/null 2>&1 || fail "singlebox BCS start failed for a non-local server env"
  wait_for_nonempty_file "$capture" || fail "singlebox stub BCS child never ran for a non-local server env"
  assert_eq $'principal=<unset>\napi_auth=<unset>' \
    "$(cat "$capture")" "singlebox non-local must not inject a default Principal key"
)

test_five_bot_bcs_launcher_exports_matching_principal_aliases() (
  setup_env
  export BCS_PORT="21986"
  export BCS_CONFIG_DIR="${TEST_ROOT}/five-bot/config"
  export BCS_BOTS_DETACHED=0
  export BCS_AUTH_MOCK=0
  export BOTS_BASE_DIR="${TEST_ROOT}/five-bot/bots"
  export BCS_LOG="${LOG_DIR}/five-bot-bcs.log"
  # Mirror the root launcher, which sources the shared helper before runtime.sh.
  # shellcheck source=/dev/null
  source "${ROOT}/apps/bcs/scripts/local_principal_env.sh" || fail "5bot Principal helper is not loadable"
  # shellcheck source=/dev/null
  source "${ROOT}/apps/bcs/scripts/bcs_bots/runtime.sh"

  local capture="${DEP_DIR}/five-bot-bcs-env"
  local starts="${DEP_DIR}/five-bot-bcs-starts"
  local stops="${DEP_DIR}/five-bot-bcs-stops"
  local stub_bin="${DEP_DIR}/stub-bcs"
  local default_key='avernet-dev-signing-key-NOT-FOR-PROD'

  cat > "$stub_bin" <<'STUB'
#!/usr/bin/env bash
printf 'start\n' >> "$STUB_STARTS"
printf 'principal=%s\napi_auth=%s\n' \
  "${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE-<unset>}" \
  "${BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY-<unset>}" > "$STUB_CAPTURE"
STUB
  chmod +x "$stub_bin"
  export BCS_BIN="$stub_bin"
  export STUB_STARTS="$starts" STUB_CAPTURE="$capture"

  # `fail` must stay this script's failure helper (it exits): start_bcs only
  # reaches it on error branches that these cases never take.
  info() { :; }
  pass() { :; }
  warn() { :; }
  health_ready() { return 0; }
  stop_port_if_owned() { printf 'stop\n' >> "$stops"; }
  port_pids() { printf ''; }
  port_is_occupied() { [ -n "$(port_pids "$1")" ]; }

  unset SERVER_ENV AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  : > "$starts"
  : > "$stops"
  rm -f "$capture"
  start_bcs >/dev/null 2>&1 || fail "5bot BCS start failed for the default Principal key"
  wait_for_nonempty_file "$capture" || fail "5bot stub BCS binary never received the default key"
  assert_eq $'principal='"${default_key}"$'\napi_auth='"${default_key}" \
    "$(cat "$capture")" "5bot default Principal aliases"

  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="old-side-key"
  unset BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  rm -f "$capture"
  start_bcs >/dev/null 2>&1 || fail "5bot BCS start failed for a one-sided Principal key"
  wait_for_nonempty_file "$capture" || fail "5bot stub BCS binary never received the one-sided key"
  assert_eq $'principal=old-side-key\napi_auth=old-side-key' \
    "$(cat "$capture")" "5bot one-sided Principal aliases"

  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="same-side-key"
  export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="same-side-key"
  rm -f "$capture"
  start_bcs >/dev/null 2>&1 || fail "5bot BCS start failed for matching Principal aliases"
  wait_for_nonempty_file "$capture" || fail "5bot stub BCS binary never received the matching key"
  assert_eq $'principal=same-side-key\napi_auth=same-side-key' \
    "$(cat "$capture")" "5bot matching Principal aliases"

  export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="left-test-key"
  export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="right-test-key"
  port_pids() { printf '12345\n'; }
  : > "$starts"
  : > "$stops"
  rm -f "$capture"
  if start_bcs >/dev/null 2>&1; then
    fail "5bot BCS start must fail when the local Principal aliases differ"
  fi
  [ ! -s "$starts" ] || fail "5bot BCS must not exec the binary before rejecting mismatched Principal keys"
  [ ! -s "$stops" ] || fail "5bot BCS must not touch the service port before rejecting mismatched Principal keys"
  [ ! -e "$capture" ] || fail "5bot BCS must not export a Principal key when the aliases differ"

  port_pids() { printf ''; }
  export SERVER_ENV=dev
  unset AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY
  rm -f "$capture"
  start_bcs >/dev/null 2>&1 || fail "5bot BCS start failed for a non-local server env"
  wait_for_nonempty_file "$capture" || fail "5bot stub BCS binary never ran for a non-local server env"
  assert_eq $'principal=<unset>\napi_auth=<unset>' \
    "$(cat "$capture")" "5bot non-local must not inject a default Principal key"
)

test_singlebox_gateway_uses_the_shared_local_key() (
  setup_env
  export GATEWAY_DIR="${TEST_ROOT}/gateway"
  export BCS_SERVER_ENV=local SERVER_ENV=local
  unset AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE principal_signing_key
  unset AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="fixture-one-sided"
  export CAPTURE="${DEP_DIR}/gateway-principal-env"
  mkdir -p "${GATEWAY_DIR}/scripts"
  source "${ROOT}/singlebox/modules/gateway.sh"
  cat > "$GATEWAY_APP_SCRIPT" <<'EOF'
#!/usr/bin/env bash
# The shipped Gateway app reads principal_signing_key, not the BCS alias.
printf '%s|%s|%s\n' "${principal_signing_key-<unset>}" \
  "${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE-<unset>}" \
  "${AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE-<unset>}" > "$CAPTURE"
EOF
  chmod +x "$GATEWAY_APP_SCRIPT"
  gateway_setup() { :; }
  check_directory_exists() { :; }
  stop_port_processes_if_owned() { :; }
  stop_matching_processes_if_owned() { :; }
  require_port_available_after_owned_stop() { :; }
  gateway_ready() { :; }
  gateway_start >/dev/null 2>&1 || fail "singlebox Gateway did not start with a one-sided key"
  assert_eq "fixture-one-sided|fixture-one-sided|fixture-one-sided" \
    "$(cat "$CAPTURE")" "Gateway signer must share BCS and Backend key"
  cd "$ROOT"

  # Separate launch commands must reject mismatched keys before touching a service.
  rm "$CAPTURE"
  stop_port_processes_if_owned() { touch "$CAPTURE"; }
  export principal_signing_key="fixture-disagreement"
  if gateway_start >/dev/null 2>&1; then
    fail "singlebox Gateway accepted a conflicting signer key"
  fi
  [ ! -e "$CAPTURE" ] || fail "Gateway touched the service before rejecting mismatched keys"

  export BCS_SERVER_ENV=dev SERVER_ENV=dev
  unset principal_signing_key AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE
  unset BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
  stop_port_processes_if_owned() { :; }
  gateway_start >/dev/null 2>&1 || fail "singlebox non-local Gateway did not start"
  assert_eq "<unset>|<unset>|<unset>" "$(cat "$CAPTURE")" \
    "Singlebox must not inject the local key on a non-local Gateway launch"
)

test_singlebox_bcs_launcher_exports_matching_principal_aliases
test_five_bot_bcs_launcher_exports_matching_principal_aliases
test_singlebox_gateway_uses_the_shared_local_key

printf 'PASS: singlebox Principal environment wiring tests\n'

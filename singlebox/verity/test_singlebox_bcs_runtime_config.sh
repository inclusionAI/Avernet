#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEST_ROOT="$(mktemp -d)"
trap 'rm -rf "$TEST_ROOT"' EXIT

export PROJECT_ROOT="$ROOT"
export SCRIPT_DIR="${ROOT}/singlebox"
export DEP_DIR="${TEST_ROOT}/dependencies"
export LOG_DIR="${DEP_DIR}/logs"
export BCS_DIR="${TEST_ROOT}/bcs"
export BCS_PORT="21000"
export BCS_RUNTIME_CONFIG_DIR="${DEP_DIR}/bcs-config"
mkdir -p "${LOG_DIR}" "${BCS_DIR}/configs"

log_info() { printf '[INFO] %s\n' "$*"; }
log_warn() { printf '[WARN] %s\n' "$*"; }
log_error() { printf '[ERROR] %s\n' "$*" >&2; }

# shellcheck source=/dev/null
source "${ROOT}/singlebox/modules/bcs.sh"

# Runtime resource copying is outside this test's configuration boundary.
prepare_bcs_runtime_config_resources() { return 0; }

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

# The real module must load the Principal helper from its own source location;
# BCS_DIR is isolated test data and must not need a fabricated copy.
declare -F bcs_resolve_local_principal_env >/dev/null || \
    fail "BCS module must load the Principal environment helper from the code tree"
[ ! -e "${BCS_DIR}/scripts/local_principal_env.sh" ] || \
    fail "isolated BCS data dir must not carry a fabricated Principal helper"

write_local_template() {
    cp "${ROOT}/apps/bcs/configs/catalog-labels.toml" "${BCS_DIR}/configs/catalog-labels.toml"
    cat > "${BCS_DIR}/configs/bcs-config-local.toml" <<'EOF'
bind = "127.0.0.1"
port = 21000
bcs_endpoint = "http://127.0.0.1:21000"
botchat_url = "http://localhost:8000"

[metrics]
enabled = false
mode = "pull"

[llm]
type = "openai_compatible"
base_url = "https://api.openai.com/v1"
api_key_env = "OPENAI_API_KEY"
api_key = "legacy-template-secret"
model = "gpt-4.1-mini"
timeout_ms = 120000
temperature = 0
max_tokens = 4096
structured_output = "json_schema"

[security.outbound_url]
block_private_networks = true
allow_loopback = false
EOF
}

reset_case() {
    local name="$1"
    write_local_template
    export BCS_CONFIG_DIR="${TEST_ROOT}/${name}"
    export BCS_SERVER_ENV="local"
    unset BCS_BOTCHAT_URL BCS_E2E_MOCK_BASE_URL BCS_E2E_JUDGE_API_KEY
    unset OPENCLAW_OPENAI_BASE_URL OPENCLAW_OPENAI_API_KEY OPENCLAW_OPENAI_MODEL_ID OPENAI_API_KEY
}

assert_contains() {
    local file="$1"
    local expected="$2"
    grep -F "$expected" "$file" >/dev/null || fail "${file} does not contain: ${expected}"
}

assert_not_contains() {
    local file="$1"
    local unexpected="$2"
    if grep -F "$unexpected" "$file" >/dev/null; then
        fail "${file} unexpectedly contains: ${unexpected}"
    fi
}

test_local_llm_stays_disabled_without_env_config() {
    reset_case "default"

    prepare_bcs_runtime_config
    [ ! -L "${BCS_CONFIG_DIR}/catalog-labels.toml" ] || fail "policy must be an independent regular file"
    cmp -s "${BCS_DIR}/configs/catalog-labels.toml" "${BCS_CONFIG_DIR}/catalog-labels.toml" || fail "policy bytes must not depend on environment overlay"
    assert_contains "${BCS_CONFIG_DIR}/catalog-labels.toml" 'allow_multiple = false'

    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'type = "none"'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'type = "none"'
    assert_not_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'legacy-template-secret'
    assert_not_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'legacy-template-secret'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'enabled = false'
}

test_botchat_url_can_be_overridden() {
    reset_case "botchat-url"
    export BCS_BOTCHAT_URL='https://workbench.example.test'

    prepare_bcs_runtime_config

    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'botchat_url = "https://workbench.example.test"'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'botchat_url = "https://workbench.example.test"'
}

test_complete_env_config_enables_local_llm() {
    reset_case "configured"
    export OPENCLAW_OPENAI_BASE_URL='https://llm.example.test/v1'
    export OPENCLAW_OPENAI_API_KEY='secret-that-must-not-be-serialized'
    export OPENCLAW_OPENAI_MODEL_ID='judge-model'

    prepare_bcs_runtime_config

    local config_file
    for config_file in \
        "${BCS_CONFIG_DIR}/bcs-config.toml" \
        "${BCS_CONFIG_DIR}/bcs-config-local.toml"; do
        assert_contains "$config_file" 'type = "openai_compatible"'
        assert_contains "$config_file" 'base_url = "https://llm.example.test/v1"'
        assert_contains "$config_file" 'api_key_env = "OPENCLAW_OPENAI_API_KEY"'
        assert_contains "$config_file" 'model = "judge-model"'
        assert_not_contains "$config_file" "$OPENCLAW_OPENAI_API_KEY"
        assert_not_contains "$config_file" 'legacy-template-secret'
    done
}

test_local_llm_resolves_openai_api_key_reference() {
    reset_case "key-reference"
    export OPENCLAW_OPENAI_BASE_URL='https://llm.example.test/v1'
    export OPENCLAW_OPENAI_API_KEY='OPENAI_API_KEY'
    export OPENAI_API_KEY='resolved-judge-key-that-must-not-be-serialized'
    export OPENCLAW_OPENAI_MODEL_ID='judge-model'

    prepare_bcs_runtime_config

    [ "$OPENCLAW_OPENAI_API_KEY" = "$OPENAI_API_KEY" ] \
        || fail "BCS Judge key reference was not resolved for the process environment"

    local config_file
    for config_file in \
        "${BCS_CONFIG_DIR}/bcs-config.toml" \
        "${BCS_CONFIG_DIR}/bcs-config-local.toml"; do
        assert_contains "$config_file" 'api_key_env = "OPENCLAW_OPENAI_API_KEY"'
        assert_not_contains "$config_file" "$OPENAI_API_KEY"
    done
}

test_local_llm_rejects_unresolved_openai_api_key_reference() {
    reset_case "unresolved-key-reference"
    export OPENCLAW_OPENAI_BASE_URL='https://llm.example.test/v1'
    export OPENCLAW_OPENAI_API_KEY='OPENAI_API_KEY'
    export OPENCLAW_OPENAI_MODEL_ID='judge-model'

    if prepare_bcs_runtime_config; then
        fail "BCS runtime config accepted an unresolved OPENAI_API_KEY reference"
    fi
}

test_partial_env_config_does_not_enable_local_llm() {
    reset_case "partial"
    export OPENCLAW_OPENAI_BASE_URL='https://llm.example.test/v1'

    prepare_bcs_runtime_config

    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'type = "none"'
}

test_e2e_mock_takes_precedence_over_env_config() {
    reset_case "e2e"
    export OPENCLAW_OPENAI_BASE_URL='https://llm.example.test/v1'
    export OPENCLAW_OPENAI_API_KEY='real-provider-secret'
    export OPENCLAW_OPENAI_MODEL_ID='real-provider-model'
    export BCS_E2E_MOCK_BASE_URL='http://127.0.0.1:39090'
    export BCS_E2E_JUDGE_API_KEY='e2e-secret'

    prepare_bcs_runtime_config

    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'base_url = "http://127.0.0.1:39090/v1"'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'api_key_env = "BCS_E2E_JUDGE_API_KEY"'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'model = "e2e-judge"'
    assert_not_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'real-provider-model'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'enabled = true'
    assert_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'enabled = true'
}

test_agent_card_template_is_configured() {
    reset_case "agent-card-template-default"
    unset SINGLEBOX_AGENT_CARD_RPC_URL SINGLEBOX_AGENT_CARD_BCN_URL
    prepare_bcs_runtime_config

    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" \
        'bcn_url = "http://127.0.0.1:21000/a2a/agents/{bot_id}"'
    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" \
        'baas_url = "http://127.0.0.1:21000/a2a/rpc"'
    local config_file
    for config_file in "${BCS_CONFIG_DIR}/bcs-config.toml" "${BCS_CONFIG_DIR}/bcs-config-local.toml"; do
        assert_not_contains "$config_file" '[agent_card_template]'
        assert_not_contains "$config_file" 'pre_rpc_url'
    done

    reset_case "agent-card-template-override"
    export SINGLEBOX_AGENT_CARD_BCN_URL="https://runtime.example.test/a2a/agents/{bot_id}"
    export SINGLEBOX_AGENT_CARD_RPC_URL="https://card.example.test/a2a/rpc"
    prepare_bcs_runtime_config
    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" \
        'bcn_url = "https://runtime.example.test/a2a/agents/{bot_id}"'
    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" \
        'baas_url = "https://card.example.test/a2a/rpc"'
    unset SINGLEBOX_AGENT_CARD_RPC_URL SINGLEBOX_AGENT_CARD_BCN_URL

    # An existing template file keeps the developer's own values.
    reset_case "agent-card-template-kept"
    mkdir -p "${BCS_CONFIG_DIR}"
    printf 'bcn_url = "https://custom.example.test/agents/{bot_id}"\nbaas_url = "https://custom.example.test/a2a/rpc"\n' \
        > "${BCS_CONFIG_DIR}/agent-card-template-local.toml"
    prepare_bcs_runtime_config
    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" 'https://custom.example.test/agents/{bot_id}'
    assert_not_contains "${BCS_CONFIG_DIR}/agent-card-template-local.toml" '127.0.0.1:21000'

    # Legacy [agent_card_template] copied from a developer-edited main template
    # is stripped so BCS's deny_unknown_fields parser can load the config.
    reset_case "agent-card-template-legacy"
    printf '\n[agent_card_template]\npre_rpc_url = "https://pre.example.test/rpc"\nproduction_rpc_url = "https://prod.example.test/rpc"\n' \
        >> "${BCS_DIR}/configs/bcs-config-local.toml"
    prepare_bcs_runtime_config
    for config_file in "${BCS_CONFIG_DIR}/bcs-config.toml" "${BCS_CONFIG_DIR}/bcs-config-local.toml"; do
        assert_not_contains "$config_file" '[agent_card_template]'
        assert_not_contains "$config_file" 'pre_rpc_url'
    done

    # The template filename follows the selected BCS environment suffix.
    reset_case "agent-card-template-dev"
    export BCS_SERVER_ENV=dev
    mkdir -p "${BCS_CONFIG_DIR}"
    write_bcs_agent_card_template_config "${BCS_CONFIG_DIR}" "http://127.0.0.1:21000"
    assert_contains "${BCS_CONFIG_DIR}/agent-card-template-dev.toml" \
        'bcn_url = "http://127.0.0.1:21000/a2a/agents/{bot_id}"'
    [ ! -e "${BCS_CONFIG_DIR}/agent-card-template-local.toml" ] || \
        fail "dev environment must not write the -local AgentCard template"
    unset BCS_SERVER_ENV
}

test_local_llm_stays_disabled_without_env_config
test_botchat_url_can_be_overridden
test_agent_card_template_is_configured
test_complete_env_config_enables_local_llm
test_local_llm_resolves_openai_api_key_reference
test_local_llm_rejects_unresolved_openai_api_key_reference
test_partial_env_config_does_not_enable_local_llm
test_e2e_mock_takes_precedence_over_env_config

printf 'PASS: singlebox BCS runtime config tests\n'

# Profile authorization survives repeated template regeneration.
write_local_template
export BCS_SERVER_ENV=local BCS_CONFIG_DIR="${TEST_ROOT}/qwenwork"
unset BCS_E2E_MOCK_BASE_URL OPENCLAW_OPENAI_BASE_URL OPENCLAW_OPENAI_API_KEY OPENCLAW_OPENAI_MODEL_ID
export SINGLEBOX_QWENWORK_PROVIDER_STATE="${TEST_ROOT}/qwenwork-provider.json"
if [ -z "${QWENWORK_PYTHON:-}" ]; then
    QWENWORK_PYTHON="$(uv python find 3.12)"
fi
export QWENWORK_PYTHON
printf '{"provider_id":"prv_qwenwork","slug":"local"}' > "$SINGLEBOX_QWENWORK_PROVIDER_STATE"
prepare_bcs_runtime_config
prepare_bcs_runtime_config
assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'registration_self_service_provider_ids = ["prv_qwenwork"]'
assert_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'registration_self_service_provider_ids = ["prv_qwenwork"]'
echo 'PASS: QwenWork authorization survives regeneration'

# A coverage-only Provider fixture affects generated runtime copies, never the
# tracked template, and the initial start is allowed before provisioning.
unset SINGLEBOX_QWENWORK_PROVIDER_STATE
write_local_template
export BCS_E2E_APP_IDENTITY=1
prepare_bcs_runtime_config
assert_not_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'e2e-loopback-identity'
export SINGLEBOX_COVERAGE=1
export SINGLEBOX_ACCEPTANCE_REPAIR_PROVIDER_FILE="${TEST_ROOT}/repair-provider.json"
prepare_bcs_runtime_config
printf '{"provider_id":"prv_repair_coverage","provider_admin_token":"test-token"}' > "$SINGLEBOX_ACCEPTANCE_REPAIR_PROVIDER_FILE"
prepare_bcs_runtime_config
prepare_bcs_runtime_config
assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'allowed_switch_provider_ids = ["prv_repair_coverage"]'
assert_contains "${BCS_CONFIG_DIR}/bcs-config-local.toml" 'allowed_switch_provider_ids = ["prv_repair_coverage"]'
assert_not_contains "${BCS_DIR}/configs/bcs-config-local.toml" 'prv_repair_coverage'
assert_not_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'test-token'
assert_contains "${BCS_CONFIG_DIR}/bcs-config.toml" 'plugin = "e2e-loopback-identity"'
assert_not_contains "${BCS_DIR}/configs/bcs-config-local.toml" 'e2e-loopback-identity'
unset SINGLEBOX_COVERAGE BCS_E2E_APP_IDENTITY
if prepare_bcs_runtime_config >/dev/null 2>&1; then
    fail "Provider fixture must be rejected outside coverage mode"
fi
unset SINGLEBOX_ACCEPTANCE_REPAIR_PROVIDER_FILE
printf 'PASS: coverage-only collaboration repair Provider runtime configuration\n'

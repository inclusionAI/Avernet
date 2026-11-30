# shellcheck shell=bash
# Sourced by the local BCS launchers; defines bcs_resolve_local_principal_env and
# does not modify the environment until that function is called.
bcs_resolve_local_principal_env() {
    local principal_key="${AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE:-}"
    local api_auth_key="${BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY:-}"
    if [ -n "$principal_key" ] && [ -n "$api_auth_key" ] && [ "$principal_key" != "$api_auth_key" ]; then
        echo 'local Principal signing keys must match: AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE and BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY are both set to different values; unset one or make them equal.' >&2
        return 1
    fi
    local effective_key="${principal_key:-${api_auth_key:-avernet-dev-signing-key-NOT-FOR-PROD}}"
    export AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE="$effective_key"
    export BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY="$effective_key"
}

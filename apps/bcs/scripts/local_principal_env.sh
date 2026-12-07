# shellcheck shell=bash
# Resolve all supplied local aliases before exporting any of them. Singlebox
# passes the additional environment slots read by its Gateway and Backend.
bcs_resolve_local_principal_env() {
    local alias value effective_key='' first_alias=''
    local aliases=(AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY "$@")
    for alias in "${aliases[@]}"; do
        value="${!alias:-}"
        if [ -z "$value" ]; then
            continue
        fi
        if [ -n "$effective_key" ] && [ "$effective_key" != "$value" ]; then
            printf 'local Principal signing keys must match: %s and %s are both set to different values; unset one or make them equal.\n' "$first_alias" "$alias" >&2
            return 1
        fi
        effective_key="$value"
        first_alias="$alias"
    done
    effective_key="${effective_key:-avernet-dev-signing-key-NOT-FOR-PROD}"
    for alias in "${aliases[@]}"; do
        export "$alias=$effective_key"
    done
}

# For standalone BCS launchers that generate a minimal TOML instead of copying
# the full local template. No credential material is written to the config.
bcs_write_gateway_api_auth() {
    cat <<'TOML'

[secret]
provider = "env"

[api.auth]
chain = ["gateway"]

[api.auth.gateway]
issuers = ["gateway", "backend"]
audience = "bcs"
key_id = "bare"
signing_key_secret = "bcs-api-principal-signing-key"
TOML
}

bcs_resolve_standalone_local_secrets() {
    if [ "${SERVER_ENV:-local}" = "local" ]; then
        bcs_resolve_local_principal_env || return $?
        export BCS_SECRET_BCN_GROUP_SESSION_WS_JWT="${BCS_SECRET_BCN_GROUP_SESSION_WS_JWT:-local-only-bcn-group-session-ws-jwt-signing-key}"
    fi
}

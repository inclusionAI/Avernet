# shellcheck shell=bash
# Resolve the BCS verifier, Gateway signer and Backend signer/verifier from one
# environment before touching a running service. Keep non-local wiring intact.
[[ -n "${_SINGLEBOX_PRINCIPAL_ENV_LOADED:-}" ]] && return 0
source "$(dirname "${BASH_SOURCE[0]}")/../../apps/bcs/scripts/local_principal_env.sh" || return $?
_SINGLEBOX_PRINCIPAL_ENV_LOADED=1

singlebox_resolve_local_principal_env() {
    if [ "${BCS_SERVER_ENV:-}" = "local" ] && [ "${SERVER_ENV:-local}" = "local" ]; then
        bcs_resolve_local_principal_env principal_signing_key AGENTCLAW_SECRET_GATEWAY_PRINCIPAL_SIGNING_KEY_VALUE
    fi
}

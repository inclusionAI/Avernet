from collections.abc import Mapping

PRINCIPAL_ENV = "AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE"
API_AUTH_ENV = "BCS_SECRET_BCS_API_PRINCIPAL_SIGNING_KEY"
DEFAULT_LOCAL_PRINCIPAL_KEY = "avernet-dev-signing-key-NOT-FOR-PROD"
GROUP_SESSION_WS_ENV = "BCS_SECRET_BCN_GROUP_SESSION_WS_JWT"

def resolve_local_principal_env(env: Mapping[str, str]) -> dict[str, str]:
    result = dict(env)
    old, new = result.get(PRINCIPAL_ENV, ""), result.get(API_AUTH_ENV, "")
    if old and new and old != new:
        raise ValueError("local Principal signing keys must match")
    key = old or new or DEFAULT_LOCAL_PRINCIPAL_KEY
    result[PRINCIPAL_ENV] = result[API_AUTH_ENV] = key
    return result

def isolated_principal_env(
    env: Mapping[str, str], *, key: str,
    prefix: str = "BCS_SECRET_", legacy_key_env: str = PRINCIPAL_ENV,
) -> dict[str, str]:
    if not key.strip():
        raise ValueError("isolated Principal key must not be blank")
    result = dict(env)
    result[PRINCIPAL_ENV] = result[API_AUTH_ENV] = key
    result[prefix + "BCS_API_PRINCIPAL_SIGNING_KEY"] = key
    result[legacy_key_env] = key
    return resolve_local_principal_env(result)

def resolve_local_signing_key(env: Mapping[str, str]) -> str:
    """The one effective key a request signer should use for a local launch.

    Client-side stories sign against the same env the launchers paired; read
    through this (never seed it) so a custom single-alias value resolves the
    same way the server did instead of defaulting past it.
    """
    result = resolve_local_principal_env(env)
    return result[PRINCIPAL_ENV]

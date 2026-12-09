"""Contract test for the checked-in local V1 auth configuration.

The local profile must carry an ACTIVE explicit gateway-only ``[api.auth]``
section (spec §3.1): V1 server startup requires it, and an absent section is
not a compatibility deployment. The legacy ``[auth]`` chain and the
``[gateway_principal]`` table keep their independent values.

Run with ``python3 apps/bcs/scripts/test_local_api_auth_config.py``.
"""

import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "configs" / "bcs-config-local.toml"

# spec §3.1 "显式 local 配置" verbatim.
EXPECTED_API_AUTH = {
    "chain": ["gateway"],
    "gateway": {
        "issuers": ["gateway", "backend"],
        "audience": "bcs",
        "key_id": "bare",
        "signing_key_secret": "bcs-api-principal-signing-key",
    },
}

# OAuth-only public fields are illegal in a gateway-only chain.
OAUTH_PUBLIC_FIELDS = (
    "public_base_url",
    "session_signing_key_secret",
    "success_redirect_path",
    "session_idle_timeout_minutes",
    "trusted_browser_origins",
)
OAUTH_PROVIDER_TABLES = ("alipay", "github", "google", "wechat")

EXPECTED_GATEWAY_PRINCIPAL = {
    "issuers": ["gateway", "backend"],
    "audience": "bcs",
    "key_id": "bare",
    "signing_key_env": "AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE",
}

EXPECTED_LEGACY_AUTH = {
    "chain": ["local", "session"],
    "require_authentication": False,
    "mock_user_id": "000000",
    "mock_user_name": "guest",
    "allow_mock_headers": True,
}


def _load():
    with CONFIG.open("rb") as stream:
        return tomllib.load(stream)


class LocalApiAuthConfigTest(unittest.TestCase):
    def setUp(self):
        self.config = _load()

    def test_api_auth_is_the_active_gateway_only_block(self):
        self.assertIn("api", self.config, "local config must define an [api] section")
        self.assertIn(
            "auth",
            self.config["api"],
            "local config must define an explicit [api.auth] section",
        )
        self.assertEqual(self.config["api"]["auth"], EXPECTED_API_AUTH)

    def test_api_auth_has_no_oauth_public_fields_or_providers(self):
        auth = self.config["api"]["auth"]
        for field in OAUTH_PUBLIC_FIELDS:
            self.assertNotIn(field, auth, f"{field} is illegal in gateway-only mode")
        for provider in OAUTH_PROVIDER_TABLES:
            self.assertNotIn(provider, auth, f"{provider} must not be configured locally")

    def test_gateway_principal_and_legacy_auth_are_unchanged(self):
        self.assertEqual(self.config["gateway_principal"], EXPECTED_GATEWAY_PRINCIPAL)
        self.assertEqual(self.config["auth"], EXPECTED_LEGACY_AUTH)

    def test_signing_key_is_a_logical_secret_reference(self):
        signing_key = self.config["api"]["auth"]["gateway"]["signing_key_secret"]
        self.assertEqual(signing_key, "bcs-api-principal-signing-key")
        self.assertEqual(self.config["secret"]["provider"], "env")
        self.assertEqual(
            self.config["secret"]["providers"]["env"]["prefix"], "BCS_SECRET_"
        )


class StandaloneLauncherApiAuthConfigTest(unittest.TestCase):
    def test_generated_configs_enable_explicit_gateway_auth(self):
        bcs = CONFIG.parents[1]
        for name in ("dev-gateway.sh", "test-master-slave/setup.sh"):
            with self.subTest(launcher=name), tempfile.TemporaryDirectory() as tmp:
                launcher = bcs / "scripts" / name
                # Exercise the real config writer without building or starting
                # BCS/OpenClaw, or touching local profiles and service ports.
                start = 'cat > "$CONFIG_DIR/bcs-config.toml" <<EOF'
                writer = 'source "$PROJECT_ROOT/scripts/local_principal_env.sh"\n' + start
                writer += launcher.read_text().split(start, 1)[1].split("# ── Step", 1)[0]
                env = {"PATH": "/usr/bin:/bin", "CONFIG_DIR": tmp, "WORK_DIR": tmp,
                       "BOTS_DIR": tmp, "LOG_DIR": tmp, "BCS_PORT": "21000",
                       "SCRIPT_DIR": str(launcher.parent), "PROJECT_ROOT": str(bcs)}
                subprocess.run(["bash", "-euc", writer], env=env, check=True)
                config = tomllib.loads((Path(tmp) / "bcs-config.toml").read_text())
                self.assertEqual(config["api"]["auth"], EXPECTED_API_AUTH)
                self.assertEqual(config["secret"]["provider"], "env")


if __name__ == "__main__":
    unittest.main()

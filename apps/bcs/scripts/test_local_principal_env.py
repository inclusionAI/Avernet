import unittest
from local_principal_env import (
    API_AUTH_ENV, PRINCIPAL_ENV, DEFAULT_LOCAL_PRINCIPAL_KEY,
    resolve_local_principal_env, isolated_principal_env,
)

class PrincipalEnvTests(unittest.TestCase):
    def test_normal_matrix(self):
        for given, expected in [
            ({}, DEFAULT_LOCAL_PRINCIPAL_KEY),
            ({PRINCIPAL_ENV: "old"}, "old"),
            ({API_AUTH_ENV: "new"}, "new"),
            ({PRINCIPAL_ENV: "same", API_AUTH_ENV: "same"}, "same"),
            ({PRINCIPAL_ENV: "", API_AUTH_ENV: ""}, DEFAULT_LOCAL_PRINCIPAL_KEY),
        ]:
            with self.subTest(given=given):
                original = dict(given)
                result = resolve_local_principal_env(given)
                self.assertEqual(result[PRINCIPAL_ENV], expected)
                self.assertEqual(result[API_AUTH_ENV], expected)
                self.assertEqual(given, original)

    def test_mismatch_is_redacted(self):
        with self.assertRaises(ValueError) as caught:
            resolve_local_principal_env({PRINCIPAL_ENV: "left-value", API_AUTH_ENV: "right-value"})
        self.assertEqual(str(caught.exception), "local Principal signing keys must match")

    def test_isolated_fixture_overwrites_both_parent_aliases(self):
        parent = {PRINCIPAL_ENV: "parent", API_AUTH_ENV: "parent", "LLVM_PROFILE_FILE": "keep"}
        child = isolated_principal_env(parent, key="child")
        self.assertEqual(child[PRINCIPAL_ENV], "child")
        self.assertEqual(child[API_AUTH_ENV], "child")
        self.assertEqual(child["LLVM_PROFILE_FILE"], "keep")
        self.assertEqual(parent[API_AUTH_ENV], "parent")

    def test_custom_prefix_and_old_lookup_share_key(self):
        child = isolated_principal_env(
            {PRINCIPAL_ENV: "parent", API_AUTH_ENV: "parent"}, key="fixture",
            prefix="CUSTOM_E2E_", legacy_key_env="CUSTOM_E2E_SIGNING_KEY",
        )
        for name in (PRINCIPAL_ENV, API_AUTH_ENV, "CUSTOM_E2E_BCS_API_PRINCIPAL_SIGNING_KEY", "CUSTOM_E2E_SIGNING_KEY"):
            self.assertEqual(child[name], "fixture")

    def test_invalid_fixture_key_rejected(self):
        for key in ("", " "):
            with self.assertRaises(ValueError):
                isolated_principal_env({}, key=key)

if __name__ == "__main__":
    unittest.main()

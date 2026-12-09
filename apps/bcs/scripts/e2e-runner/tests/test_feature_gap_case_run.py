"""C-wave feature-gap runner contract tests; no network and no credentials."""
from __future__ import annotations
import json
import tempfile
import unittest
from pathlib import Path

from bcs_e2e.feature_gap_case_run import (
    CASE_KEYS,
    GAPS,
    PROFILE_CONTRACT,
    FeatureGapProbeClient,
    dual_feature_gap_case_run,
    load_feature_gap_profile,
    validate_feature_gap_profile,
)


def profile() -> dict:
    return {
        "schema_version": 1,
        "contract": PROFILE_CONTRACT,
        "environment": {"tier": "preprod", "id": "feature-gap",
                        "expected_bcs_env": "pre"},
        "entrypoint": {"kind": "gateway",
                       "origin": "https://bcs-pre.alipay.com",
                       "api_face": "public-v1", "manifest_face": "legacy"},
        "human": {"user_id": "owner-1"},
        "actors": {"driver": {"bot_id": "20261010_probe:owner-1",
                              "owner_id": "owner-1", "dedicated": True}},
        "auth": {"kind": "preprod-human-cookie-and-driver-token",
                 "header_env": {"Authorization": "BCS_E2E_DRIVER_TOKEN",
                                 "Cookie": "BCS_E2E_HUMAN_COOKIE"}},
        "policy": {"fixture_pool": "feature-gap-test",
                   "exclusive_use_confirmed": True, "timeout_seconds": 10,
                   "max_response_bytes": 1024, "failure_retention_hours": 24},
    }


class ScriptedProbeClient:
    def __init__(self, statuses):
        self.statuses = statuses
        self.evidence = []

    def probe(self, *, method, path, operation):
        status = self.statuses.pop(0)
        row = {"operation": operation, "method": method, "path": path,
               "http_status": status, "transport_error": None,
               "response_bytes": 0, "content_type": None, "trace_id": "",
               "duration_seconds": 0.1}
        self.evidence.append(row)
        return row


class FeatureGapCaseRunTests(unittest.TestCase):
    def test_profile_and_case_catalog(self):
        value = validate_feature_gap_profile(profile())
        self.assertEqual(value["policy"]["fixture_pool"], "feature-gap-test")
        self.assertEqual(len(CASE_KEYS), 16)
        self.assertEqual(GAPS["fuse-cards"][0], "story_fuse_cards")

    def _run(self, statuses):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            profile_path = root / "profile.json"
            profile_path.write_text(json.dumps(profile()))
            version = validate_feature_gap_profile(profile())
            state = root / "state"
            import bcs_e2e.feature_gap_case_run as module
            original = module.FeatureGapProbeClient
            module.FeatureGapProbeClient = lambda *_: ScriptedProbeClient(statuses)
            try:
                return dual_feature_gap_case_run(
                    profile_path=profile_path,
                    case_key="fuse-cards",
                    state_dir=state,
                    run_id="feature-gap-test-1",
                    allow_write=True, confirm_run_id="feature-gap-test-1"), Path(state).is_dir() and (state / "feature-gap-observability.jsonl").is_file()
            finally:
                module.FeatureGapProbeClient = original

    def test_present_route_fail_closes_without_claiming_full_story(self):
        report, event_exists = self._run([200, 405])
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["case"]["completed_count"], 2)
        self.assertEqual(report["case"]["error_type"],
                         "PREPROD_FEATURE_GAP_FULL_STORY_BLOCKED")
        self.assertTrue(event_exists)

    def test_absent_route_is_distinct_gap(self):
        report, _ = self._run([200, 404])
        self.assertEqual(report["case"]["error_type"],
                         "PREPROD_FEATURE_GAP_ROUTE_ABSENT")


if __name__ == "__main__":
    unittest.main()

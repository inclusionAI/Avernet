"""Local-mock receipts for sanitized station cleanup count/phase propagation."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = ROOT / "tests"
for path in (ROOT, TEST_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

_MISSING_FIXED_LOOP = ROOT.parent / "e2e-test" / "fixed_loop_story.py"
_ORIGINAL_READ_TEXT = Path.read_text
_PATCHED_SPARSE_SOURCE = False
if not _MISSING_FIXED_LOOP.exists():
    def _read_text_with_sparse_story(self, *args, **kwargs):
        if self == _MISSING_FIXED_LOOP:
            return '"""sparse-worktree import stub; real source is absent in this copy."""\n'
        return _ORIGINAL_READ_TEXT(self, *args, **kwargs)
    Path.read_text = _read_text_with_sparse_story
    _PATCHED_SPARSE_SOURCE = True
try:
    from test_remote_edge_friend_mutation_adapter import base_profiles
    from bcs_e2e.case_adapters import AdapterCall
    from bcs_e2e.edge_friend_mutation_case_run import (
        _cleanup_registered_bots,
        dual_edge_friend_mutation_case_run,
    )
    from bcs_e2e.run_state import RunStateError, read
    from bcs_e2e.write_transport_friend import (
        CLEANUP_FAILURE_PHASES,
        RegisteredBotCleanup,
    )
finally:
    if _PATCHED_SPARSE_SOURCE:
        Path.read_text = _ORIGINAL_READ_TEXT

SECRET_BOT_ID = "bot-SECRETID-9f3a:ownerC"
SECRET_TOKEN = "TOKEN-SENTINEL-a91d4f"
SECRET_ACTOR_ID = "actor-SECRETID-7b2c"
SECRET_MESSAGE = f"raw failure bot={SECRET_BOT_ID} token={SECRET_TOKEN} actor={SECRET_ACTOR_ID}"

_ALLOWED_CLEANUP_KEYS = {
    "status", "operation", "disposition", "attempted_count", "pending_decisions",
    "deleted_count", "verified_count", "failure_count", "failure_phases",
    "error_type", "error_detail",
}


class _StationClient:
    def __init__(self, bot_id, calls, *, revoke_error=None, delete_error=None,
                 read_error=None, revoke_success=True, delete_left=True,
                 read_status=404, read_code="bot_not_found"):
        self.bot_id = bot_id
        self.calls = calls
        self.revoke_error = revoke_error
        self.delete_error = delete_error
        self.read_error = read_error
        self.revoke_success = revoke_success
        self.delete_left = delete_left
        self.read_status = read_status
        self.read_code = read_code

    def station_legacy_revoke(self, target):
        self.calls.append(("revoke", self.bot_id))
        if self.revoke_error is not None:
            raise self.revoke_error
        return {"success": self.revoke_success}, {"http_status": 200}

    def station_bot_delete(self, bot_id):
        self.calls.append(("delete", self.bot_id))
        if self.delete_error is not None:
            raise self.delete_error
        return {"left": self.delete_left, "bot_uuid": self.bot_id}, {"http_status": 200}

    def station_bot_read(self, bot_id):
        self.calls.append(("read", self.bot_id))
        if self.read_error is not None:
            raise self.read_error
        return {"code": self.read_code}, {"http_status": self.read_status}


class _FakeCleanup(RegisteredBotCleanup):
    def __init__(self, registered, *, pending=None, clients=None, client_error=None):
        self._registered = registered
        self.driver_actor_id = "driver-fixture"
        self.member_actor_id = "member-fixture"
        self._pending = pending
        self._clients = clients or {}
        self._client_error = client_error

    def _cleanup_pending_for_bot(self, bot_id):
        if callable(self._pending):
            return self._pending(bot_id)
        return 0, []

    def _station_client_for_bot(self, token):
        if self._client_error is not None:
            raise self._client_error
        return self._clients[token]


class _RaisingAdapter:
    def __init__(self, receipt=None, message="cleanup failed"):
        self._registered = {"one": {}, "two": {}}
        self._receipt = receipt
        self._message = message

    def cleanup_registered_bots(self):
        error = RunStateError(self._message)
        if self._receipt is not None:
            error.cleanup_receipt = self._receipt
        raise error


class _ReturningAdapter:
    def __init__(self, result):
        self._registered = {"one": {}}
        self._result = result

    def cleanup_registered_bots(self):
        return self._result


def _registered(*pairs):
    return {str(index): {"bot_uuid": bot_id, "token": token}
            for index, (bot_id, token) in enumerate(pairs)}


class RegisteredBotCleanupReceiptTests(unittest.TestCase):
    def assertSanitized(self, value):
        serialized = json.dumps(value, ensure_ascii=False)
        for secret in (SECRET_BOT_ID, SECRET_TOKEN, SECRET_ACTOR_ID, SECRET_MESSAGE,
                       "bot-one:ownerC", "token-one-SENTINEL"):
            self.assertNotIn(secret, serialized)

    def test_station_revoke_exception_propagates_counts_and_phase_without_ids(self):
        calls = []
        pairs = ((SECRET_BOT_ID, SECRET_TOKEN), ("bot-two:ownerC", "token-two-SENTINEL"))
        clients = {
            token: _StationClient(bot_id, calls, revoke_error=RuntimeError(SECRET_MESSAGE))
            for bot_id, token in pairs
        }
        cleanup = _FakeCleanup(_registered(*pairs), clients=clients)
        with self.assertRaisesRegex(RunStateError, "^edge_friend_cleanup_unconfirmed$") as raised:
            cleanup.cleanup_registered_bots()
        receipt = raised.exception.cleanup_receipt
        self.assertEqual(receipt, {
            "status": "BLOCKED",
            "operation": "cleanup_registered_bots",
            "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
            "attempted_count": 2,
            "pending_decisions": 0,
            "deleted_count": 2,
            "verified_count": 2,
            "failure_count": 2,
            "failure_phases": ["station_legacy_revoke"],
        })
        self.assertEqual(calls, [
            ("revoke", SECRET_BOT_ID), ("delete", SECRET_BOT_ID), ("read", SECRET_BOT_ID),
            ("revoke", "bot-two:ownerC"), ("delete", "bot-two:ownerC"), ("read", "bot-two:ownerC"),
        ])
        self.assertTrue(set(receipt["failure_phases"]) <= set(CLEANUP_FAILURE_PHASES))
        self.assertSanitized(receipt)

    def test_delete_exception_continues_with_later_bots_and_strict_counts(self):
        calls = []
        pairs = ((SECRET_BOT_ID, SECRET_TOKEN), ("bot-two:ownerC", "token-two-SENTINEL"))
        clients = {
            SECRET_TOKEN: _StationClient(SECRET_BOT_ID, calls, delete_error=RuntimeError(SECRET_MESSAGE)),
            "token-two-SENTINEL": _StationClient("bot-two:ownerC", calls),
        }
        pending = lambda bot_id: (1, []) if bot_id == SECRET_BOT_ID else (0, [])
        cleanup = _FakeCleanup(_registered(*pairs), pending=pending, clients=clients)
        with self.assertRaises(RunStateError) as raised:
            cleanup.cleanup_registered_bots()
        receipt = raised.exception.cleanup_receipt
        self.assertEqual(receipt["attempted_count"], 2)
        self.assertEqual(receipt["pending_decisions"], 1)
        self.assertEqual(receipt["deleted_count"], 1)
        self.assertEqual(receipt["verified_count"], 1)
        self.assertEqual(receipt["failure_count"], 1)
        self.assertEqual(receipt["failure_phases"], ["station_bot_delete"])
        self.assertNotIn(("read", SECRET_BOT_ID), calls)
        self.assertIn(("revoke", "bot-two:ownerC"), calls)
        self.assertIn(("delete", "bot-two:ownerC"), calls)
        self.assertIn(("read", "bot-two:ownerC"), calls)
        self.assertSanitized(receipt)

    def test_pending_failure_still_retires_station_bot_and_reports_phase(self):
        calls = []
        client = _StationClient(SECRET_BOT_ID, calls)
        cleanup = _FakeCleanup(
            _registered((SECRET_BOT_ID, SECRET_TOKEN)),
            pending=lambda bot_id: (_ for _ in ()).throw(RuntimeError(SECRET_MESSAGE)),
            clients={SECRET_TOKEN: client},
        )
        with self.assertRaises(RunStateError) as raised:
            cleanup.cleanup_registered_bots()
        receipt = raised.exception.cleanup_receipt
        self.assertEqual(receipt["attempted_count"], 1)
        self.assertEqual(receipt["pending_decisions"], 0)
        self.assertEqual(receipt["deleted_count"], 1)
        self.assertEqual(receipt["verified_count"], 1)
        self.assertEqual(receipt["failure_count"], 1)
        self.assertEqual(receipt["failure_phases"], ["pending_cleanup"])
        self.assertEqual(calls, [("revoke", SECRET_BOT_ID), ("delete", SECRET_BOT_ID),
                                 ("read", SECRET_BOT_ID)])
        self.assertSanitized(receipt)

    def test_station_client_and_read_failures_use_distinct_phases(self):
        for phase, kwargs, expected_deleted, expected_verified, station_phase in (
                ("station_client", {"client_error": RuntimeError(SECRET_MESSAGE)}, 0, 0, "station_client"),
                ("station_bot_read", {"read_error": RuntimeError(SECRET_MESSAGE)}, 1, 0, "station_bot_read"),
        ):
            with self.subTest(phase=phase):
                calls = []
                client_kwargs = {key: value for key, value in kwargs.items() if key != "client_error"}
                client = _StationClient(SECRET_BOT_ID, calls, **client_kwargs)
                cleanup = _FakeCleanup(
                    _registered((SECRET_BOT_ID, SECRET_TOKEN)),
                    clients={SECRET_TOKEN: client},
                    client_error=kwargs.get("client_error"),
                )
                with self.assertRaises(RunStateError) as raised:
                    cleanup.cleanup_registered_bots()
                receipt = raised.exception.cleanup_receipt
                self.assertEqual(receipt["failure_phases"], [station_phase])
                self.assertEqual(receipt["deleted_count"], expected_deleted)
                self.assertEqual(receipt["verified_count"], expected_verified)
                self.assertEqual(receipt["failure_count"], 1)
                self.assertSanitized(receipt)
                if station_phase == "station_client":
                    self.assertEqual(calls, [])
                else:
                    self.assertEqual([call[0] for call in calls], ["revoke", "delete", "read"])

    def test_successful_cleanup_returns_zero_failure_and_empty_phases(self):
        calls = []
        pairs = (("bot-one:ownerC", "token-one-SENTINEL"), ("bot-two:ownerC", "token-two-SENTINEL"))
        clients = {sentinel: _StationClient(bot_id, calls) for bot_id, sentinel in pairs}
        cleanup = _FakeCleanup(_registered(*pairs), clients=clients)
        result = cleanup.cleanup_registered_bots()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["attempted_count"], 2)
        self.assertEqual(result["deleted_count"], 2)
        self.assertEqual(result["verified_count"], 2)
        self.assertEqual(result["failure_count"], 0)
        self.assertEqual(result["failure_phases"], [])
        self.assertEqual([call[0] for call in calls], ["revoke", "delete", "read"] * 2)


class CaseCleanupReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.gateway_path = self.root / "gateway.json"
        self.station_path = self.root / "station.json"
        self.state_dir = self.root / "state"
        gateway, station = base_profiles()
        self.gateway_path.write_text(json.dumps(gateway), encoding="utf-8")
        self.station_path.write_text(json.dumps(station), encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_exception_receipt_is_allowlisted_and_never_exposes_raw_fields(self):
        receipt = {
            "status": "BLOCKED",
            "operation": "cleanup_registered_bots",
            "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
            "attempted_count": 2,
            "pending_decisions": 0,
            "deleted_count": 2,
            "verified_count": 2,
            "failure_count": 2,
            "failure_phases": ["station_legacy_revoke", SECRET_BOT_ID, "not-a-phase"],
            "error_type": "SecretError",
            "error_detail": SECRET_MESSAGE,
            "bot_id": SECRET_BOT_ID,
            "token": SECRET_TOKEN,
            "authorization": "Bearer " + SECRET_TOKEN,
        }
        cleanup = _cleanup_registered_bots(_RaisingAdapter(receipt, "edge_friend_cleanup_unconfirmed"))
        self.assertEqual(cleanup, {
            "status": "BLOCKED",
            "operation": "cleanup_registered_bots",
            "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
            "attempted_count": 2,
            "pending_decisions": 0,
            "deleted_count": 2,
            "verified_count": 2,
            "failure_count": 2,
            "failure_phases": ["station_legacy_revoke"],
            "error_type": "RunStateError",
            "error_detail": "edge_friend_cleanup_unconfirmed",
        })
        self.assertNotIn(SECRET_TOKEN, json.dumps(cleanup))
        self.assertNotIn(SECRET_BOT_ID, json.dumps(cleanup))
        self.assertNotIn(SECRET_MESSAGE, json.dumps(cleanup))

    def test_bare_cleanup_exception_uses_constant_detail_and_no_count_guess(self):
        cleanup = _cleanup_registered_bots(
            _RaisingAdapter(message=f"{SECRET_MESSAGE} raw detail"))
        self.assertEqual(cleanup["status"], "BLOCKED")
        self.assertEqual(cleanup["error_type"], "RunStateError")
        self.assertEqual(cleanup["error_detail"], "cleanup_registered_bots failed")
        self.assertEqual(cleanup["failure_phases"], [])
        self.assertNotIn("attempted_count", cleanup)
        self.assertNotIn(SECRET_MESSAGE, json.dumps(cleanup))

    def test_invalid_count_claims_fail_closed_without_echoing_values(self):
        for receipt in (
                {"status": "BLOCKED", "attempted_count": 3, "deleted_count": 2,
                 "verified_count": 2, "failure_count": 2, "failure_phases": ["station_bot_delete"],
                 "error_detail": SECRET_MESSAGE, "token": SECRET_TOKEN},
                {"status": "BLOCKED", "attempted_count": 2, "deleted_count": 1,
                 "verified_count": 2, "failure_count": 1, "failure_phases": ["station_bot_read"],
                 "error_detail": SECRET_MESSAGE, "token": SECRET_TOKEN},
        ):
            with self.subTest(receipt=receipt):
                cleanup = _cleanup_registered_bots(_RaisingAdapter(receipt, SECRET_MESSAGE))
                self.assertEqual(cleanup["status"], "BLOCKED")
                self.assertEqual(cleanup["error_detail"], "cleanup_registered_bots returned an invalid receipt")
                self.assertNotIn(SECRET_MESSAGE, json.dumps(cleanup))
                self.assertNotIn(SECRET_TOKEN, json.dumps(cleanup))

    def test_successful_result_is_allowlisted_and_drops_sensitive_extras(self):
        result = {
            "status": "PASS",
            "operation": "sensitive-original-operation",
            "disposition": "REGISTERED_BOTS_DELETED_404_VERIFIED",
            "attempted_count": 1,
            "pending_decisions": 2,
            "deleted_count": 1,
            "verified_count": 1,
            "failure_count": 0,
            "failure_phases": [],
            "error_detail": SECRET_MESSAGE,
            "raw_error": SECRET_MESSAGE,
            "bot_id": SECRET_BOT_ID,
            "token": SECRET_TOKEN,
            "authorization": "Bearer " + SECRET_TOKEN,
        }
        cleanup = _cleanup_registered_bots(_ReturningAdapter(result))
        self.assertEqual(cleanup["status"], "PASS")
        self.assertEqual(cleanup["operation"], "cleanup_registered_bots")
        self.assertEqual(cleanup["attempted_count"], 1)
        self.assertEqual(cleanup["pending_decisions"], 2)
        self.assertEqual(cleanup["deleted_count"], 1)
        self.assertEqual(cleanup["verified_count"], 1)
        self.assertEqual(cleanup["failure_count"], 0)
        self.assertEqual(cleanup["failure_phases"], [])
        self.assertTrue(set(cleanup) <= _ALLOWED_CLEANUP_KEYS)
        serialized = json.dumps(cleanup)
        for secret in (SECRET_MESSAGE, SECRET_TOKEN, SECRET_BOT_ID, "Bearer"):
            self.assertNotIn(secret, serialized)

    def test_contradictory_pass_with_failure_phase_is_blocked(self):
        result = {
            "status": "PASS",
            "disposition": "REGISTERED_BOTS_DELETED_404_VERIFIED",
            "attempted_count": 1,
            "deleted_count": 1,
            "verified_count": 1,
            "failure_count": 0,
            "failure_phases": ["station_bot_delete"],
        }
        cleanup = _cleanup_registered_bots(_ReturningAdapter(result))
        self.assertEqual(cleanup["status"], "BLOCKED")
        self.assertEqual(cleanup["error_detail"], "incomplete Bot cleanup receipt")

    def test_case_run_writes_cleanup_counts_and_phase_to_report_and_binding(self):
        from types import SimpleNamespace

        class FailingCleanupAdapter:
            def __init__(self, *args):
                self._registered = {"one": {}, "two": {}}

            def cleanup_registered_bots(self):
                error = RunStateError("edge_friend_cleanup_unconfirmed")
                error.cleanup_receipt = {
                    "status": "BLOCKED",
                    "operation": "cleanup_registered_bots",
                    "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
                    "attempted_count": 2,
                    "pending_decisions": 0,
                    "deleted_count": 2,
                    "verified_count": 2,
                    "failure_count": 2,
                    "failure_phases": ["station_legacy_revoke"],
                    "error_detail": SECRET_MESSAGE,
                    "token": SECRET_TOKEN,
                    "bot_id": SECRET_BOT_ID,
                }
                raise error

        class PassingExecution:
            status = "PASS"
            completed_count = 1
            total_count = 1
            error_type = None
            error_detail = None
            steps = ()

            def snapshot(self):
                return {"status": "PASS", "steps": []}

        plan = SimpleNamespace(
            case_id="LOCAL-EDGE-FRIEND-REVOKE-01",
            parent_id="EDGE_FRIEND_MUTATIONS",
            requirement_ids=("EDGE_FRIEND_MUTATIONS.revoke",),
            requirements=(SimpleNamespace(requirement_id="EDGE_FRIEND_MUTATIONS.revoke",
                                          adapter_method="run_revoke"),),
        )
        with patch("bcs_e2e.edge_friend_mutation_case_run.RemoteEdgeFriendMutationAdapter",
                   FailingCleanupAdapter), \
                patch("bcs_e2e.edge_friend_mutation_case_run.edge_friend_mutation_case_plan",
                      return_value=plan), \
                patch("bcs_e2e.edge_friend_mutation_case_run.execute_case",
                      return_value=PassingExecution()):
            report = dual_edge_friend_mutation_case_run(
                profile_path=self.gateway_path,
                station_profile_path=self.station_path,
                case_key="friend-revoke",
                state_dir=self.state_dir,
                run_id="edge-friend-run-1",
                allow_write=True,
                confirm_run_id="edge-friend-run-1",
            )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["resource_disposition"], "UNKNOWN_OWNED_BOT_MUTATIONS")
        self.assertEqual(report["cleanup"], {
            "status": "BLOCKED",
            "operation": "cleanup_registered_bots",
            "disposition": "REGISTERED_BOTS_CLEANUP_UNCONFIRMED",
            "attempted_count": 2,
            "pending_decisions": 0,
            "deleted_count": 2,
            "verified_count": 2,
            "failure_count": 2,
            "failure_phases": ["station_legacy_revoke"],
            "error_type": "RunStateError",
            "error_detail": "edge_friend_cleanup_unconfirmed",
        })
        binding = read(self.state_dir / "edge-friend-mutation-binding.json")
        self.assertEqual(binding["cleanup"], report["cleanup"])
        serialized = json.dumps({"report": report, "binding": binding})
        for secret in (SECRET_MESSAGE, SECRET_TOKEN, SECRET_BOT_ID, "Bearer " + SECRET_TOKEN):
            self.assertNotIn(secret, serialized)


if __name__ == "__main__":
    unittest.main()
